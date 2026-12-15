#!/usr/bin/env python3
"""Shared read-only body-tracing loaders, Markdown builders & domain helpers for routine tasks."""
from __future__ import annotations

import importlib.util
import re
import statistics
import subprocess
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

_HUB_DIR = str(Path(__file__).resolve().parents[2] / "hub")
if _HUB_DIR not in sys.path:
    sys.path.insert(0, _HUB_DIR)

import common as _common  # noqa: E402
from .. import store  # noqa: E402

WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
CYCLING_WEEK1_MONDAY, STRENGTH_START_FALLBACK = date(2026, 5, 4), date(2026, 10, 19)
STRENGTH_PHASES_FALLBACK = ["容量阶段 · 第 1–4 周", "力量阶段 · 第 5–8 周", "专项阶段 · 第 9–12 周"]
BODY_SYNC_AGENT = "com.body-tracing.sync.plist"
DEFAULT_WEEKLY_BLUEPRINT = [
    {"weekday": i, "day_cn": WEEKDAY_CN[i], "cycling": c, "strength": s}
    for i, (c, s) in enumerate([
        ("休息", "硬拉（午间）"), ("VO₂max 30/15（晚间）", "卧推 / 推日（午间）"),
        ("轻松 Z2 90m（晚间）", "深蹲（午间）"), ("Seiler 4×8 / 阈值（晚间）", "休息"),
        ("休息（长骑前不练腿）", "拉背 / 上肢（午间）"), ("纯 Z2 长骑 180–210m", "休息"), ("休息", "休息"),
    ])
]
RECOVERY_STATUS_CN = {"good": "良好", "ok": "正常", "fair": "一般", "poor": "偏差", "unknown": "未知"}
INTENSITY_CLASS_CN = {"polarized": "极化", "pyramidal": "金字塔", "threshold": "阈值偏多", "hiit": "高强度偏多", "base": "基础有氧"}
ACWR_CN = {"undertraining": "负荷偏低", "optimal": "适宜区间", "caution": "偏高需留意", "danger": "过高，伤病风险"}

# --- Shared Markdown helpers ---

def md_table(headers: list[str], rows: list[list[Any]], align: list[str] | None = None) -> list[str]:
    return ["| " + " | ".join(headers) + " |", "|" + "|".join(align or ["---"] * len(headers)) + "|", *("| " + " | ".join(str(c) for c in r) + " |" for r in rows)]

def md_section(title: str, body: list[str], level: int = 2) -> list[str]:
    return ["", f"{'#' * level} {title}", "", *body]

def md_sub(title: str, body: list[str]) -> list[str]:
    return ["", f"### {title}", *body] if body else []

def md_bullets(items: list[str], ordered: bool = False) -> list[str]:
    return [f"{i}. {x}" if ordered else f"- {x}" for i, x in enumerate(items, 1)]

def md_code(content: str, lang: str = "text") -> list[str]:
    return [f"```{lang}", content, "```"]

def md_kv(label: str, value: str) -> str:
    return f"- **{label}**：{value}"

def sync_quote_line(sync_info: dict[str, Any] | None, extra: str = "") -> list[str]:
    if not (sync_info and sync_info.get("attempted")):
        return []
    tag = "已刷新" if sync_info.get("ok") else f"同步回退缓存（{sync_info.get('detail')}）"
    return [f"> **跑前同步**：{tag}{extra}"]

# --- Labels, numeric & week helpers ---

def acwr_label(interpretation: Any) -> str:
    raw = str(interpretation or "").strip()
    return ACWR_CN.get(raw.lower(), raw or "—")

def recovery_label(status: Any) -> str:
    return RECOVERY_STATUS_CN.get(str(status or "unknown").strip().lower(), str(status))

def intensity_label(classification: Any) -> str:
    raw = str(classification or "").strip()
    return f"{cn}（{raw}）" if (cn := INTENSITY_CLASS_CN.get(raw.lower())) else raw

def _to_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None

def fmt_num(val: float | int | None, digits: int = 1, suffix: str = "") -> str:
    if (num := _to_float(val)) is None:
        return "—"
    return f"{round(num)}{suffix}" if digits == 0 else f"{num:.{digits}f}{suffix}"

def fmt_kg(val: float | int | None) -> str:
    return "—" if (num := _to_float(val)) is None else f"{num:g}kg"

def fmt_signed(val: float | None, digits: int = 1, suffix: str = "") -> str:
    return "—" if val is None else f"{'+' if val > 0 else ''}{val:.{digits}f}{suffix}"

def mean_or_none(values: list[float | int | None], digits: int = 2) -> float | None:
    clean = [float(v) for v in values if v is not None]
    return round(statistics.mean(clean), digits) if clean else None

def week_dates_iso(monday: date) -> list[str]:
    return [(monday + timedelta(days=i)).isoformat() for i in range(7)]

def cycling_week_number(monday: date, week1_monday: date = CYCLING_WEEK1_MONDAY) -> int:
    return (monday - week1_monday).days // 7 + 1

def cycling_week1_from_manifest(manifest: dict[str, Any] | None) -> date | None:
    if not isinstance(manifest, dict) or not (m := re.match(r"\s*w(\d+)", str(manifest.get("block") or ""), re.IGNORECASE)):
        return None
    try:
        start = date.fromisoformat(str(manifest.get("from") or "")[:10])
    except ValueError:
        return None
    return start - timedelta(days=start.weekday() + 7 * (int(m.group(1)) - 1))

def strength_week_number(monday: date, start_date: date = STRENGTH_START_FALLBACK) -> int:
    return (monday - start_date).days // 7 + 1

def week_meta(bundle: dict[str, Any], monday: date) -> tuple[int, int, str]:
    cyc_w, str_w, phases = cycling_week_number(monday, bundle["cycling_week1_monday"]), strength_week_number(monday, bundle["strength_start"]), bundle["strength_phases"]
    return cyc_w, str_w, (phases[max(0, min(len(phases) - 1, (str_w - 1) // 4))] if 1 <= str_w <= 12 else f"12 周外（第 {str_w} 周）")

# --- Read-only data loaders & domain helpers ---

def read_json_safe(path: Path) -> dict[str, Any] | list[Any] | None:
    if store.is_icloud_dataless(path):
        return None
    data, err = _common.read_json_stat_cached(path)
    return data if err is None else None

def _index_by_date(rows: Any, key: str = "date", *, multi: bool = False, slice_len: int | None = 10) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for row in rows or []:
        if isinstance(row, dict) and row.get(key) and (k := (str(row[key])[:slice_len] if slice_len else str(row[key]))):
            out.setdefault(k, []).append(row) if multi else out.__setitem__(k, row)
    return out

def _import_file(mod_name: str, path: Path) -> Any | None:
    if not path.exists() or store.is_icloud_dataless(path) or (spec := importlib.util.spec_from_file_location(mod_name, path)) is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None

def load_strength_plan_module(body_root: Path) -> Any | None:
    return _import_file("personos_body_strength_plan", body_root / "strength" / "app" / "plan.py")

def is_body_sync_owner(home_dir: Path | None = None) -> bool:
    return ((home_dir or Path.home()) / "Library" / "LaunchAgents" / BODY_SYNC_AGENT).exists()

def load_goal_progress(personos_root: Path, bundle: dict[str, Any], as_of: date) -> dict[str, Any] | None:
    if (mod := _import_file("personos_hub_goals", personos_root / "hub" / "goals.py")) is None:
        return None
    try:
        p = mod.build_goals(snapshot=bundle.get("snapshot") or {}, policy=bundle.get("policy") or {}, days=list((bundle.get("days_by_date") or {}).values()), now=datetime.combine(as_of, time(21, 0)).astimezone(), goals=mod.load_goals(personos_root / "profile" / "goals.json"))
        return p if p.get("available") else None
    except Exception:
        return None

def run_body_sync(personos_root: Path, sync_cycling: bool = True, sync_xunji: bool = True, timeout_sec: int = 90, home_dir: Path | None = None) -> dict[str, Any]:
    body_root = personos_root / "domains" / "body-tracing"
    script = body_root / "core" / "sync_all.py"
    if not script.exists():
        return {"attempted": False, "ok": False, "detail": "未找到 body-tracing/core/sync_all.py"}
    if not is_body_sync_owner(home_dir):
        return {"attempted": False, "ok": False, "detail": "本机未注册 com.body-tracing.sync（非 body 单写者），跳过同步，使用 iCloud 已同步的快照"}
    cmd = [sys.executable, str(script)] + ([] if sync_cycling else ["--no-cycling"]) + ([] if sync_xunji else ["--no-xunji"])
    try:
        proc = subprocess.run(cmd, cwd=str(body_root), capture_output=True, text=True, timeout=timeout_sec, check=False)
        tail, err_tail = (proc.stdout or "").strip().splitlines()[-3:], (proc.stderr or "").strip().splitlines()[-2:]
        return {"attempted": True, "ok": proc.returncode == 0, "returncode": proc.returncode, "detail": " | ".join(tail if proc.returncode == 0 else (err_tail or tail or [f"exit {proc.returncode}"]))}
    except subprocess.TimeoutExpired:
        return {"attempted": True, "ok": False, "detail": f"同步超时（>{timeout_sec}s），继续使用本地缓存"}
    except Exception as exc:
        return {"attempted": True, "ok": False, "detail": f"同步异常：{exc}"}

def find_latest_plan_manifest(cycling_dir: Path) -> tuple[dict[str, Any] | None, list[dict[str, Any]], Path | None]:
    for mp in sorted(cycling_dir.glob("generated-*/plan_manifest.json"), reverse=True):
        if isinstance(manifest := read_json_safe(mp), dict):
            w = read_json_safe(mp.parent / "workouts.json")
            return manifest, (w if isinstance(w, list) else []), mp.parent
    return None, [], None

def latest_xunji_cache_date(strength_dir: Path) -> str | None:
    xdir = strength_dir / "xunji"
    return max((p.stem for p in xdir.rglob("????-??-??.json") if not p.name.endswith(".previous.json")), default=None) if xdir.exists() else None

def load_body_bundle(personos_root: Path) -> dict[str, Any]:
    body_root = personos_root / "domains" / "body-tracing"
    abs_paths = [body_root / p for p in ("data/unified/snapshot.json", "data/unified/daily.json", "config/policy.json", "data/cycling/latest.json", "data/cycling/intervals.json", "data/cycling/history.json", "data/strength/training-data.json")]
    still_evicted = store.ensure_local(abs_paths)
    snap_d, daily_d, policy_d, latest_d, iv_d, hist_d, td_d = (x if isinstance(x := read_json_safe(p), dict) else {} for p in abs_paths)
    manifest, manifest_workouts, manifest_dir = find_latest_plan_manifest(body_root / "data" / "cycling")
    plan_mod, strength_sessions = load_strength_plan_module(body_root), []
    if plan_mod and hasattr(plan_mod, "build_sessions"):
        try:
            strength_sessions = plan_mod.build_sessions(int((td_d.get("settings") or {}).get("bench_weekday", 1)))
        except Exception:
            pass
    return {
        "icloud_evicted": [str(p.relative_to(personos_root)) for p in still_evicted], "body_root": body_root,
        "snapshot": snap_d, "daily_generated_at": daily_d.get("generated_at"), "days_by_date": _index_by_date(daily_d.get("days")),
        "policy": policy_d, "cycling_latest": latest_d,
        "intervals_by_id": _index_by_date(iv_d.get("activities"), "activity_id", slice_len=None),
        "latest_acts_by_date": _index_by_date(latest_d.get("recent_activities"), multi=True),
        "planned_cycling_by_date": _index_by_date(latest_d.get("planned_workouts"), multi=True),
        "pmc_by_date": _index_by_date(hist_d.get("daily_90d")), "plan_manifest": manifest,
        "cycling_week1_monday": cycling_week1_from_manifest(manifest) or CYCLING_WEEK1_MONDAY,
        "manifest_workouts": manifest_workouts, "manifest_dir": manifest_dir, "training_data": td_d, "strength_plan_mod": plan_mod,
        "strength_start": getattr(plan_mod, "START", STRENGTH_START_FALLBACK) if plan_mod else STRENGTH_START_FALLBACK,
        "strength_phases": getattr(plan_mod, "PHASES", STRENGTH_PHASES_FALLBACK) if plan_mod else STRENGTH_PHASES_FALLBACK,
        "strength_sessions": strength_sessions, "latest_xunji_date": latest_xunji_cache_date(body_root / "data" / "strength"),
    }

def main_work_sets(rec: dict[str, Any] | None, variant: str | None = None) -> list[dict[str, Any]]:
    return next(([s for s in ex.get("sets") or [] if not s.get("warmup")] for ex in rec.get("exercises") or [] if ex.get("key") == "main" or (variant and ex.get("variant") == variant)), []) if isinstance(rec, dict) else []

def merged_cycling_activities_for_day(bundle: dict[str, Any], day_iso: str) -> list[dict[str, Any]]:
    seen, out = set(), []
    for src in (bundle["latest_acts_by_date"].get(day_iso) or [], ((bundle["days_by_date"].get(day_iso) or {}).get("cycling") or {}).get("activities") or []):
        for act in src:
            aid = str(act.get("id") or "")
            if not (aid and aid in seen):
                if aid:
                    seen.add(aid)
                out.append(act)
    return out

def latest_weight_kg(bundle: dict[str, Any]) -> float | None:
    days = bundle.get("days_by_date") or {}
    cands = [((bundle.get("snapshot") or {}).get("body_composition") or {}).get("weight_kg")] + [((days[d] or {}).get("health") or {}).get("weight_kg") for d in sorted(days, reverse=True)]
    return next((v for w in cands if (v := _to_float(w)) is not None), None)

def compute_day_fueling(weight_kg: float | None, policy: dict[str, Any], cycling_text: str, strength_text: str) -> dict[str, Any]:
    fp = policy.get("fueling_policy") or {}
    has_cyc = bool(cycling_text and "休息" not in cycling_text and cycling_text != "—")
    has_st = bool(strength_text and "休息" not in strength_text and strength_text != "—")
    is_long = has_cyc and any(tok in cycling_text for tok in ("长骑", "长 Z2", "180", "195", "200", "210"))
    tier, tier_label, cm = (
        ("heavy_double", "高碳水（双练/长骑）", fp.get("heavy_double_carb_g_per_kg", [6.5, 8.0])) if (is_long or (has_cyc and has_st))
        else (("moderate", "中碳水（单课）", fp.get("moderate_carb_g_per_kg", [5.0, 6.0])) if (has_cyc or has_st) else ("rest", "低碳控热（休息）", fp.get("rest_carb_g_per_kg", [3.0, 4.0])))
    )
    pm = fp.get("protein_g_per_kg", [1.8, 2.2])
    on_bike = (fp.get("on_bike_carb_g_per_h_z2_long", [60, 80]) if is_long else fp.get("on_bike_carb_g_per_h_hiit", [60, 90])) if has_cyc else None
    scale = lambda m: [round(weight_kg * float(m[0])), round(weight_kg * float(m[1]))] if weight_kg else None
    return {"tier": tier, "tier_label": tier_label, "carb_g": scale(cm), "protein_g": scale(pm), "on_bike_g_per_h": on_bike}

compute_fueling_targets = compute_day_fueling

def ftp_zones(ftp: float | int | None) -> list[tuple[str, str, str]]:
    if not ftp:
        return []
    f = float(ftp)
    return [
        *((n, f"{int(lo*100)}–{int(hi*100)}% FTP", f"{round(f*lo)}–{round(f*hi)} W") for n, lo, hi in (("Z2 轻松耐力", 0.60, 0.68), ("Z2 长骑巡航", 0.65, 0.68), ("甜点 SS", 0.84, 0.94), ("阈值 / Seiler 4×8", 1.00, 1.04))),
        ("VO₂max 30/15", "117–124% / 58–62% FTP", f"{round(f * 1.17)}–{round(f * 1.24)} W / {round(f * 0.58)}–{round(f * 0.62)} W"),
    ]

def extract_upcoming_milestones(bundle: dict[str, Any], ref_date: date) -> list[dict[str, Any]]:
    milestones, seen = [], set()
    cands = [
        (str(s["date"])[:10], f"W{s.get('week')} CP20 复测")
        for s in (bundle.get("plan_manifest") or {}).get("sessions") or [] if isinstance(s, dict) and s.get("date") and s.get("kind") == "test"
    ] + [
        (d_str, str(it.get("name") or ""))
        for d_str, items in (bundle.get("planned_cycling_by_date") or {}).items()
        for it in items if any(k in str(it.get("name") or "") for k in ("CP20", "复测", "FTP 测试"))
    ]
    for d_str, label in cands:
        if d_str not in seen:
            try:
                days_left = (date.fromisoformat(d_str) - ref_date).days
            except ValueError:
                continue
            if -2 <= days_left <= 30:
                seen.add(d_str)
                milestones.append({"date": d_str, "days_left": days_left, "label": label})
    return sorted(milestones, key=lambda m: m["date"])
