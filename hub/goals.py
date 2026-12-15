#!/usr/bin/env python3
"""Goal progress engine for PersonOS (read-only, stat-cached)."""
from __future__ import annotations

import json
import math
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import common

ROOT = Path(__file__).resolve().parent.parent
GOALS_PATH = ROOT / "profile" / "goals.json"
GOALS_EXAMPLE_PATH = ROOT / "profile" / "goals.example.json"
BODY_ROOT = ROOT / "domains" / "body-tracing"
TEST_KEYWORDS = ("CP20", "复测", "FTP 测试")
MIN_VALID_SLEEP_H = 2.5
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")


def _read_json(path: Path) -> Any:
    data, err = common.read_json_stat_cached(path)
    return data if err is None else None


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        n = float(v)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def _to_date(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v or "")[:10])
    except ValueError:
        return None


def load_goals(path: Path | None = None) -> dict[str, Any]:
    target = path if path is not None else GOALS_PATH
    if not target.exists() and target.name == "goals.json":
        example = target.with_name("goals.example.json")
        if example.exists():
            target = example
    raw = _read_json(target)
    return raw if isinstance(raw, dict) else {}


def parse_range(value: Any) -> tuple[float, float] | None:
    if (s := _num(value)) is not None:
        return (s, s)
    nums = [float(n) for n in _NUM_RE.findall(str(value or ""))[:2]]
    return (min(nums), max(nums)) if nums else None


def range_label(rng: tuple[float, float] | None) -> str | None:
    return None if not rng else (f"{rng[0]:g}" if rng[0] == rng[1] else f"{rng[0]:g}–{rng[1]:g}")


def linear_slope(points: list[tuple[float, float]]) -> float | None:
    n = len(points)
    if n < 2:
        return None
    mx, my = sum(x for x, _ in points) / n, sum(y for _, y in points) / n
    den = sum((x - mx) ** 2 for x, _ in points)
    return (sum((x - mx) * (y - my) for x, y in points) / den) if den else None


def _item(key: str, title: str, **fields: Any) -> dict[str, Any]:
    return {"key": key, "title": title, "status": "unknown", "value_text": "—", "target_text": None, "progress_pct": None, "summary": "", "detail": None, "nudge": None, **fields}


def next_test(snapshot: dict[str, Any], today: date) -> dict[str, Any] | None:
    best: tuple[date, str] | None = None
    for w in (snapshot.get("cycling") or {}).get("planned_workouts") or []:
        if not isinstance(w, dict):
            continue
        name, d = str(w.get("name") or ""), _to_date(w.get("date") or w.get("start_date_local"))
        if d and d >= today and any(k in name for k in TEST_KEYWORDS) and (best is None or d < best[0]):
            best = (d, name)
    return {"date": best[0].isoformat(), "days_left": (best[0] - today).days, "name": best[1]} if best else None


def wkg_section(goals: dict[str, Any], snapshot: dict[str, Any], policy: dict[str, Any], today: date) -> dict[str, Any] | None:
    target = _num((goals.get("cycling") or {}).get("wkg_target"))
    if not target:
        return None
    cyc, bc = snapshot.get("cycling") or {}, snapshot.get("body_composition") or {}
    ftp, eftp, wkg, weight = _num(cyc.get("ftp")), _num(cyc.get("eftp")), _num(cyc.get("wkg")), _num(bc.get("weight_kg"))
    if wkg is None and ftp and weight:
        wkg = ftp / weight
    test, tgt_text = next_test(snapshot, today), f"{target:.1f} W/kg"
    raw: dict[str, Any] = {"target": target, "current": round(wkg, 2) if wkg else None, "ftp": ftp, "eftp": eftp, "weight_kg": weight, "next_test": test}
    if wkg is None:
        return {**raw, "item": _item("wkg", "功体比", target_text=tgt_text, summary="缺少 FTP 或体重数据，算不出功体比")}

    progress, details = round(min(100.0, wkg / target * 100)), []
    raw["progress_pct"] = progress
    if wkg >= target:
        status, summary = "good", f"已达到 {tgt_text}"
    else:
        status, summary = "info", f"离 {tgt_text} 还差 {target - wkg:.2f}"
        if ftp and weight:
            need_now = math.ceil(target * weight)
            raw.update(ftp_needed_now=need_now, gap_w_now=max(0, need_now - round(ftp)), weight_needed_at_ftp=round(ftp / target, 1))
            summary = f"按当前体重还差 {raw['gap_w_now']} W"
        if (gr := parse_range(policy.get("target_weight_kg") or bc.get("target_weight_kg"))) and ftp:
            gw = (gr[0] + gr[1]) / 2
            ng = math.ceil(target * gw)
            raw.update(goal_weight_kg=round(gw, 2), ftp_needed_at_goal_weight=ng, gap_w_at_goal_weight=max(0, ng - round(ftp)))
            details.append(f"降到目标体重 {range_label(gr)} kg 时需要 FTP {ng} W（还差 {raw['gap_w_at_goal_weight']} W）")
    nudge = f"eFTP {round(eftp)} W 比当前 FTP 高 {round(eftp - ftp)} W，复测后可能上调" if (eftp and ftp and eftp >= ftp * 1.03) else None
    if test:
        when = "今天" if test["days_left"] == 0 else f"{test['days_left']} 天后"
        details.append(f"下一次测试：{test['date'][5:]}（{when}）")
    return {**raw, "item": _item("wkg", "功体比", status=status, value_text=f"{wkg:.2f}", target_text=tgt_text, progress_pct=progress, summary=summary, detail="；".join(details) or None, nudge=nudge)}


def weight_section(goals: dict[str, Any], snapshot: dict[str, Any], policy: dict[str, Any], days: list[dict[str, Any]], today: date) -> dict[str, Any] | None:
    bc = snapshot.get("body_composition") or {}
    rng = parse_range(policy.get("target_weight_kg") or bc.get("target_weight_kg"))
    if not rng:
        return None
    cfg = goals.get("weight") or {}
    window, min_pw, max_loss = int(_num(cfg.get("trend_window_days")) or 42), _num(cfg.get("min_weigh_ins_per_week")) or 3.0, _num(cfg.get("max_loss_pct_per_week")) or 1.0
    samples = {d: w for row in days if (d := _to_date((row or {}).get("date"))) and (w := _num(((row or {}).get("health") or {}).get("weight_kg"))) and d <= today}
    if (bd := _to_date(bc.get("weight_date"))) and (bw := _num(bc.get("weight_kg"))) and bd <= today:
        samples.setdefault(bd, bw)
    tgt_text = f"{range_label(rng)} kg"
    if not samples:
        return {"target_range": list(rng), "item": _item("weight", "体重", target_text=tgt_text, summary="还没有称重记录", nudge=f"每周至少称 {min_pw:g} 次（晨起空腹），才能看出趋势")}

    latest_d = max(samples)
    latest, lo, hi = samples[latest_d], rng[0], rng[1]
    in_w = sorted((d, w) for d, w in samples.items() if d >= today - timedelta(days=window))
    w28 = sum(1 for d in samples if d >= today - timedelta(days=28))
    to_upper = latest - hi
    span = (in_w[-1][0] - in_w[0][0]).days if len(in_w) >= 2 else 0
    tr = f"近 {window // 7} 周只有 {len(in_w)} 次称重，至少要 4 次才能判断趋势" if len(in_w) < 4 else (f"近 {window // 7} 周的 {len(in_w)} 次称重集中在 {span + 1} 天内，要跨 2 周以上才能判断趋势" if span < 14 else None)
    raw: dict[str, Any] = {"target_range": list(rng), "latest_kg": latest, "latest_date": latest_d.isoformat(), "days_since_latest": (today - latest_d).days, "weigh_ins_28d": w28, "weigh_ins_window": len(in_w), "window_days": window, "to_target_kg": round(max(0.0, to_upper), 1), "trend_reason": tr}
    per_w = pct = None
    if tr is None:
        per_w = (linear_slope([((d - in_w[0][0]).days, w) for d, w in in_w]) or 0.0) * 7
        pct = per_w / latest * 100
        raw.update(rate_kg_per_week=round(per_w, 2), rate_pct_per_week=round(pct, 2))

    detail = None
    if lo <= latest <= hi:
        status, summary = "good", "已在目标区间"
    elif latest < lo:
        status, summary = "caution", f"低于目标区间 {lo - latest:.1f} kg"
    elif per_w is None:
        status, summary, detail = "info", f"距目标上限还差 {to_upper:.1f} kg", tr
    elif pct <= -max_loss:
        status, summary, detail = "caution", f"每周 {pct:.1f}%，掉得偏快", f"超过每周 {max_loss:g}% 的护肌上限，注意蛋白与训练碳水"
    elif per_w <= -0.1:
        eta = math.ceil(to_upper / -per_w)
        raw["eta_weeks"] = eta
        status, summary, detail = "good", f"按趋势约 {eta} 周进入目标区间", f"近 {window // 7} 周每周 {per_w:+.2f} kg，距目标上限 {to_upper:.1f} kg"
    elif per_w < 0.1:
        status, summary, detail = "caution", f"近 {window // 7} 周基本持平", f"每周 {per_w:+.2f} kg，距目标上限 {to_upper:.1f} kg"
    else:
        status, summary, detail = "alert", f"近 {window // 7} 周在上升", f"每周 {per_w:+.2f} kg，距目标上限 {to_upper:.1f} kg"

    nudge = f"近 4 周称重 {w28} 次，建议每周至少 {min_pw:g} 次（晨起空腹）" if w28 < min_pw * 4 else None
    return {**raw, "item": _item("weight", "体重", status=status, value_text=f"{latest:.1f}", target_text=tgt_text, progress_pct=100 if latest <= hi else None, summary=summary, detail=detail, nudge=nudge)}


def sleep_section(goals: dict[str, Any], days: list[dict[str, Any]], today: date) -> dict[str, Any] | None:
    cfg = goals.get("sleep") or {}
    target = _num(cfg.get("target_hours"))
    if not target:
        return None
    window = int(_num(cfg.get("window_nights")) or 14)
    by_d = {d: h for row in days if (d := _to_date((row or {}).get("date"))) and (h := _num(((row or {}).get("health") or {}).get("sleep_hours"))) is not None and h >= MIN_VALID_SLEEP_H}
    nights = [(today - timedelta(days=i), by_d[today - timedelta(days=i)]) for i in range(window) if (today - timedelta(days=i)) in by_d]
    tgt_text = f"每晚 {target:g} h"
    if not nights:
        return {"target_hours": target, "item": _item("sleep", "睡眠", target_text=tgt_text, summary="缺少近期睡眠数据")}
    met, avg = sum(1 for _, h in nights if h >= target), sum(h for _, h in nights) / len(nights)
    streak = 0
    for _, h in nights:
        if h < target:
            break
        streak += 1
    ratio = met / len(nights)
    status = "good" if ratio >= 0.7 else ("caution" if ratio >= 0.4 else "alert")
    detail = f"平均 {avg:.1f} h" + (f"，已连续 {streak} 晚达标" if streak >= 2 else "") + (f"（{window - len(nights)} 晚缺数据）" if len(nights) < window else "")
    return {"target_hours": target, "nights": len(nights), "nights_met": met, "avg_hours": round(avg, 2), "streak": streak, "item": _item("sleep", "睡眠", status=status, value_text=f"{met}/{len(nights)}", target_text=tgt_text, progress_pct=round(ratio * 100), summary=f"近 {len(nights)} 晚有 {met} 晚睡够 {target:g} h", detail=detail)}


def intake_section(snapshot: dict[str, Any], today: date) -> dict[str, Any] | None:
    intake = snapshot.get("intake") or {}
    pg = _num(intake.get("protein_goal_g"))
    rows = [r for r in intake.get("trailing_7d") or [] if isinstance(r, dict) and (_to_date(r.get("date")) or today) < today]
    if not rows or not pg:
        return None
    logged = [r for r in rows if (_num(r.get("protein")) or 0) > 0 or (_num(r.get("carbs")) or 0) > 0]
    p_log = [r for r in rows if (_num(r.get("protein")) or 0) > 0]
    pd, pm, missing = len(p_log), sum(1 for r in p_log if (_num(r.get("protein")) or 0) >= pg), len(rows) - len(logged)
    status = "caution" if (len(logged) * 2 < len(rows) or pd == 0) else ("good" if pm >= 0.7 * pd else ("caution" if pm >= 0.4 * pd else "alert"))
    c_cnt = sum(1 for r in rows if (_num(r.get("carbs")) or 0) > 0)
    summary = f"近 {len(rows)} 天记录了 {len(logged)} 天{'' if len(logged) == pd else f'（含蛋白 {pd} 天）'}，蛋白达标 {pm} 天"
    return {
        "days": len(rows), "logged_days": len(logged), "protein_logged_days": pd, "protein_met_days": pm,
        "item": _item("intake", "蛋白与碳水", status=status, value_text=f"{pm}/{pd}" if pd else "—", target_text=f"蛋白 {pg:g} g/天", progress_pct=round(pm / pd * 100) if pd else None, summary=summary, detail=f"已记录碳水 {c_cnt} 天" if c_cnt else None, nudge=f"有 {missing} 天没有记录；没记录的日子算缺数据，不算未达标" if missing else None),
    }


def build_goals(snapshot: dict[str, Any] | None = None, policy: dict[str, Any] | None = None, days: list[dict[str, Any]] | None = None, now: datetime | None = None, goals: dict[str, Any] | None = None, body_root: Path | None = None) -> dict[str, Any]:
    root = body_root or BODY_ROOT
    if snapshot is None:
        snapshot = _read_json(root / "data" / "unified" / "snapshot.json")
    if policy is None:
        policy = _read_json(root / "config" / "policy.json")
    if days is None:
        daily = _read_json(root / "data" / "unified" / "daily.json")
        days = (daily or {}).get("days") if isinstance(daily, dict) else []
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    policy = policy if isinstance(policy, dict) else {}
    days = [d for d in (days or []) if isinstance(d, dict)]
    goals = goals if goals is not None else load_goals()
    today = (now or datetime.now()).astimezone().date()
    if not snapshot:
        return {"available": False, "reason": "缺少身体快照", "items": []}

    secs = {"wkg": wkg_section(goals, snapshot, policy, today), "weight": weight_section(goals, snapshot, policy, days, today), "sleep": sleep_section(goals, days, today), "intake": intake_section(snapshot, today)}
    items = [s["item"] for s in secs.values() if s]
    parts: list[str] = []
    wk, wt, sl, it_ = secs["wkg"], secs["weight"], secs["sleep"], secs["intake"]
    if wk:
        if wk.get("gap_w_now"):
            parts.append(f"{wk['item']['target_text']} 还差 {wk['gap_w_now']} W")
        elif wk["item"]["status"] == "good":
            parts.append(wk["item"]["summary"])
    if wt and wt["item"]["status"] != "unknown":
        parts.append(f"体重还差 {wt['to_target_kg']:.1f} kg" if (wt.get("trend_reason") and wt.get("to_target_kg")) else f"体重{wt['item']['summary']}")
    if sl and sl.get("nights"):
        parts.append(f"睡够 {sl['target_hours']:g} h：{sl['nights_met']}/{sl['nights']} 晚")
    if it_:
        parts.append("近期饮食没有记录" if not it_["logged_days"] else (f"蛋白达标 {it_['protein_met_days']}/{it_['protein_logged_days']} 天" if it_.get("protein_logged_days") else f"近 {it_['days']} 天记录了 {it_['logged_days']} 天饮食（缺蛋白记录）"))
    return {"available": bool(items), "as_of": today.isoformat(), "headline": " · ".join(parts), "items": items, **{k: {kk: vv for kk, vv in v.items() if kk != "item"} for k, v in secs.items() if v}}


if __name__ == "__main__":
    print(json.dumps(build_goals(), ensure_ascii=False, indent=2))
