#!/usr/bin/env python3
"""0-token built-in `daily_morning_brief` routine handler.

Read-only aggregation of today's schedule/reminders/high-priority triage (deduped against
readiness), training readiness & workout plan, and daily nutrition targets (protein, carbs,
reference calories / remaining budget — strictly no water tracking and zero sensitive financial
amounts, balances, share counts, card numbers, or secrets).
"""
from __future__ import annotations

import hashlib
import math
import re
import sys
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any

from . import body_common as bc
from .. import scheduler, store

_HUB_DIR = str(Path(__file__).resolve().parents[2] / "hub")
if _HUB_DIR not in sys.path:
    sys.path.insert(0, _HUB_DIR)

import aggregate  # noqa: E402
import common  # noqa: E402
import company_cards  # noqa: E402
import notify  # noqa: E402

READINESS_COPY: dict[str, tuple[str, str]] = {
    "green": ("可上强度", "状态充沛，可以按计划上强度"),
    "amber": ("降强度", "轻度疲劳，今天降强度、控总量"),
    "red": ("以休息为主", "恢复受压，今天休息或只做极轻有氧"),
}

_CURRENCY_PHRASE_RE = re.compile(
    r"(?:(?:约|共|达|为|含|应还|待还|消费|支出|入账|余额|金额|扣款|账单|欠款)\s*)?"
    r"(?:(?:US\$|HK\$|RMB|CNY|USD|HKD|EUR|GBP|¥|￥|\$|€|£)\s*\d[\d,]*(?:\.\d+)?(?:\s*[万千百亿kKmMbB])?"
    r"|\d[\d,]*(?:\.\d+)?\s*(?:万元|亿元|美元|港币|港元|人民币|块钱|元|块|股|手|份))",
    re.IGNORECASE,
)
_CARD_NUM_RE = re.compile(r"(?<!\d)(?:\d{16,19}|(?:\d{4}[\s-]){3}\d{4,7})(?!\d)")
_WS_RE = re.compile(r"\s+")
_PUNCT_TIDY_RE = re.compile(r"[（(]\s*[)）]")


def _to_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        n = float(val)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def _parse_date(val: Any) -> date | None:
    try:
        return date.fromisoformat(str(val or "")[:10])
    except ValueError:
        return None


def _resolve_hub_data_dir(personos_root: Path, ctx: dict[str, Any]) -> Path:
    if explicit := ctx.get("hub_data_dir"):
        return Path(explicit)
    try:
        if personos_root.resolve() == aggregate.ROOT.resolve():
            return aggregate.DATA_DIR
    except OSError:
        pass
    return personos_root / "hub" / "data"


def _scrub_brief_text(text: Any, *, fallback: str = "") -> str:
    """Remove any currency amounts, share counts, card numbers, local paths, or secrets."""
    raw = str(text or "").strip()
    if not raw:
        return fallback
    cleaned = _CURRENCY_PHRASE_RE.sub("", raw)
    cleaned = _CARD_NUM_RE.sub("", cleaned)
    cleaned = notify._FILE_URL_RE.sub("", cleaned)
    cleaned = notify._UNIX_PATH_RE.sub("", cleaned)
    cleaned = notify._REL_CODE_PATH_RE.sub("", cleaned)
    cleaned = _PUNCT_TIDY_RE.sub("", cleaned)
    cleaned = _WS_RE.sub(" ", cleaned).strip(" ：:·-—，,；;")
    if not cleaned or notify.has_sensitive_content(cleaned):
        return fallback
    return cleaned


def _load_calendar_for_day(hub_data_dir: Path, local_now: datetime, ref_date: date) -> dict[str, Any]:
    path = hub_data_dir / "calendar_today.json"
    raw = bc.read_json_safe(path)
    if not isinstance(raw, dict):
        return {"available": False, "synced_at": None, "today_events": [], "reminders": [], "reminders_total": 0}

    tz = local_now.tzinfo
    today_events: list[dict[str, Any]] = []
    for item in raw.get("events") or []:
        if not isinstance(item, dict):
            continue
        title = _scrub_brief_text(item.get("title"), fallback="")
        if not title:
            continue
        all_day = bool(item.get("all_day", False))
        sdt = common.parse_iso_dt(item.get("start"))
        edt = common.parse_iso_dt(item.get("end"))
        if sdt is not None:
            sl = sdt.astimezone(tz)
            el = edt.astimezone(tz) if edt is not None else sl
            is_today = (sl.date() <= ref_date <= el.date()) if all_day else (sl.date() == ref_date)
            local_time = "全天" if all_day else sl.strftime("%H:%M")
        else:
            is_today = bool(item.get("is_today", False))
            local_time = "全天" if all_day else str(item.get("local_time") or "").strip() or "时间待定"
        if not is_today:
            continue
        today_events.append({
            "title": title,
            "time": local_time,
            "all_day": all_day,
            "calendar": _scrub_brief_text(item.get("calendar"), fallback=""),
            "location": _scrub_brief_text(item.get("location"), fallback=""),
        })
    today_events.sort(key=lambda e: (0 if e["all_day"] else 1, e["time"], e["title"]))

    reminders: list[dict[str, Any]] = []
    for item in raw.get("reminders") or []:
        if not isinstance(item, dict):
            continue
        title = _scrub_brief_text(item.get("title"), fallback="")
        if not title:
            continue
        prio = int(item.get("priority") or 0)
        prio_rank = 0 if 1 <= prio <= 4 else (1 if prio == 5 else (2 if 6 <= prio <= 9 else 3))
        ddt = common.parse_iso_dt(item.get("due"))
        if ddt is not None:
            dl = ddt.astimezone(tz)
            due_date = dl.date()
            is_today = due_date == ref_date
            overdue = dl < local_now
            due_sort = dl.isoformat()
            tag = "已逾期" if overdue else ("今天" if is_today else due_date.strftime("%m-%d"))
        else:
            is_today = bool(item.get("is_today", False))
            overdue = bool(item.get("overdue", False))
            due_sort = "9999-12-31"
            tag = "已逾期" if overdue else ("今天" if is_today else "")
        reminders.append({
            "title": title,
            "priority": prio,
            "prio_rank": prio_rank,
            "overdue": overdue,
            "is_today": is_today,
            "due_sort": due_sort,
            "tag": tag,
            "list": _scrub_brief_text(item.get("list"), fallback=""),
        })
    reminders.sort(key=lambda r: (0 if r["overdue"] else (1 if r["is_today"] else 2), r["prio_rank"], r["due_sort"], r["title"]))
    return {
        "available": True,
        "synced_at": raw.get("synced_at"),
        "today_events": today_events,
        "reminders": reminders[:5],
        "reminders_total": len(reminders),
    }


def _triage_id(*parts: Any) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]


def _load_triage_state(hub_data_dir: Path) -> tuple[set[str], dict[str, datetime]]:
    raw = bc.read_json_safe(hub_data_dir / "triage_state.json")
    if not isinstance(raw, dict):
        return set(), {}
    resolved = {str(k) for k in (raw.get("resolved") or {})}
    snoozed: dict[str, datetime] = {}
    for k, v in (raw.get("snoozed") or {}).items():
        if isinstance(v, dict) and (udt := common.parse_iso_dt(v.get("until"))):
            snoozed[str(k)] = udt
    return resolved, snoozed


def _load_high_priority_triage(
    personos_root: Path,
    hub_data_dir: Path,
    now_utc: datetime,
    ref_date: date,
    runs_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Collect actionable high/medium triage items (excluding readiness & sensitive amounts)."""
    items: list[dict[str, Any]] = []

    # 1. Cashflow actionable alerts (excluding dismissed & setup_hint; strictly redacted)
    cf_dir = personos_root / "domains" / "cashflow"
    if cf_dir.exists():
        _, cf_snap, cf_err, _ = aggregate.select_latest_cashflow_snapshot(cf_dir)
        if not cf_err and isinstance(cf_snap, dict):
            dismissed: set[str] = set()
            fa_raw = bc.read_json_safe(hub_data_dir / "finance_alerts_state.json")
            if isinstance(fa_raw, dict):
                dismissed = {str(x) for x in (fa_raw.get("dismissed_ids") or []) if x}
            allowed_cf = {"billing_problem", "cmb_due_date", "upcoming_renewal", "budget_overrun", "category_overrun"}
            for a in cf_snap.get("alerts") or []:
                if not isinstance(a, dict):
                    continue
                kind, sev = str(a.get("kind") or ""), str(a.get("severity") or "info")
                if kind not in allowed_cf or a.get("actionable") is False or sev not in ("high", "medium"):
                    continue
                aid = str(a.get("id") or "")
                raw_title = str(a.get("title") or "")
                if aid in dismissed or f"fin-alert-{aid or raw_title}" in dismissed:
                    continue
                tid = _triage_id("cashflow", aid) if aid else _triage_id("cashflow", kind, raw_title)
                safe_title = _scrub_brief_text(raw_title, fallback="账单与订阅有待处理提醒")
                items.append({"id": tid, "kind": f"cashflow_{kind}", "severity": sev, "domain_label": "账单", "title": safe_title})

    # 2. Investing company cards due for review within 7 days (price-blind)
    wiki_dir = personos_root / "domains" / "llm-wiki"
    cdir = wiki_dir / "20-wiki" / "investing" / "companies"
    if cdir.exists():
        for cp in sorted(cdir.glob("*/index.md")):
            if store.is_icloud_dataless(cp):
                continue
            try:
                card = company_cards.parse_company_card(
                    cp,
                    wiki_dir=wiki_dir,
                    today=ref_date,
                    parse_frontmatter_fn=common.parse_frontmatter,
                    days_until_fn=lambda ds, td: ((d - td).days if (d := _parse_date(ds)) else None),
                    include_full=False,
                )
            except Exception:
                continue
            d = card.get("days_to_review")
            if isinstance(d, int) and d <= 7:
                comp = _scrub_brief_text(card.get("display_name") or card.get("company"), fallback="关注公司")
                d_txt = f"还有 {d} 天复核" if d > 0 else ("今天到期复核" if d == 0 else f"复核已逾期 {abs(d)} 天")
                items.append({
                    "id": _triage_id("review", card.get("company") or comp, card.get("next_review")),
                    "kind": "review",
                    "severity": "high" if d < 0 else "medium",
                    "domain_label": "投资复核",
                    "title": f"{comp} {d_txt}",
                })

    # 3. Portfolio ledger conflicts / duplicates (count only — never touch positions or values)
    port_dir = personos_root / "domains" / "portfolio"
    if port_dir.exists():
        _, port_data, port_err, _ = aggregate.select_latest_portfolio_export(port_dir)
        if not port_err and isinstance(port_data, dict):
            led = port_data.get("ledger") or {}
            n_led = len(led.get("conflicts") or [])
            n_dup = len(led.get("possibleDuplicates") or [])
            if n_led or n_dup:
                parts = ([f"账本冲突 {n_led} 处"] if n_led else []) + ([f"疑似重复成交 {n_dup} 笔"] if n_dup else [])
                items.append({
                    "id": _triage_id("ledger", n_led, n_dup),
                    "kind": "ledger",
                    "severity": "high" if n_led else "medium",
                    "domain_label": "资产账本",
                    "title": "需手动裁决：" + "、".join(parts),
                })

    # 4. Routines errors & pending drafts (excluding memory_dream & daily_morning_brief itself)
    eff_runs_dir = runs_dir or (personos_root / "routines" / "data" / "runs")
    cfg_path = personos_root / "routines" / "config.json"
    if cfg_path.exists():
        cfg = store.load_config(cfg_path)
        for r in cfg.get("routines") or []:
            rid = str(r.get("id") or "")
            if not rid or rid == "daily_morning_brief":
                continue
            latest_list = store.list_runs(routine_id=rid, limit=1, runs_dir=eff_runs_dir)
            if not latest_list:
                continue
            latest = latest_list[0]
            if latest.get("status") == "error":
                items.append({
                    "id": _triage_id("routine_error", rid, latest.get("run_id")),
                    "kind": "routine_error",
                    "severity": "high",
                    "domain_label": "定时任务",
                    "title": _scrub_brief_text(f"{r.get('name') or rid}运行失败", fallback="定时任务运行失败"),
                })
            elif latest.get("awaiting_confirmation") and latest.get("doc_path") and rid != "memory_dream":
                age_h = common.hours_since(common.parse_iso_dt(latest.get("finished_at")), now_utc)
                if age_h is not None and age_h <= 72:
                    title = _scrub_brief_text(latest.get("title") or r.get("name"), fallback="定时任务草稿")
                    items.append({
                        "id": _triage_id("routine_draft", latest.get("run_id") or latest["doc_path"]),
                        "kind": "routine_draft",
                        "severity": "medium",
                        "domain_label": "训练计划" if rid == "weekly_training_plan" else "定时任务",
                        "title": f"{title} 待你确认",
                    })

    # 5. Memory due decisions
    mem_dir = hub_data_dir / f"memory--{aggregate.safe_hostname()}"
    dec_raw = bc.read_json_safe(mem_dir / "decisions.json")
    if isinstance(dec_raw, dict):
        for dec in dec_raw.get("decisions") or []:
            if not isinstance(dec, dict) or dec.get("status") != "active":
                continue
            rd_dt = _parse_date(dec.get("review_date"))
            if rd_dt is None or rd_dt > ref_date:
                continue
            days = (rd_dt - ref_date).days
            dstr = f"已逾期 {abs(days)} 天" if days < 0 else "今日到期"
            title = _scrub_brief_text(dec.get("title"), fallback="到期决策")
            items.append({
                "id": _triage_id("decision_due", dec.get("id"), dec.get("review_date")),
                "kind": "decision_due",
                "severity": "high" if days < 0 else "medium",
                "domain_label": "决策复盘",
                "title": f"决策待复盘：{title}（{dstr}）",
            })

    # Filter resolved / snoozed & strictly exclude `readiness` (already covered in training section)
    resolved, snoozed = _load_triage_state(hub_data_dir)
    visible: list[dict[str, Any]] = []
    for it in items:
        if it.get("kind") == "readiness":
            continue
        tid = str(it.get("id") or "")
        if tid in resolved:
            continue
        if (until := snoozed.get(tid)) is not None and until > now_utc:
            continue
        visible.append(it)

    rank = {"high": 0, "medium": 1, "info": 2}
    visible.sort(key=lambda x: (rank.get(str(x.get("severity")), 9), str(x.get("title") or "")))
    return visible[:5]


def _format_strength_session(session: dict[str, Any]) -> str:
    title = str(session.get("title") or "力量训练").strip()
    main_ex = next((e for e in (session.get("exercises") or []) if isinstance(e, dict) and (e.get("key") == "main" or e.get("role") == "main")), None)
    if not isinstance(main_ex, dict):
        return title
    parts: list[str] = []
    ex_name = str(main_ex.get("name") or "").strip()
    if ex_name:
        parts.append(ex_name)
    w = _to_float(main_ex.get("weight"))
    if w is not None and w > 0:
        parts.append(f"{w:g} kg")
    sets, reps = main_ex.get("sets"), main_ex.get("reps")
    if sets and reps:
        parts.append(f"{sets}×{reps}")
    rpe = str(main_ex.get("rpe") or "").strip()
    detail = " ".join(parts)
    if rpe:
        detail = f"{detail}，RPE {rpe}" if detail else f"RPE {rpe}"
    if session.get("deload"):
        detail = f"减量 · {detail}" if detail else "减量"
    return f"{title}（{detail}）" if detail else title


def _analyze_training_and_nutrition(
    personos_root: Path,
    ref_date: date,
) -> dict[str, Any]:
    body_root = personos_root / "domains" / "body-tracing"
    snap_path = body_root / "data" / "unified" / "snapshot.json"
    policy_path = body_root / "config" / "policy.json"
    store.ensure_local([snap_path, policy_path], timeout_sec=15.0)
    snap = bc.read_json_safe(snap_path)
    policy = bc.read_json_safe(policy_path)
    snap_d = snap if isinstance(snap, dict) else {}
    policy_d = policy if isinstance(policy, dict) else {}
    if not snap_d:
        return {"available": False}

    today_iso = ref_date.isoformat()
    rd = snap_d.get("readiness") if isinstance(snap_d.get("readiness"), dict) else {}
    level = str(rd.get("level") or "").strip().lower()
    rd_label, rd_headline = READINESS_COPY.get(level, ("待同步", "还没有今天的恢复数据"))
    rd_reasons = [str(x).strip() for x in (rd.get("reasons") or []) if str(x).strip()][:2]

    # Compute effective lag days (honestly accounts for both health lag and stale snapshot)
    rd_lag = int(rd["data_lag_days"]) if isinstance(rd.get("data_lag_days"), (int, float)) and not isinstance(rd.get("data_lag_days"), bool) else 0
    as_of_dt = _parse_date(snap_d.get("as_of_date"))
    snap_lag = max(0, (ref_date - as_of_dt).days) if as_of_dt else 0
    lag_days = max(rd_lag, snap_lag)

    sigs = rd.get("signals") if isinstance(rd.get("signals"), dict) else {}
    hrv_sig = sigs.get("hrv") if isinstance(sigs.get("hrv"), dict) else {}
    rhr_sig = sigs.get("rhr") if isinstance(sigs.get("rhr"), dict) else {}
    sleep_sig = sigs.get("sleep") if isinstance(sigs.get("sleep"), dict) else {}
    acwr_sig = sigs.get("acwr") if isinstance(sigs.get("acwr"), dict) else {}

    hrv_val = _to_float(hrv_sig.get("overnight_value") if hrv_sig.get("overnight_value") is not None else hrv_sig.get("value"))
    rhr_val = _to_float(rhr_sig.get("value"))
    sleep_val = _to_float(sleep_sig.get("hours"))
    acwr_val = _to_float(acwr_sig.get("value"))
    sig_dates = [d for d in (hrv_sig.get("as_of"), sleep_sig.get("as_of"), rhr_sig.get("as_of")) if _parse_date(d)]
    latest_health_date = max(sig_dates) if sig_dates else (str(snap_d.get("as_of_date") or "")[:10] or None)
    if latest_health_date and (lh_dt := _parse_date(latest_health_date)):
        lag_days = max(lag_days, max(0, (ref_date - lh_dt).days))

    # Match today's workout slot
    this_week = snap_d.get("this_week") if isinstance(snap_d.get("this_week"), list) else []
    today_slot = next((d for d in this_week if isinstance(d, dict) and str(d.get("date") or "")[:10] == today_iso), None)
    fallback_bp = bc.DEFAULT_WEEKLY_BLUEPRINT[ref_date.weekday()]
    bp_cyc = str((today_slot or {}).get("blueprint_cycling") or "").strip()
    bp_str = str((today_slot or {}).get("blueprint_strength") or "").strip()

    planned_cyc = [w for w in ((today_slot or {}).get("planned_cycling") or []) if isinstance(w, dict) and str(w.get("name") or "").strip()]
    actual_cyc = [w for w in ((today_slot or {}).get("actual_cycling") or []) if isinstance(w, dict)]
    actual_str = [w for w in ((today_slot or {}).get("actual_strength") or []) if isinstance(w, dict)]

    # Intervals.icu planned workout is authoritative for cycling
    if planned_cyc:
        cyc_parts = []
        for w in planned_cyc:
            wname = str(w.get("name") or "").strip()
            dur_h = _to_float(w.get("duration_hours"))
            if dur_h and "min" not in wname.lower() and "m" not in wname.lower():
                wname = f"{wname}（{round(dur_h * 60)}m）"
            cyc_parts.append(wname)
        cycling_text = " + ".join(cyc_parts)
        cycling_short = str(planned_cyc[0].get("name") or "").split("｜")[0].strip()[:22]
        cycling_active = True
    elif bp_cyc:
        cycling_text = bp_cyc
        cycling_short = bp_cyc.split("（")[0].strip()[:18]
        cycling_active = "休息" not in bp_cyc and bp_cyc != "—"
    else:
        cycling_text = f"{fallback_bp['cycling']}（按周模板，未匹配到本周快照）"
        cycling_short = fallback_bp["cycling"].split("（")[0].strip()[:18]
        cycling_active = "休息" not in fallback_bp["cycling"]

    if actual_cyc:
        cycling_text = f"{cycling_text}（今日已完成）"

    # Strength session from dated `this_week_plan` first, then blueprint
    st_plan_list = ((snap_d.get("strength") or {}).get("this_week_plan") or []) if isinstance(snap_d.get("strength"), dict) else []
    st_today = next((s for s in st_plan_list if isinstance(s, dict) and str(s.get("date") or "")[:10] == today_iso), None)
    if st_today is not None:
        strength_text = _format_strength_session(st_today)
        strength_short = str(st_today.get("title") or "力量").strip()
        strength_active = True
    elif bp_str:
        strength_text = bp_str
        strength_short = bp_str.split("（")[0].split("/")[0].strip()[:12]
        strength_active = "休息" not in bp_str and bp_str != "—"
    else:
        strength_text = f"{fallback_bp['strength']}（按周模板，未匹配到本周快照）"
        strength_short = fallback_bp["strength"].split("（")[0].split("/")[0].strip()[:12]
        strength_active = "休息" not in fallback_bp["strength"]

    if actual_str:
        strength_text = f"{strength_text}（今日已完成）"

    # Fueling targets (protein, carbs, calories — NO water)
    fp = policy_d.get("fueling_policy") if isinstance(policy_d.get("fueling_policy"), dict) else {}
    weight_kg = _to_float((snap_d.get("body_composition") or {}).get("weight_kg"))
    cyc_probe = f"{cycling_text} {bp_cyc}"
    is_long_ride = cycling_active and any(tok in cyc_probe for tok in ("长骑", "长 Z2", "180", "195", "200", "210"))
    if is_long_ride or (cycling_active and strength_active):
        tier, tier_label, carb_mult = "heavy_double", "双练 / 长骑高消耗日", fp.get("heavy_double_carb_g_per_kg", [6.5, 8.0])
    elif cycling_active or strength_active:
        tier, tier_label, carb_mult = "moderate", "单课训练日", fp.get("moderate_carb_g_per_kg", [5.0, 6.0])
    else:
        tier, tier_label, carb_mult = "rest", "休息 / 恢复日", fp.get("rest_carb_g_per_kg", [3.0, 4.0])
    prot_mult = fp.get("protein_g_per_kg", [1.8, 2.2])
    on_bike_g_per_h = (fp.get("on_bike_carb_g_per_h_z2_long", [60, 80]) if is_long_ride else fp.get("on_bike_carb_g_per_h_hiit", [60, 90])) if cycling_active else None

    prot_range = [round(weight_kg * float(prot_mult[0])), round(weight_kg * float(prot_mult[1]))] if weight_kg else None
    carb_range = [round(weight_kg * float(carb_mult[0])), round(weight_kg * float(carb_mult[1]))] if weight_kg else None

    intake = snap_d.get("intake") if isinstance(snap_d.get("intake"), dict) else {}
    intake_is_today = str(intake.get("as_of_date") or "")[:10] == today_iso
    logged_protein_g = _to_float(intake.get("protein_g")) if intake_is_today else None
    logged_carbs_g = _to_float(intake.get("carbs_g")) if intake_is_today else None
    logged_calories_kcal = _to_float(intake.get("calories_kcal")) if intake_is_today else None
    if logged_protein_g is not None and logged_protein_g <= 0:
        logged_protein_g = None
    if logged_carbs_g is not None and logged_carbs_g <= 0:
        logged_carbs_g = None
    if logged_calories_kcal is not None and logged_calories_kcal <= 0:
        logged_calories_kcal = None

    # Energy / reference calories (aligned with hub/server.py load_body_payload)
    health = snap_d.get("health") if isinstance(snap_d.get("health"), dict) else {}
    tdee_7d_avg = _to_float(health.get("tdee_7d_avg"))
    today_rec, ref_rec = None, None
    for rec in reversed(health.get("recent_30d") or []):
        if not isinstance(rec, dict):
            continue
        b_v = _to_float(rec.get("basal_kcal"))
        a_v = _to_float(rec.get("active_kcal"))
        if b_v is None or a_v is None or b_v <= 0 or a_v < 0:
            continue
        if str(rec.get("date") or "")[:10] == today_iso:
            today_rec = rec
            break
        if ref_rec is None:
            ref_rec = rec

    is_same_day_burn = today_rec is not None
    erec = today_rec or ref_rec
    basal_k = round(float(erec["basal_kcal"])) if erec else None
    active_k = round(float(erec["active_kcal"])) if erec else None
    complete_burn = (basal_k + active_k) if (basal_k is not None and active_k is not None) else None
    total_burn = complete_burn if complete_burn is not None else (round(tdee_7d_avg) if tdee_7d_avg is not None else None)
    burn_ref_date = str((erec or {}).get("date") or "")[:10] or None

    rec_prot = int(round((prot_range[0] + prot_range[1]) / 2.0)) if prot_range else (int(round(pg)) if (pg := _to_float(intake.get("protein_goal_g"))) and pg > 0 else None)
    if carb_range:
        if is_same_day_burn and active_k is not None and active_k >= 900:
            rec_carbs: int | None = int(carb_range[1])
        elif is_same_day_burn and active_k is not None and active_k < 350:
            rec_carbs = int(carb_range[0])
        else:
            rec_carbs = int(round((carb_range[0] + carb_range[1]) / 2.0))
    else:
        cg = _to_float(intake.get("carbs_goal_g"))
        rec_carbs = int(round(cg)) if (cg is not None and cg > 0) else None

    target_deficit = 350 if (weight_kg is not None and weight_kg > 73.5) else 0
    target_kcal = round(max(1600.0, total_burn - target_deficit)) if total_burn is not None else None
    remaining_kcal = round(target_kcal - logged_calories_kcal) if (target_kcal is not None and logged_calories_kcal is not None) else None

    return {
        "available": True,
        "as_of_date": snap_d.get("as_of_date"),
        "readiness_level": level or "unknown",
        "readiness_label": rd_label,
        "readiness_headline": rd_headline,
        "readiness_reasons": rd_reasons,
        "lag_days": lag_days,
        "latest_health_date": latest_health_date,
        "hrv_ms": round(hrv_val, 1) if hrv_val is not None else None,
        "rhr_bpm": round(rhr_val) if rhr_val is not None else None,
        "sleep_hours": round(sleep_val, 1) if sleep_val is not None else None,
        "acwr": round(acwr_val, 2) if acwr_val is not None else None,
        "cycling_text": cycling_text,
        "cycling_short": cycling_short,
        "cycling_active": cycling_active,
        "strength_text": strength_text,
        "strength_short": strength_short,
        "strength_active": strength_active,
        "tier": tier,
        "tier_label": tier_label,
        "weight_kg": round(weight_kg, 2) if weight_kg is not None else None,
        "protein_range": prot_range,
        "protein_target_g": rec_prot,
        "carb_range": carb_range,
        "carb_target_g": rec_carbs,
        "on_bike_g_per_h": on_bike_g_per_h,
        "total_burn_kcal": total_burn,
        "is_same_day_burn": is_same_day_burn,
        "burn_ref_date": burn_ref_date,
        "target_deficit_kcal": target_deficit,
        "target_kcal": target_kcal,
        "logged_protein_g": round(logged_protein_g, 1) if logged_protein_g is not None else None,
        "logged_carbs_g": round(logged_carbs_g, 1) if logged_carbs_g is not None else None,
        "logged_calories_kcal": round(logged_calories_kcal) if logged_calories_kcal is not None else None,
        "remaining_kcal": remaining_kcal,
    }


def _build_train_short_label(tr: dict[str, Any]) -> str:
    if not tr.get("available"):
        return "训练数据待同步"
    parts: list[str] = []
    if tr.get("cycling_active"):
        parts.append(str(tr.get("cycling_short") or "骑行"))
    if tr.get("strength_active"):
        parts.append(str(tr.get("strength_short") or "力量"))
    if not parts:
        return "休息日"
    return "+".join(parts)


def run(ctx: dict[str, Any]) -> dict[str, Any]:
    personos_root = Path(ctx.get("personos_root") or Path(__file__).resolve().parents[2])
    local_now = scheduler.to_local_dt(ctx.get("now"))
    ref_date: date = ctx.get("ref_date") if isinstance(ctx.get("ref_date"), date) else local_now.date()
    today_iso = ref_date.isoformat()
    md_label = today_iso[5:]
    weekday_cn = bc.WEEKDAY_CN[ref_date.weekday()]
    params = ctx.get("params") or {}
    hub_data_dir = _resolve_hub_data_dir(personos_root, ctx)
    runs_dir = Path(ctx["runs_dir"]) if ctx.get("runs_dir") else None
    now_utc = local_now.astimezone(timezone.utc)

    cal = _load_calendar_for_day(hub_data_dir, local_now, ref_date)
    triage = _load_high_priority_triage(personos_root, hub_data_dir, now_utc, ref_date, runs_dir=runs_dir)
    tr = _analyze_training_and_nutrition(personos_root, ref_date)

    # ---------- Format Section 1: 今日要干什么 ----------
    if not cal["available"]:
        sched_line = "缺日历同步数据（打开 iPhone App 自动同步今日日程）"
        rem_line = "缺提醒事项同步数据"
    else:
        if cal["today_events"]:
            sched_line = "；".join(f"{e['time']} {e['title']}" for e in cal["today_events"][:6])
            if len(cal["today_events"]) > 6:
                sched_line += f" 等共 {len(cal['today_events'])} 项"
        else:
            sched_line = "今日无日程安排"

        if cal["reminders_total"] > 0:
            rem_parts = [f"{r['title']}（{r['tag']}）" if r["tag"] else r["title"] for r in cal["reminders"]]
            head_tag = f"共 {cal['reminders_total']} 条，前 5 条" if cal["reminders_total"] > 5 else f"共 {cal['reminders_total']} 条"
            rem_line = f"{head_tag}：" + "；".join(rem_parts)
        else:
            rem_line = "无未完成提醒事项"

    if triage:
        triage_line = "；".join(
            f"{'[高优] ' if it.get('severity') == 'high' else ''}{it['title']}" for it in triage
        )
    else:
        triage_line = "无高优待处理项"

    # ---------- Format Section 2: 今天怎么练 ----------
    warnings: list[str] = []
    if not tr.get("available"):
        readiness_line = "缺少身体与训练快照数据，暂无法判断今日训练准入"
        cycling_line = "缺少今日骑行课表数据"
        strength_line = "缺少今日力量课表数据"
        signals_inline = ""
        warnings.append("缺少 domains/body-tracing 统一快照，训练准入与饮食目标暂不可用")
    else:
        lag_note = ""
        if tr["lag_days"] >= 1:
            dt_tag = f"，最新为 {tr['latest_health_date'][5:]}" if tr.get("latest_health_date") else ""
            lag_note = f"；健康数据滞后 {tr['lag_days']} 天{dt_tag}"
            warnings.append(f"Apple 健康数据滞后 {tr['lag_days']} 天，训练准入基于历史最新数据")
        if tr["readiness_level"] == "red":
            warnings.append("今日恢复受压，建议休息或仅做极轻有氧")

        sig_bits: list[str] = []
        if tr["hrv_ms"] is not None:
            sig_bits.append(f"HRV {tr['hrv_ms']} ms")
        if tr["rhr_bpm"] is not None:
            sig_bits.append(f"静息心率 {tr['rhr_bpm']} bpm")
        if tr["sleep_hours"] is not None:
            sig_bits.append(f"睡眠 {tr['sleep_hours']} h")
        signals_inline = " · ".join(sig_bits)
        readiness_line = f"{tr['readiness_label']}（{tr['readiness_headline']}{lag_note}）"
        if signals_inline:
            readiness_line += f" · {signals_inline}"
        cycling_line = tr["cycling_text"]
        strength_line = tr["strength_text"]

    # ---------- Format Section 3: 今天吃多少 (ZERO water) ----------
    if not tr.get("available"):
        nutrition_heading = "今天吃多少"
        prot_line = "缺少身体快照与体重数据，暂无法计算蛋白质目标"
        carb_line = "缺少身体快照与体重数据，暂无法计算碳水目标"
        kcal_line = "缺少 Apple 健康消耗数据，暂无法估算参考热量目标"
    else:
        nutrition_heading = f"今天吃多少（{tr['tier_label']}）"
        if tr["protein_target_g"] is not None:
            rng_txt = f"区间 {tr['protein_range'][0]}–{tr['protein_range'][1]} g" if tr["protein_range"] else "按档案目标"
            if tr["logged_protein_g"] is not None:
                rem_p = max(0, round(tr["protein_target_g"] - tr["logged_protein_g"]))
                prog = f" · 今日已摄入 {tr['logged_protein_g']:g} g（还差 {rem_p} g）"
            else:
                prog = ""
            prot_line = f"目标 {tr['protein_target_g']} g（{rng_txt}{prog}）"
        else:
            prot_line = "缺少体重与蛋白目标数据，暂无法计算蛋白质目标"

        if tr["carb_target_g"] is not None:
            rng_txt = f"区间 {tr['carb_range'][0]}–{tr['carb_range'][1]} g" if tr["carb_range"] else ""
            prog = f" · 今日已摄入 {tr['logged_carbs_g']:g} g" if tr["logged_carbs_g"] is not None else ""
            bike_txt = f"；骑中补给 {tr['on_bike_g_per_h'][0]}–{tr['on_bike_g_per_h'][1]} g/h" if tr["on_bike_g_per_h"] else ""
            inner = f"{rng_txt}{prog}{bike_txt}".lstrip(" ·；")
            carb_line = f"目标 {tr['carb_target_g']} g" + (f"（{inner}）" if inner else "")
        else:
            carb_line = "缺少体重数据，暂无法换算碳水目标"

        if tr["target_kcal"] is not None:
            if tr["is_same_day_burn"]:
                burn_src = f"今日已耗约 {tr['total_burn_kcal']} kcal"
            elif tr["burn_ref_date"]:
                burn_src = f"参考 {tr['burn_ref_date'][5:]} 消耗约 {tr['total_burn_kcal']} kcal"
            else:
                burn_src = f"参考 7 日均耗约 {tr['total_burn_kcal']} kcal"
            deficit_txt = f"，含 {tr['target_deficit_kcal']} kcal 减脂缺口" if tr["target_deficit_kcal"] > 0 else ""
            if tr["logged_calories_kcal"] is not None and tr["remaining_kcal"] is not None:
                if tr["remaining_kcal"] >= 0:
                    budget_txt = f" · 今日已摄入 {tr['logged_calories_kcal']} kcal，还可摄入约 {tr['remaining_kcal']} kcal"
                else:
                    budget_txt = f" · 今日已摄入 {tr['logged_calories_kcal']} kcal，已超出目标约 {abs(tr['remaining_kcal'])} kcal"
            else:
                budget_txt = ""
            kcal_line = f"参考目标约 {tr['target_kcal']} kcal（{burn_src}{deficit_txt}{budget_txt}）"
        else:
            kcal_line = "缺少 Apple 健康消耗数据，暂无法估算参考热量目标"

    # ---------- Output 1: 主对话 / 飞书精简完整版 ----------
    chat_lines = [
        f"**每日晨报 · {md_label} {weekday_cn}**",
        "",
        "**今日要干什么**",
        f"- 日程：{sched_line}",
        f"- 提醒：{rem_line}",
        f"- 高优待处理：{triage_line}",
        "",
        "**今天怎么练**",
        f"- 准入：{readiness_line}",
        *(["- 留意：" + "；".join(tr["readiness_reasons"])] if (tr.get("available") and tr["readiness_reasons"]) else []),
        f"- 骑行：{cycling_line}",
        f"- 力量：{strength_line}",
        "",
        f"**{nutrition_heading}**",
        f"- 蛋白质：{prot_line}",
        f"- 碳水：{carb_line}",
        f"- 热量：{kcal_line}",
    ]
    chat_markdown = "\n".join(chat_lines)

    # ---------- Output 2: Mac 原生通知超精简一行摘要 ----------
    train_short = _build_train_short_label(tr)
    if tr.get("available"):
        rd_short = f"（{tr['readiness_label']}）"
        if tr["protein_target_g"] is not None and tr["carb_target_g"] is not None:
            nutri_short = f"蛋白 {tr['protein_target_g']} g / 碳水 {tr['carb_target_g']} g"
        elif tr["protein_target_g"] is not None:
            nutri_short = f"蛋白 {tr['protein_target_g']} g / 碳水缺体重"
        else:
            nutri_short = "蛋白/碳水目标待补体重"
    else:
        rd_short = ""
        nutri_short = "饮食目标待同步"

    todo_total = (cal["reminders_total"] if cal["available"] else 0) + len(triage)
    if cal["available"]:
        todo_short = f"待办 {todo_total} 项" + (f"（日程 {len(cal['today_events'])}）" if cal["today_events"] else "")
    elif triage:
        todo_short = f"高优待处理 {len(triage)} 项（日程待同步）"
    else:
        todo_short = "日程待同步"

    macos_one_line = f"练：{train_short}{rd_short} · {nutri_short} · {todo_short}"

    # ---------- Output 3: 历史可读 Markdown 报告 ----------
    freshness_bits = [f"生成日期 `{today_iso}`（{weekday_cn}）"]
    if tr.get("available"):
        freshness_bits.append(f"身体快照 `{tr.get('as_of_date') or '未知'}`" + (f"（滞后 {tr['lag_days']} 天）" if tr["lag_days"] >= 1 else ""))
    else:
        freshness_bits.append("身体快照缺失")
    freshness_bits.append(f"日程 {len(cal['today_events'])} 项 / 未完成提醒 {cal['reminders_total']} 项" if cal["available"] else "日历与提醒未同步")

    todo_md: list[str] = [
        bc.md_kv("今日日程", sched_line),
        bc.md_kv("未完成提醒事项", rem_line),
    ]
    if cal["available"] and cal["reminders"]:
        for r in cal["reminders"]:
            tag = f"（{r['tag']}）" if r["tag"] else ""
            todo_md.append(f"  - {r['title']}{tag}")
    todo_md.append(bc.md_kv("高优待处理项（已去重训练准入）", "无" if not triage else f"共 {len(triage)} 项"))
    for it in triage:
        sev_tag = "高优" if it.get("severity") == "high" else "关注"
        todo_md.append(f"  - [{sev_tag} · {it['domain_label']}] {it['title']}")

    train_md: list[str] = [
        bc.md_kv("训练准入", readiness_line),
        *([] if not (tr.get("available") and tr["readiness_reasons"]) else [bc.md_kv("注意事项", "；".join(tr["readiness_reasons"]))]),
        bc.md_kv("今日骑行", cycling_line),
        bc.md_kv("今日力量", strength_line),
    ]
    if tr.get("available"):
        sig_rows = [
            ["夜间 HRV", f"{tr['hrv_ms']} ms" if tr["hrv_ms"] is not None else "缺数据"],
            ["静息心率", f"{tr['rhr_bpm']} bpm" if tr["rhr_bpm"] is not None else "缺数据"],
            ["睡眠时长", f"{tr['sleep_hours']} h" if tr["sleep_hours"] is not None else "缺数据"],
            ["骑行负荷比 ACWR", f"{tr['acwr']}" if tr["acwr"] is not None else "缺数据"],
        ]
        train_md.extend(["", *bc.md_table(["恢复指标", "当前值"], sig_rows)])

    nutri_md: list[str] = [
        bc.md_kv("蛋白质", prot_line),
        bc.md_kv("碳水", carb_line),
        bc.md_kv("参考热量", kcal_line),
    ]
    if tr.get("available"):
        nutri_rows = [
            ["蛋白质", f"{tr['protein_target_g']} g" if tr["protein_target_g"] is not None else "缺体重数据", f"{tr['logged_protein_g']:g} g" if tr["logged_protein_g"] is not None else "未记录"],
            ["碳水", f"{tr['carb_target_g']} g" if tr["carb_target_g"] is not None else "缺体重数据", f"{tr['logged_carbs_g']:g} g" if tr["logged_carbs_g"] is not None else "未记录"],
            ["参考热量", f"约 {tr['target_kcal']} kcal" if tr["target_kcal"] is not None else "缺消耗数据", f"{tr['logged_calories_kcal']} kcal" if tr["logged_calories_kcal"] is not None else "未记录"],
        ]
        nutri_md.extend(["", *bc.md_table(["营养项", "今日目标", "今日已摄入"], nutri_rows)])

    report_lines = [
        f"# 每日晨报与饮食目标（{today_iso} {weekday_cn}）",
        "",
        "> " + " · ".join(freshness_bits),
        *bc.md_section("一、今日要干什么", todo_md),
        *bc.md_section("二、今天怎么练", train_md),
        *bc.md_section(f"三、{nutrition_heading}", nutri_md),
    ]
    report_markdown = "\n".join(report_lines).rstrip() + "\n"

    grade_map = {"green": "good", "amber": "caution", "red": "alert"}
    grade = grade_map.get(str(tr.get("readiness_level") or ""), "info") if tr.get("available") else "info"
    grade_label = tr["readiness_label"] if tr.get("available") else "待同步"
    channels = ["macos", "feishu"] if bool(params.get("feishu", True)) else ["macos"]
    dedup_key = f"daily_morning_brief:{today_iso}"
    push_title = f"每日晨报 · {md_label} {weekday_cn}"

    return {
        "title": f"每日晨报与饮食目标（{md_label} {weekday_cn}）",
        "grade": grade,
        "grade_label": grade_label,
        "summary": macos_one_line,
        "awaiting_confirmation": False,
        "period": {"start": today_iso, "end": today_iso},
        "kpis": [
            {"label": "训练准入", "value": grade_label, "sub": f"滞后 {tr['lag_days']} 天" if (tr.get("available") and tr["lag_days"] >= 1) else "已更新"},
            {"label": "今日训练", "value": train_short, "sub": tr.get("tier_label") or "待同步"},
            {"label": "蛋白 / 碳水", "value": f"{tr['protein_target_g'] or '—'} / {tr['carb_target_g'] or '—'} g" if tr.get("available") else "—", "sub": f"参考约 {tr['target_kcal']} kcal" if tr.get("target_kcal") else "缺消耗数据"},
            {"label": "日程与待办", "value": f"{todo_total} 项" if cal["available"] else f"{len(triage)} 项", "sub": f"今日日程 {len(cal['today_events'])} 项" if cal["available"] else "日历待同步"},
        ],
        "highlights": [
            f"今日训练：{train_short}（{grade_label}）",
            f"饮食目标：{nutri_short}" + (f"，参考热量约 {tr['target_kcal']} kcal" if tr.get("target_kcal") else ""),
            f"待办概览：{todo_short}",
        ],
        "warnings": warnings,
        "actions": [
            "拍照或在主对话直接报饮食，自动累计今日蛋白、碳水与热量进度",
            "需要调整今日骑行/力量安排时，直接在主对话引用晨报回复即可",
        ],
        "coach_prompt": f"请结合 {today_iso} 的每日晨报，帮我细化今日训练节奏、三餐蛋白碳水分配以及待办优先级。",
        "markdown": report_markdown,
        "chat_markdown": chat_markdown,
        "notify_title": push_title,
        "notify_body": macos_one_line,
        "delivery": {
            "on_manual": True,
            "channels": channels,
            "deeplink": "personos://chat",
            "category": "chat",
            "thread_id": "chat_main",
            "dedup_key": dedup_key,
            "main_thread_markdown": chat_markdown,
            "proactive_meta": {
                "kind": "routine",
                "routine_id": "daily_morning_brief",
                "label": push_title,
            },
            "macos_title": push_title,
            "macos_body": macos_one_line,
            "feishu_title": push_title,
            "feishu_body": chat_markdown,
        },
    }
