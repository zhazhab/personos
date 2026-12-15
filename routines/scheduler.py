#!/usr/bin/env python3
"""Deterministic schedule & wake catch-up calculator for PersonOS routines."""
from __future__ import annotations

import math
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

_HUB_DIR = str(Path(__file__).resolve().parent.parent / "hub")
if _HUB_DIR not in sys.path:
    sys.path.insert(0, _HUB_DIR)

import common as _common  # noqa: E402

WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
MIN_CATCH_UP_HOURS = 0.5
parse_iso_dt = _common.parse_iso_dt


def to_local_dt(dt: datetime | None = None) -> datetime:
    return (dt or datetime.now()).astimezone()


def is_quiet_hours(local_dt: datetime, quiet_cfg: dict[str, Any] | None = None) -> bool:
    c = quiet_cfg or {}
    return _common.is_quiet_hours(local_dt, start_hm=(int(c.get("start_hour", 23)), int(c.get("start_minute", 0))), end_hm=(int(c.get("end_hour", 7)), int(c.get("end_minute", 30))))


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def validate_schedule(schedule: dict[str, Any]) -> tuple[bool, str | None]:
    if not isinstance(schedule, dict):
        return False, "schedule 必须是对象"
    kind = schedule.get("kind")
    if kind not in ("weekly", "daily", "weekdays", "interval_hours", "once", "manual"):
        return False, f"不支持的排期类型：{kind}"
    if kind == "manual":
        return True, None
    if kind == "once":
        raw_run_at = schedule.get("run_at")
        if parse_iso_dt(raw_run_at) is None:
            return False, "一次性任务必须提供有效的执行时间（ISO 格式 run_at）"
        catch_up = _finite_float(schedule.get("catch_up_hours", 24))
        if catch_up is None:
            return False, "catch_up_hours 必须是有限数字"
        return (True, None) if MIN_CATCH_UP_HOURS <= catch_up <= 168 else (False, f"catch_up_hours 须在 {MIN_CATCH_UP_HOURS:g}–168 小时之间")
    if kind == "interval_hours":
        every = _finite_float(schedule.get("every_hours", 24))
        if every is None:
            return False, "every_hours 必须是有限数字"
        return (True, None) if 0.25 <= every <= 720 else (False, "every_hours 须在 0.25–720 小时之间")
    try:
        hour, minute = int(schedule.get("hour", 0)), int(schedule.get("minute", 0))
    except (TypeError, ValueError):
        return False, "hour/minute 必须是整数"
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return False, "时间超出范围（00:00–23:59）"
    if kind == "weekly":
        try:
            wd = int(schedule.get("weekday", 6))
        except (TypeError, ValueError):
            return False, "weekday 必须是 0–6 整数"
        if not (0 <= wd <= 6):
            return False, "weekday 必须在 0（周一）到 6（周日）之间"
    catch_up = _finite_float(schedule.get("catch_up_hours", 36 if kind == "weekly" else 6))
    if catch_up is None:
        return False, "catch_up_hours 必须是有限数字"
    return (True, None) if MIN_CATCH_UP_HOURS <= catch_up <= 168 else (False, f"catch_up_hours 须在 {MIN_CATCH_UP_HOURS:g}–168 小时之间")


def host_matches(host: str | None, allowed: list[Any]) -> bool:
    return not host or any(str(item).strip().lower() == host.strip().lower() for item in allowed)


def slot_key_for_trigger(kind: str | None, dt: datetime) -> str:
    local_dt = to_local_dt(dt)
    if kind == "once":
        return local_dt.strftime("%Y-%m-%dT%H:%M")
    if kind == "interval_hours":
        return local_dt.strftime("%Y-%m-%dT%H")
    return local_dt.date().isoformat()


def format_schedule_cn(schedule: dict[str, Any]) -> str:
    kind = schedule.get("kind")
    if kind == "weekly":
        wd = int(schedule.get("weekday", 6))
        return f"每{WEEKDAY_CN[wd] if 0 <= wd <= 6 else f'周{wd}'} {int(schedule.get('hour', 20)):02d}:{int(schedule.get('minute', 0)):02d}"
    if kind == "daily":
        return f"每天 {int(schedule.get('hour', 8)):02d}:{int(schedule.get('minute', 0)):02d}"
    if kind == "weekdays":
        return f"工作日 {int(schedule.get('hour', 8)):02d}:{int(schedule.get('minute', 30)):02d}"
    if kind == "interval_hours":
        every = float(schedule.get("every_hours", 24))
        return f"每 {int(every) if every.is_integer() else every:g} 小时"
    if kind == "once":
        dt = parse_iso_dt(schedule.get("run_at"))
        if dt is None:
            return "仅一次"
        ldt = to_local_dt(dt)
        fmt = "%m-%d %H:%M" if ldt.year == to_local_dt().year else "%Y-%m-%d %H:%M"
        return f"仅一次 · {ldt.strftime(fmt)}"
    if kind == "manual":
        return "仅手动运行"
    return "未配置"


def _step_weekday_trigger(dt: datetime, direction: int = 1) -> datetime:
    d = dt.date() + timedelta(days=direction)
    while d.weekday() >= 5:
        d += timedelta(days=direction)
    return datetime(d.year, d.month, d.day, dt.hour, dt.minute, tzinfo=dt.tzinfo)


def compute_schedule_window(schedule: dict[str, Any], now: datetime | None = None, last_success_at: datetime | None = None) -> dict[str, Any]:
    """Compute previous scheduled trigger, next trigger, and slot_key in local time."""
    local_now, kind = to_local_dt(now), schedule.get("kind")
    if kind == "manual":
        return {"kind": kind, "prev_trigger": None, "next_trigger": None, "slot_key": None, "catch_up_hours": 0.0}
    if kind == "once":
        raw_dt = parse_iso_dt(schedule.get("run_at"))
        if raw_dt is None:
            raise ValueError("Invalid run_at for once schedule")
        target = raw_dt.astimezone(local_now.tzinfo)
        sk = slot_key_for_trigger("once", target)
        if target > local_now:
            return {"kind": kind, "prev_trigger": None, "next_trigger": target, "slot_key": sk, "catch_up_hours": float(schedule.get("catch_up_hours", 24))}
        return {"kind": kind, "prev_trigger": target, "next_trigger": None, "slot_key": sk, "catch_up_hours": float(schedule.get("catch_up_hours", 24))}
    if kind in ("weekly", "daily"):
        is_w = kind == "weekly"
        hour, minute = int(schedule.get("hour", 20 if is_w else 8)), int(schedule.get("minute", 0))
        step = timedelta(days=7 if is_w else 1)
        cand_d = local_now.date() - timedelta(days=(local_now.weekday() - int(schedule.get("weekday", 6))) % 7 if is_w else 0)
        cand = datetime(cand_d.year, cand_d.month, cand_d.day, hour, minute, tzinfo=local_now.tzinfo)
        prev_t, next_t = (cand - step, cand) if cand > local_now else (cand, cand + step)
        return {"kind": kind, "prev_trigger": prev_t, "next_trigger": next_t, "slot_key": prev_t.date().isoformat(), "catch_up_hours": float(schedule.get("catch_up_hours", 36 if is_w else 6))}
    if kind == "weekdays":
        hour, minute = int(schedule.get("hour", 8)), int(schedule.get("minute", 30))
        today_cand = datetime(local_now.year, local_now.month, local_now.day, hour, minute, tzinfo=local_now.tzinfo)
        if local_now.weekday() < 5:
            prev_t = today_cand if today_cand <= local_now else _step_weekday_trigger(today_cand, -1)
            next_t = today_cand if today_cand > local_now else _step_weekday_trigger(today_cand, 1)
        else:
            prev_t = _step_weekday_trigger(today_cand, -1)
            next_t = _step_weekday_trigger(today_cand, 1)
        return {"kind": kind, "prev_trigger": prev_t, "next_trigger": next_t, "slot_key": prev_t.date().isoformat(), "catch_up_hours": float(schedule.get("catch_up_hours", 6))}
    if kind == "interval_hours":
        every = float(schedule.get("every_hours", 24))
        if last_success_at is None:
            prev_t = next_t = local_now
        else:
            last_local = to_local_dt(last_success_at)
            next_t = last_local + timedelta(hours=every)
            prev_t = next_t if next_t <= local_now else last_local
        return {"kind": kind, "prev_trigger": prev_t, "next_trigger": next_t, "slot_key": slot_key_for_trigger("interval_hours", prev_t), "catch_up_hours": every}
    raise ValueError(f"Unsupported schedule kind: {kind}")


def compute_next_runs(
    schedule: dict[str, Any], now: datetime | None = None, *, count: int = 3,
    last_success_at: datetime | None = None, skip_slot: str | None = None, completed_slots: set[str] | None = None,
) -> list[str]:
    """Return the next `count` concrete local ISO execution timestamps (honoring skip_slot)."""
    ok, _ = validate_schedule(schedule)
    if not ok or count <= 0:
        return []
    local_now, kind = to_local_dt(now), schedule.get("kind")
    if kind == "manual":
        return []
    win = compute_schedule_window(schedule, now=local_now, last_success_at=last_success_at)
    done = completed_slots or set()
    clean_skip = str(skip_slot or "").strip() or None
    if kind == "once":
        nxt = win.get("next_trigger")
        if nxt is None:
            return []
        sk = slot_key_for_trigger("once", nxt)
        return [] if (sk in done or (clean_skip and sk == clean_skip)) else [nxt.isoformat()]

    out: list[str] = []
    cur: datetime | None = win.get("next_trigger")
    if cur is None:
        return []
    if kind == "interval_hours":
        every = timedelta(hours=float(schedule.get("every_hours", 24)))
        if cur < local_now:
            cur = local_now
        for _ in range(count + 4):
            if len(out) >= count:
                break
            sk = slot_key_for_trigger("interval_hours", cur)
            if not (clean_skip and sk == clean_skip):
                out.append(cur.isoformat())
            cur = cur + every
        return out

    for _ in range(count + 4):
        if len(out) >= count:
            break
        sk = slot_key_for_trigger(kind, cur)
        if not (clean_skip and sk == clean_skip):
            out.append(cur.isoformat())
        if kind == "weekly":
            cur = cur + timedelta(days=7)
        elif kind == "daily":
            cur = cur + timedelta(days=1)
        elif kind == "weekdays":
            cur = _step_weekday_trigger(cur, 1)
    return out


def evaluate_due(
    routine: dict[str, Any], now: datetime | None = None, host: str | None = None,
    completed_slots: set[str] | None = None, last_attempt: dict[str, Any] | None = None,
    last_success_at: datetime | None = None, retry_backoff_minutes: int = 30, max_retries_per_slot: int = 3,
    skip_slot: str | None = None,
) -> dict[str, Any]:
    """Decide whether a routine is currently due to run (including wake catch-up and user skip_slot)."""
    local_now, schedule = to_local_dt(now), routine.get("schedule") or {}
    ok, err = validate_schedule(schedule)
    if not ok:
        return {"due": False, "reason": f"invalid_schedule: {err}", "slot_key": None, "next_trigger": None, "next_in_seconds": None, "next_runs": [], "skip_slot": None, "skipped_next": False, "skipped_trigger": None}

    kind = schedule.get("kind")
    eff_skip = str(skip_slot if skip_slot is not None else (routine.get("skip_slot") or "")).strip() or None
    win = compute_schedule_window(schedule, now=local_now, last_success_at=last_success_at)
    prev_t, raw_next_t, slot_key = win["prev_trigger"], win["next_trigger"], win["slot_key"]
    next_runs = compute_next_runs(schedule, now=local_now, count=3, last_success_at=last_success_at, skip_slot=eff_skip, completed_slots=completed_slots)

    skipped_next = False
    skipped_trigger: str | None = None
    if eff_skip and raw_next_t is not None and slot_key_for_trigger(kind, raw_next_t) == eff_skip:
        skipped_next = True
        skipped_trigger = raw_next_t.isoformat()
    elif eff_skip and slot_key and slot_key == eff_skip and prev_t is not None:
        skipped_next = True
        skipped_trigger = prev_t.isoformat()

    eff_next_dt = parse_iso_dt(next_runs[0]) if next_runs else (None if skipped_next else raw_next_t)
    eff_next_iso = eff_next_dt.astimezone(local_now.tzinfo).isoformat() if eff_next_dt is not None else None
    eff_next_sec = max(0, int((eff_next_dt.astimezone(local_now.tzinfo) - local_now).total_seconds())) if eff_next_dt is not None else None

    base = {
        "slot_key": slot_key,
        "prev_trigger": prev_t.isoformat() if prev_t is not None else None,
        "next_trigger": eff_next_iso,
        "next_in_seconds": eff_next_sec,
        "next_runs": next_runs,
        "skip_slot": eff_skip,
        "skipped_next": skipped_next,
        "skipped_trigger": skipped_trigger,
        "schedule_label": format_schedule_cn(schedule),
    }
    if not routine.get("enabled", True):
        return {**base, "due": False, "reason": "disabled"}
    if kind == "manual":
        return {**base, "due": False, "reason": "manual_only"}
    only_hosts = routine.get("only_on_hosts") or []
    if only_hosts and host and not host_matches(host, only_hosts):
        return {**base, "due": False, "reason": f"host_filtered ({host})"}
    if eff_skip and slot_key and slot_key == eff_skip:
        return {**base, "due": False, "reason": "skipped_by_user"}
    if kind == "interval_hours":
        due = last_success_at is None or (raw_next_t is not None and local_now >= raw_next_t)
        return {**base, "due": due, "reason": "interval_elapsed" if due else "not_elapsed"}
    if slot_key and slot_key in (completed_slots or ()):
        return {**base, "due": False, "reason": "slot_already_completed"}
    if prev_t is None:
        return {**base, "due": False, "reason": "not_reached"}

    age = local_now - prev_t
    if age < timedelta(0):
        return {**base, "due": False, "reason": "not_reached"}
    if age > timedelta(hours=win["catch_up_hours"]):
        return {**base, "due": False, "reason": "outside_catch_up_window"}
    if last_attempt and last_attempt.get("slot_key") == slot_key and last_attempt.get("status") == "error":
        attempts = int(last_attempt.get("attempts") or 1)
        if attempts >= max_retries_per_slot:
            return {**base, "due": False, "reason": f"max_retries_reached ({attempts})"}
        last_dt = parse_iso_dt(last_attempt.get("attempted_at"))
        if last_dt is not None and (local_now - to_local_dt(last_dt)) < timedelta(minutes=retry_backoff_minutes):
            return {**base, "due": False, "reason": "retry_backoff"}
    reason = "on_time" if age <= timedelta(minutes=20) else f"catch_up (+{round(age.total_seconds() / 3600, 1)}h)"
    return {**base, "due": True, "reason": reason}


def _week_bounds(d: date) -> tuple[date, date]:
    mon = d - timedelta(days=d.weekday())
    return mon, mon + timedelta(days=6)


def resolve_review_week(ref_date: date, explicit_week_start: str | None = None) -> tuple[date, date]:
    if explicit_week_start:
        return _week_bounds(date.fromisoformat(explicit_week_start))
    return _week_bounds(ref_date if ref_date.weekday() == 6 else ref_date - timedelta(days=7))


def resolve_plan_week(ref_date: date, mode: str = "auto", explicit_week_start: str | None = None) -> tuple[date, date]:
    if explicit_week_start:
        return _week_bounds(date.fromisoformat(explicit_week_start))
    shift = 0 if mode == "current" else (7 if (mode == "next" or ref_date.weekday() >= 3) else 0)
    return _week_bounds(ref_date + timedelta(days=shift))
