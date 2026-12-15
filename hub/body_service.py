#!/usr/bin/env python3
"""In-process Body Tracing domain bridge for PersonOS Hub (zero `:8785` HTTP hop)."""
from __future__ import annotations

import contextlib
import fcntl
import importlib
import json
import math
import subprocess
import sys
import threading
from datetime import datetime, timezone
from http import HTTPStatus
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qs, urlparse

import aggregate
import common

_BODY_LOCK = threading.Lock()
_IMPORT_LOCK = threading.Lock()
_BG_SYNC_LOCK = threading.Lock()
_LAST_BG_SYNC_EPOCH = 0.0
_LOADED_CODE_ROOT: Path | None = None
_LOADED_MODULES: dict[str, Any] | None = None

_FOOD_LIMITS = {"calories": 5000.0, "protein_g": 500.0, "carbs_g": 1000.0, "fat_g": 500.0, "water_ml": 5000.0}
BODY_DATA_DIR_OVERRIDE: Path | None = None


class ArchiveReadError(RuntimeError):
    """Fail-closed error when existing health archive is temporarily unreadable."""


@contextlib.contextmanager
def _food_lock(catalog_path: Path) -> Iterator[None]:
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    with open(catalog_path.with_suffix(".lock"), "a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _san_num(field: str, val: Any) -> float | None:
    if val is None:
        return None
    try:
        n = float(val)
    except (TypeError, ValueError):
        return None
    return round(min(max(0.0, n), _FOOD_LIMITS.get(field, 5000.0)), 1) if math.isfinite(n) else None


def _upsert_food(mods: dict[str, Any], catalog_file: Path, item: dict[str, Any], *, use_increment_flag: bool = True) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "portion": str(item.get("portion") or ""),
        **{k: _san_num(k, item.get(k)) for k in _FOOD_LIMITS},
        "aliases": item.get("aliases") if isinstance(item.get("aliases"), list) else None,
    }
    if use_increment_flag:
        kwargs["increment_use"] = bool(item.get("increment_use", True))
    return mods["intake"].upsert_food_item(catalog_file, str(item.get("name") or ""), **kwargs)


def _resolve_body_code_root(body_root: Path | None = None) -> Path | None:
    cands = ([body_root] if body_root is not None else []) + [aggregate.ROOT / "domains" / "body-tracing", Path(__file__).resolve().parent.parent / "domains" / "body-tracing"]
    for c in cands:
        try:
            r = c.resolve()
            if (r / "core" / "aggregate.py").is_file() and (r / "health" / "ingest.py").is_file():
                return r
        except OSError:
            continue
    return None


def _load_domain_modules(code_root: Path) -> dict[str, Any]:
    global _LOADED_CODE_ROOT, _LOADED_MODULES
    with _IMPORT_LOCK:
        if _LOADED_MODULES is not None and _LOADED_CODE_ROOT == code_root:
            return _LOADED_MODULES
        if str(code_root) not in sys.path:
            sys.path.append(str(code_root))
        _LOADED_MODULES = {
            "aggregate": importlib.import_module("core.aggregate"),
            "telemetry": importlib.import_module("core.intervals_telemetry"),
            "ingest": importlib.import_module("health.ingest"),
            "intake": importlib.import_module("health.intake"),
        }
        _LOADED_CODE_ROOT = code_root
        return _LOADED_MODULES


def _data_dirs(body_root: Path, data_root: Path | None = None) -> dict[str, Path]:
    base = (data_root or BODY_DATA_DIR_OVERRIDE or (body_root / "data")).resolve()
    h = base / "health"
    return {"data": base, "cycling": base / "cycling", "strength": base / "strength", "health": h, "inbox": h / "inbox", "unified": base / "unified"}


def _mobile_overview(snap: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": "body-tracing-mobile-overview-v1",
        "as_of_date": snap.get("as_of_date"), "generated_at": snap.get("generated_at"),
        "readiness": snap.get("readiness"), "strength_recovery_signal": snap.get("strength_recovery_signal"),
        "body_composition": snap.get("body_composition"),
        "cycling": {k: (snap.get("cycling") or {}).get(k) for k in ("ftp", "wkg", "ctl", "atl", "tsb", "acwr", "tss_7d", "last_updated")},
        "strength": {k: (snap.get("strength") or {}).get(k) for k in ("current_week", "phase_label", "volume_7d_kg", "sessions_7d", "completed_sessions_total")},
        "this_week": snap.get("this_week", []),
    }


def _trigger_bg_sync(code_root: Path, min_interval_sec: int = 900) -> bool:
    global _LAST_BG_SYNC_EPOCH
    sync_script = code_root / "core" / "sync_all.py"
    if not sync_script.is_file():
        return False
    now_ep = datetime.now(timezone.utc).timestamp()
    with _BG_SYNC_LOCK:
        if now_ep - _LAST_BG_SYNC_EPOCH < min_interval_sec:
            return False
        _LAST_BG_SYNC_EPOCH = now_ep
    threading.Thread(
        target=lambda: subprocess.run([sys.executable, str(sync_script)], cwd=str(code_root), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180, check=False),
        daemon=True, name="personos-body-bg-sync",
    ).start()
    return True


def _build_unified(mods: dict[str, Any], dirs: dict[str, Path], policy_path: Path | None, *, reingest: bool) -> dict[str, Any]:
    return mods["aggregate"].build_unified(
        cycling_data_dir=dirs["cycling"], strength_data_dir=dirs["strength"], health_data_dir=dirs["health"],
        unified_data_dir=dirs["unified"], reingest_health=reingest, policy_path=policy_path,
    )


def _load_or_build(mods: dict[str, Any], dirs: dict[str, Path], policy_path: Path | None) -> dict[str, Any]:
    data, err = common.read_json_stat_cached(dirs["unified"] / "snapshot.json")
    return data if (not err and isinstance(data, dict)) else _build_unified(mods, dirs, policy_path, reingest=False)


def _save_health_push(raw: dict[str, Any], mods: dict[str, Any], dirs: dict[str, Path], code_root: Path, policy_path: Path | None, *, trigger_bg_sync: bool) -> dict[str, Any]:
    if raw.get("schema") != "body-tracing-ios-v1":
        raise ValueError("不支持的数据协议，需为 body-tracing-ios-v1")
    days, workouts = raw.get("days"), raw.get("workouts") or []
    if not isinstance(days, list) or len(days) > 400:
        raise ValueError("days 必须是最多 400 天的数组")
    if not isinstance(workouts, list) or len(workouts) > 2000:
        raise ValueError("workouts 格式不正确或数量超限")

    dirs["inbox"].mkdir(parents=True, exist_ok=True)
    archive_path = dirs["inbox"] / "ios_companion_latest.json"
    merged_days: dict[str, dict[str, Any]] = {}
    merged_workouts: dict[tuple[Any, Any, Any], dict[str, Any]] = {}
    if archive_path.exists():
        try:
            old = json.loads(archive_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ArchiveReadError(f"历史健康归档暂时不可读，已中止本次写入以保护历史数据：{exc}") from exc
        if not isinstance(old, dict) or not isinstance(old.get("days") or [], list) or not isinstance(old.get("workouts") or [], list):
            raise ArchiveReadError("历史健康归档结构异常，已中止本次写入以保护历史数据")
        for it in old.get("days") or []:
            if isinstance(it, dict) and it.get("date"):
                merged_days[it["date"]] = it
        for w in old.get("workouts") or []:
            if isinstance(w, dict):
                merged_workouts[(w.get("date"), w.get("start"), w.get("type"))] = w

    for it in days:
        if isinstance(it, dict) and isinstance(it.get("date"), str) and len(it["date"]) == 10:
            merged_days[it["date"]] = {**merged_days.get(it["date"], {}), **{k: v for k, v in it.items() if v is not None}}
    for w in workouts:
        if isinstance(w, dict) and (w.get("date") or w.get("start")):
            merged_workouts[(w.get("date"), w.get("start"), w.get("type"))] = w

    payload = {
        "schema": "body-tracing-ios-v1", "device_name": str(raw.get("device_name") or "iPhone")[:80],
        "synced_at": common.now_iso(), "days": [merged_days[d] for d in sorted(merged_days)],
        "workouts": list(merged_workouts.values())[-1000:],
    }
    mods["ingest"].atomic_json(archive_path, payload)
    snap = _build_unified(mods, dirs, policy_path, reingest=True)
    if trigger_bg_sync and dirs["data"] == (code_root / "data").resolve():
        _trigger_bg_sync(code_root)
    return {
        "ok": True, "received_days": len(days), "received_workouts": len(workouts),
        "stored_companion_days": len(merged_days), "total_health_days": (snap.get("health") or {}).get("total_days", 0),
        "overview": _mobile_overview(snap),
    }


def dispatch(
    subpath: str, method: str = "GET", raw_body: bytes | None = None, *,
    source: str = "ios_companion", body_root: Path | None = None, data_root: Path | None = None, trigger_bg_sync: bool = True,
) -> tuple[int, dict[str, Any]]:
    parsed = urlparse(subpath or "")
    path, query, verb = parsed.path, parse_qs(parsed.query), (method or "GET").upper()
    if verb == "GET" and path == "/api/mobile/ping":
        return HTTPStatus.OK, {"ok": True, "app": "personos-body-inprocess", "server_time": common.now_iso()}

    eff_root = body_root or (aggregate.ROOT / "domains" / "body-tracing")
    code_root = _resolve_body_code_root(eff_root)
    if code_root is None:
        return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "未检测到 domains/body-tracing 领域模块"}
    try:
        mods = _load_domain_modules(code_root)
    except Exception as exc:
        return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"加载身体域模块失败：{exc}"}

    dirs = _data_dirs(eff_root, data_root=data_root)
    pc = eff_root / "config" / "policy.json"
    if not pc.is_file():
        pc = code_root / "config" / "policy.json"
    policy_path = pc if pc.is_file() else None
    cat_file = dirs["health"] / "food_catalog.json"

    if verb == "GET":
        try:
            force = (query.get("refresh") or ["0"])[0] in ("1", "true")
            if path == "/api/mobile/cycling/activity":
                return HTTPStatus.OK, mods["telemetry"].get_or_fetch_activity_telemetry(dirs["cycling"], (query.get("id") or [""])[0].strip(), force=force)
            if path == "/api/mobile/cycling/power-curves":
                cached = None if force else mods["telemetry"].load_cached_power_curves(dirs["cycling"])
                return HTTPStatus.OK, cached if cached is not None else mods["telemetry"].sync_power_curves(dirs["cycling"])
            if path == "/api/mobile/intake":
                with _BODY_LOCK:
                    wt = (_load_or_build(mods, dirs, policy_path).get("body_composition") or {}).get("weight_kg")
                    return HTTPStatus.OK, {"ok": True, "intake": mods["intake"].summarize_intake(dirs["health"] / "intake.json", weight_kg=wt)}
            if path == "/api/mobile/foods":
                with _BODY_LOCK, _food_lock(cat_file):
                    return HTTPStatus.OK, mods["intake"].search_food_catalog(cat_file, query=(query.get("q") or [""])[0].strip(), limit=int((query.get("limit") or ["20"])[0] or "20"))
            if path == "/api/mobile/overview":
                with _BODY_LOCK:
                    return HTTPStatus.OK, _mobile_overview(_load_or_build(mods, dirs, policy_path))
            return HTTPStatus.NOT_FOUND, {"error": f"不支持的身体域读取路径：{path}"}
        except ValueError as exc:
            return HTTPStatus.BAD_REQUEST, {"error": str(exc)}
        except Exception as exc:
            return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"身体域读取失败：{exc}"}

    if verb == "POST":
        try:
            if not raw_body:
                raise ValueError("请求体为空")
            raw = json.loads(raw_body.decode("utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("请求格式不正确")
            with _BODY_LOCK:
                if path == "/api/mobile/health/push":
                    return HTTPStatus.OK, _save_health_push(raw, mods, dirs, code_root, policy_path, trigger_bg_sync=trigger_bg_sync)
                if path == "/api/mobile/intake":
                    intake_file, act = dirs["health"] / "intake.json", str(raw.get("action") or "log")
                    raw_foods = raw.get("foods") if isinstance(raw.get("foods"), list) else None
                    undone, saved_n, fail_n = None, 0, 0
                    if act == "undo":
                        undone = mods["intake"].undo_intake_entry(intake_file, entry_id=raw.get("id"), kind=raw.get("kind"))
                    else:
                        mods["intake"].add_intake_entry(intake_file, str(raw.get("kind") or ""), float(raw.get("amount") or 0), note=str(raw.get("note") or ""), entry_id=raw.get("id"), source=source, foods=raw_foods)
                        if raw_foods:
                            with _food_lock(cat_file):
                                for f in raw_foods:
                                    if isinstance(f, dict) and str(f.get("name") or "").strip():
                                        try:
                                            _upsert_food(mods, cat_file, f, use_increment_flag=False)
                                            saved_n += 1
                                        except Exception:
                                            fail_n += 1
                    wt = (_build_unified(mods, dirs, policy_path, reingest=False).get("body_composition") or {}).get("weight_kg")
                    resp: dict[str, Any] = {"ok": True, "intake": mods["intake"].summarize_intake(intake_file, weight_kg=wt)}
                    if act == "undo":
                        resp["undone"] = undone is not None
                        if undone is not None:
                            resp["undone_id"] = undone.get("id")
                    else:
                        resp["foods_saved"] = saved_n
                        if fail_n:
                            resp["foods_failed"] = fail_n
                    return HTTPStatus.OK, resp
                if path == "/api/mobile/foods":
                    with _food_lock(cat_file):
                        return HTTPStatus.OK, {"ok": True, "food": _upsert_food(mods, cat_file, raw)}
                if path == "/api/mobile/checkin":
                    saved = mods["ingest"].save_manual_entry(raw, dirs["health"] / "manual.json")
                    return HTTPStatus.OK, {"ok": True, "saved": saved, "overview": _mobile_overview(_build_unified(mods, dirs, policy_path, reingest=True))}
            return HTTPStatus.NOT_FOUND, {"error": f"不支持的身体域写入路径：{path}"}
        except ArchiveReadError as exc:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(exc), "retryable": True}
        except (ValueError, KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return HTTPStatus.BAD_REQUEST, {"error": str(exc)}
        except Exception as exc:
            return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"身体域写入失败：{exc}"}

    return HTTPStatus.METHOD_NOT_ALLOWED, {"error": f"不支持的请求方法：{verb}"}


def search_food_catalog_safe(query: str = "", limit: int = 15) -> dict[str, Any]:
    code_root = _resolve_body_code_root()
    if code_root is None:
        return {"ok": False, "error": "food_catalog_unavailable"}
    mods, cat = _load_domain_modules(code_root), _data_dirs(code_root)["health"] / "food_catalog.json"
    with _BODY_LOCK, _food_lock(cat):
        return mods["intake"].search_food_catalog(cat, query=query, limit=limit)


def upsert_food_catalog_safe(params: dict[str, Any]) -> dict[str, Any]:
    code_root = _resolve_body_code_root()
    if code_root is None:
        return {"ok": False, "error": "food_catalog_unavailable"}
    mods, cat = _load_domain_modules(code_root), _data_dirs(code_root)["health"] / "food_catalog.json"
    try:
        with _BODY_LOCK, _food_lock(cat):
            return {"ok": True, "food": _upsert_food(mods, cat, params)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
