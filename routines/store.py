#!/usr/bin/env python3
"""Atomic config, per-host state, and append-only run persistence for routines."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

ROUTINES_DIR = Path(__file__).resolve().parent
PERSONOS_ROOT = ROUTINES_DIR.parent
CONFIG_PATH, DATA_DIR, RUNS_DIR = ROUTINES_DIR / "config.json", ROUTINES_DIR / "data", ROUTINES_DIR / "data" / "runs"

_HUB_DIR = str(PERSONOS_ROOT / "hub")
if _HUB_DIR not in sys.path:
    sys.path.insert(0, _HUB_DIR)

import common as _common  # noqa: E402
from . import scheduler  # noqa: E402

safe_hostname = _common.safe_hostname
is_icloud_dataless = _common.is_icloud_dataless
write_atomic_json = _common.write_atomic_json
write_atomic_text = _common.write_atomic_text


class RoutineLockBusy(RuntimeError):
    """Another routine execution on this Mac currently holds the lock."""


@contextlib.contextmanager
def host_lock(data_dir: Path | None = None, host: str | None = None) -> Iterator[None]:
    base = data_dir or DATA_DIR
    base.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(base / f".lock--{host or safe_hostname()}"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RoutineLockBusy("另一个例行任务正在本机运行，请稍后再试") from exc
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def ensure_local(paths: list[Path], timeout_sec: float = 45.0, poll_sec: float = 1.0) -> list[Path]:
    pending = [p for p in paths if p.exists() and is_icloud_dataless(p)]
    if not pending:
        return []
    for p in pending:
        try:
            subprocess.Popen(["brctl", "download", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            return pending
    deadline = time.monotonic() + timeout_sec
    while pending and time.monotonic() < deadline:
        time.sleep(poll_sec)
        pending = [p for p in pending if is_icloud_dataless(p)]
    return pending


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    path = config_path or CONFIG_PATH
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"schema_version": 1, "timezone": "local", "quiet_hours": {}, "routines": []}

def save_config(cfg: dict[str, Any], config_path: Path | None = None) -> None:
    write_atomic_json(config_path or CONFIG_PATH, cfg)

def _norm_num(val: Any) -> int | float:
    return int(f) if (f := float(val)).is_integer() else f


def update_routine_config(routine_id: str, patch: dict[str, Any], config_path: Path | None = None) -> tuple[dict[str, Any] | None, str | None]:
    cfg = load_config(config_path)
    if (target := next((r for r in cfg.get("routines") or [] if r.get("id") == routine_id), None)) is None:
        return None, f"未找到定时任务：{routine_id}"
    sched = {**(target.get("schedule") or {}), **(patch["schedule"] if isinstance(patch.get("schedule"), dict) else {}), **{k: patch[k] for k in ("kind", "weekday", "hour", "minute", "catch_up_hours", "every_hours", "run_at") if patch.get(k) is not None}}
    ok, err = scheduler.validate_schedule(sched)
    if not ok:
        return None, err
    if sched.get("kind") in ("weekly", "daily", "weekdays"):
        sched["hour"], sched["minute"] = int(sched.get("hour", 20)), int(sched.get("minute", 0))
        if sched.get("kind") == "weekly":
            sched["weekday"] = int(sched.get("weekday", 6))
        if "catch_up_hours" in sched:
            sched["catch_up_hours"] = _norm_num(sched["catch_up_hours"])
    elif sched.get("kind") == "interval_hours":
        sched["every_hours"] = _norm_num(sched.get("every_hours", 24))
    elif sched.get("kind") == "once":
        sched["run_at"] = str(sched.get("run_at") or "").strip()
    if sched != (target.get("schedule") or {}) and "skip_slot" not in patch:
        target.pop("skip_slot", None)
    target["schedule"] = sched
    target.update({k: bool(patch[k]) for k in ("enabled", "notify", "sync_before_run") if patch.get(k) is not None})
    if "push_mode" in patch and str(patch["push_mode"] or "").strip() in ("asked", "always", "silent"):
        target["push_mode"] = str(patch["push_mode"]).strip()
    if "skip_slot" in patch:
        sv = str(patch["skip_slot"] or "").strip() if patch["skip_slot"] is not None else ""
        if sv:
            target["skip_slot"] = sv[:32]
        else:
            target.pop("skip_slot", None)
    if isinstance(patch.get("only_on_hosts"), list):
        target["only_on_hosts"] = [s for x in patch["only_on_hosts"] if (s := str(x).strip())]
    if isinstance(patch.get("params"), dict):
        merged = dict(target.get("params") or {})
        for k, v in patch["params"].items():
            if k not in merged:
                return None, f"不支持的参数：{k}"
            cur = merged[k]
            if isinstance(cur, bool) and not isinstance(v, bool):
                return None, f"参数 {k} 必须是布尔值"
            if isinstance(cur, str) and (not isinstance(v, str) or len(v) > 64):
                return None, f"参数 {k} 必须是不超过 64 字符的字符串"
            if not isinstance(cur, (bool, str)):
                return None, f"参数 {k} 不支持在线修改"
            merged[k] = v
        target["params"] = merged
    save_config(cfg, config_path)
    return target, None


def host_state_path(data_dir: Path | None = None, host: str | None = None) -> Path:
    return (data_dir or DATA_DIR) / f"state--{host or safe_hostname()}.json"

def load_host_state(data_dir: Path | None = None, host: str | None = None) -> dict[str, Any]:
    path = host_state_path(data_dir, host)
    if not path.exists() and path.parent.exists():
        path = next((c for c in path.parent.glob("state--*.json") if c.name.lower() == path.name.lower()), path)
    if path.exists() and not is_icloud_dataless(path):
        try:
            if isinstance(raw := json.loads(path.read_text(encoding="utf-8")), dict):
                raw.setdefault("routines", {})
                return raw
        except (OSError, json.JSONDecodeError):
            pass
    return {"host": host or safe_hostname(), "updated_at": None, "routines": {}}

def save_host_state(state: dict[str, Any], data_dir: Path | None = None, host: str | None = None) -> None:
    state.update({"host": host or safe_hostname(), "updated_at": datetime.now(timezone.utc).isoformat()})
    write_atomic_json(host_state_path(data_dir, host), state)


def list_runs(routine_id: str | None = None, limit: int = 30, runs_dir: Path | None = None) -> list[dict[str, Any]]:
    base = runs_dir or RUNS_DIR
    if not base.exists():
        return []
    dirs = [base / routine_id] if routine_id else [p for p in sorted(base.iterdir()) if p.is_dir()]
    items = [
        rec for d in dirs if d.exists() for jp in sorted(d.glob("*.json"), reverse=True)
        if not jp.name.startswith(".") and not is_icloud_dataless(jp) and isinstance(rec := _common.read_json_stat_cached(jp)[0], dict)
    ]
    items.sort(key=lambda r: str(r.get("finished_at") or r.get("started_at") or ""), reverse=True)
    return items[:limit]


def completed_slots_for(routine_id: str, host_state: dict[str, Any] | None = None, runs_dir: Path | None = None, runs: list[dict[str, Any]] | None = None) -> tuple[set[str], datetime | None]:
    r_st = ((host_state or {}).get("routines") or {}).get(routine_id) or {}
    slots: set[str] = {str(sk) for sk in (r_st.get("completed_slots") or [])}
    latest_ok_dt = scheduler.parse_iso_dt(r_st.get("last_success_at"))
    for rec in (runs if runs is not None else list_runs(routine_id=routine_id, limit=25, runs_dir=runs_dir)):
        if rec.get("status") != "ok":
            continue
        if (sk := rec.get("slot_key")) and (rec.get("trigger") != "manual" or rec.get("counts_for_slot")):
            slots.add(str(sk))
        if (dt := scheduler.parse_iso_dt(rec.get("finished_at") or rec.get("started_at"))) and (latest_ok_dt is None or dt > latest_ok_dt):
            latest_ok_dt = dt
    return slots, latest_ok_dt


def persist_run(routine_id: str, run_record: dict[str, Any], markdown: str, runs_dir: Path | None = None, host: str | None = None) -> dict[str, Any]:
    base, h = (runs_dir or RUNS_DIR) / routine_id, host or safe_hostname()
    base.mkdir(parents=True, exist_ok=True)
    started = scheduler.parse_iso_dt(run_record.get("started_at")) or datetime.now(timezone.utc)
    slot = re.sub(r"[^A-Za-z0-9_-]+", "-", str(run_record.get("slot_key") or started.date().isoformat())).strip("-")
    run_id = f"{slot}--{started.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}--{h}"
    final_rec = {**run_record, "run_id": run_id, "routine_id": routine_id, "host": h, "doc_path": f"data/runs/{routine_id}/{run_id}.md", "meta_path": f"data/runs/{routine_id}/{run_id}.json"}
    write_atomic_text(base / f"{run_id}.md", markdown)
    write_atomic_json(base / f"{run_id}.json", final_rec)
    return final_rec


_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


def find_run_record(routine_id: str, run_id: str | None = None, runs_dir: Path | None = None) -> tuple[Path | None, dict[str, Any] | None]:
    """Locate a persisted routine run JSON safely within runs_dir (latest run if run_id is omitted)."""
    rid = str(routine_id or "").strip()
    if not rid or not _SAFE_TOKEN_RE.match(rid) or ".." in rid:
        return None, None
    base = (runs_dir or RUNS_DIR).resolve()
    rdir = (base / rid).resolve()
    if rdir.parent != base or not rdir.is_dir():
        return None, None

    if run_id is not None and str(run_id).strip():
        rk = str(run_id).strip()
        if not _SAFE_TOKEN_RE.match(rk) or ".." in rk:
            return None, None
        target = (rdir / f"{rk}.json").resolve()
        if target.parent != rdir or not target.is_file() or is_icloud_dataless(target):
            return None, None
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None, None
        return (target, raw) if isinstance(raw, dict) else (None, None)

    best_path: Path | None = None
    best_rec: dict[str, Any] | None = None
    best_key = ""
    for jp in sorted(rdir.glob("*.json"), reverse=True):
        if jp.name.startswith(".") or is_icloud_dataless(jp):
            continue
        try:
            raw = json.loads(jp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(raw, dict):
            continue
        sort_key = str(raw.get("finished_at") or raw.get("started_at") or jp.stem)
        if best_rec is None or sort_key > best_key:
            best_path, best_rec, best_key = jp, raw, sort_key
    return best_path, best_rec


def update_run_record(meta_path: Path, patch: dict[str, Any]) -> dict[str, Any]:
    """Atomically patch an existing routine run JSON metadata file."""
    current: dict[str, Any] = {}
    if meta_path.exists():
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            current = raw
    updated = {**current, **patch}
    write_atomic_json(meta_path, updated)
    return updated
