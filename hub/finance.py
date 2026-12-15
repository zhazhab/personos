#!/usr/bin/env python3
"""Read-only unified personal finance ledger aggregator for PersonOS.

Unidirectional read-only layer combining:
- `domains/portfolio` (securities market value, holding PnL, TWR, history, ledger conflict checks)
- `domains/cashflow`  (liquid cash/MMF/brokerage cash, housing fund, liabilities, monthly spend & subscriptions)

Never mutates domain data, never writes exact amounts into `brief--<hostname>.json`,
and never touches `domains/llm-wiki` (preserving strict price-blindness for company research).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
import re
from typing import Any

import aggregate
import common
import portfolio_bridge

STALE_CASH_DAYS = 45
DUE_OR_RENEWAL_WARN_DAYS = 5
STALE_BILLING_ALERT_DAYS = 21


def _alerts_state_path(data_dir: Path | None = None) -> Path:
    return (data_dir or aggregate.DATA_DIR) / "finance_alerts_state.json"


def load_dismissed_alert_ids(data_dir: Path | None = None) -> set[str]:
    path = _alerts_state_path(data_dir)
    if not path.exists():
        return set()
    raw, err = common.read_json_stat_cached(path)
    if err or not isinstance(raw, dict):
        return set()
    return {str(x).strip() for x in (raw.get("dismissed_ids") or []) if str(x).strip()}


def update_dismissed_alert_ids(
    alert_id: str,
    action: str = "dismiss",
    *,
    extra_ids: list[str] | None = None,
    data_dir: Path | None = None,
) -> tuple[bool, dict[str, Any]]:
    act = str(action or "dismiss").strip().lower()
    if act not in ("dismiss", "restore", "restore_all"):
        return False, {"error": f"不支持的提醒操作：{act}"}
    path = _alerts_state_path(data_dir)
    current = load_dismissed_alert_ids(data_dir)
    if act == "restore_all":
        current.clear()
    else:
        aid = str(alert_id or "").strip()
        if not aid:
            return False, {"error": "缺少提醒 id"}
        targets = {aid} | {str(x).strip() for x in (extra_ids or []) if str(x).strip()}
        if act == "dismiss":
            current.update(targets)
        else:
            current.difference_update(targets)
    aggregate.write_atomic(
        path,
        {
            "schema_version": 1,
            "updated_at": common.now_iso(),
            "dismissed_ids": sorted(current),
        },
    )
    return True, {
        "ok": True,
        "action": act,
        "dismissed_count": len(current),
        "message": "已恢复全部提醒" if act == "restore_all" else ("已标记处理" if act == "dismiss" else "已恢复提醒"),
    }


def _service_match_tokens(text: str) -> set[str]:
    lower = str(text or "").lower()
    latin = {t for t in re.findall(r"[a-z0-9]{3,}", lower) if t not in ("the", "for", "and", "com", "billing", "problem", "2025", "2026", "2027")}
    return latin


def _is_stale_dated_alert(text: str, today: date, max_age_days: int = STALE_BILLING_ALERT_DAYS) -> bool:
    dates_found = re.findall(r"20\d{2}-\d{2}-\d{2}", str(text or ""))
    parsed: list[date] = []
    for ds in dates_found:
        try:
            parsed.append(date.fromisoformat(ds))
        except ValueError:
            pass
    if not parsed:
        for mm_s, dd_s in re.findall(r"(?<!\d)(\d{1,2})-(\d{1,2})(?!\d)", str(text or "")):
            try:
                cand = date(today.year, int(mm_s), int(dd_s))
                if cand > today + timedelta(days=30):
                    cand = date(today.year - 1, int(mm_s), int(dd_s))
                parsed.append(cand)
            except ValueError:
                pass
    return bool(parsed) and (today - max(parsed)).days > max_age_days


def _safe_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        n = float(val)
        return n if (n == n and abs(n) != float("inf")) else None
    except (TypeError, ValueError):
        return None


def _compute_avg_monthly_spend_6m(cf_snap: dict[str, Any]) -> tuple[float | None, int]:
    """Compute average monthly net spend over up to the last 6 active months."""
    months = [m for m in (cf_snap.get("months_series") or []) if isinstance(m, dict)]
    months.sort(key=lambda m: str(m.get("month") or ""))
    nonzero = [m for m in months if (_safe_float(m.get("total_cny")) or 0.0) > 0.0]
    window = nonzero[-6:]
    if window:
        avg = sum(float(m["total_cny"]) for m in window) / len(window)
        return round(avg, 2), len(window)
    analytics = cf_snap.get("analytics") or {}
    summary = cf_snap.get("summary") or {}
    fallback = _safe_float(analytics.get("monthly_avg_cny")) or _safe_float(summary.get("monthly_avg_cny"))
    if fallback is not None and fallback > 0.0:
        covered = int(analytics.get("months_covered") or summary.get("months_covered") or 1)
        return round(fallback, 2), max(1, min(covered, 6))
    return None, 0


def _load_portfolio_inputs(
    *,
    portfolio_dashboard: dict[str, Any] | None = None,
    portfolio_export: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read portfolio summary & history read-only from live dashboard or device export."""
    if portfolio_dashboard is not None:
        dash = portfolio_dashboard
    elif portfolio_export is not None:
        pobj = dict(portfolio_export.get("portfolio") or {})
        dash = {
            "generatedAt": portfolio_export.get("generatedAt"),
            "portfolio": pobj,
            "performance": portfolio_export.get("performance") or {},
            "history": [],
            "sync": {
                "ledger": portfolio_export.get("ledger") or {},
                "market": portfolio_export.get("market") or {},
                "stale": bool(portfolio_export.get("stale", False)),
                "staleReasons": portfolio_export.get("staleReasons") or [],
            },
            "valuation": portfolio_export.get("valuation") or {},
        }
    else:
        status, body = portfolio_bridge.get_dashboard()
        if status == 200 and isinstance(body, dict) and body.get("portfolio"):
            dash = body
        else:
            _, exp, err, _ = aggregate.select_latest_portfolio_export(aggregate.ROOT / "domains" / "portfolio")
            if err or not isinstance(exp, dict):
                return {"available": False}
            dash = {
                "generatedAt": exp.get("generatedAt"),
                "portfolio": exp.get("portfolio") or {},
                "performance": exp.get("performance") or {},
                "history": [],
                "sync": {
                    "ledger": exp.get("ledger") or {},
                    "market": exp.get("market") or {},
                    "stale": bool(exp.get("stale", False)),
                    "staleReasons": exp.get("staleReasons") or [],
                },
                "valuation": exp.get("valuation") or {},
            }

    pobj = dash.get("portfolio") if isinstance(dash.get("portfolio"), dict) else {}
    holdings = [h for h in (pobj.get("holdings") or []) if isinstance(h, dict)]
    total_mv = _safe_float(pobj.get("totalValueCny"))
    if total_mv is None and holdings:
        mv_sum = sum(max(0.0, _safe_float(h.get("marketValueCny")) or 0.0) for h in holdings)
        if mv_sum > 0:
            total_mv = round(mv_sum, 2)

    pnl = pobj.get("holdingPnl") if isinstance(pobj.get("holdingPnl"), dict) else {}
    sync = dash.get("sync") if isinstance(dash.get("sync"), dict) else {}
    led = sync.get("ledger") if isinstance(sync.get("ledger"), dict) else {}
    mkt = sync.get("market") if isinstance(sync.get("market"), dict) else {}
    val = dash.get("valuation") if isinstance(dash.get("valuation"), dict) else {}
    perf = dash.get("performance") if isinstance(dash.get("performance"), dict) else {}

    def _count_list_or_int(obj: dict[str, Any], list_key: str, count_key: str) -> int:
        if isinstance(obj.get(list_key), list):
            return len(obj[list_key])
        return int(obj.get(count_key) or 0)

    history_pts: list[dict[str, Any]] = []
    for pt in (dash.get("history") or [])[-120:]:
        if not isinstance(pt, dict):
            continue
        dt_s = str(pt.get("valuationDate") or "").strip()
        v_cny = _safe_float(pt.get("totalValueCny"))
        if dt_s and v_cny is not None:
            history_pts.append({"date": dt_s, "value_cny": round(v_cny, 2)})

    return {
        "available": total_mv is not None or bool(holdings) or bool(perf),
        "generated_at": dash.get("generatedAt"),
        "valuation_date": val.get("valuationDate") or pobj.get("holdingsAsOf") or pobj.get("asOf"),
        "securities_cny": round(total_mv, 2) if total_mv is not None else None,
        "holding_pnl_cny": round(p, 2) if (p := _safe_float(pnl.get("amountCny"))) is not None else None,
        "holding_pnl_covered": pnl.get("coveredHoldings"),
        "holding_pnl_total": pnl.get("totalHoldings"),
        "performance": {
            k: perf.get(k)
            for k in ("sinceInception", "year", "month", "annualized", "annualizedStatus", "calendarDays")
        },
        "ledger_conflicts_count": _count_list_or_int(led, "conflicts", "conflictsCount"),
        "possible_duplicates_count": _count_list_or_int(led, "possibleDuplicates", "possibleDuplicatesCount"),
        "market_conflicts_count": _count_list_or_int(mkt, "conflicts", "marketConflictsCount"),
        "stale": bool(sync.get("stale", False)),
        "stale_reasons": list(sync.get("staleReasons") or []),
        "history": history_pts,
    }


def _collect_attention_items(
    *,
    port: dict[str, Any],
    cf_snap: dict[str, Any] | None,
    accounts_overview: dict[str, Any],
    today: date,
    dismissed_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Build strictly scoped, actionable financial attention items (zero un-actionable noise)."""
    del accounts_overview
    dismissed = dismissed_ids or set()
    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def _add(item: dict[str, Any]) -> None:
        iid = str(item["id"])
        raw_id = str(item.get("raw_alert_id") or "")
        if iid in seen_ids or iid in dismissed or (raw_id and raw_id in dismissed):
            return
        seen_ids.add(iid)
        items.append(item)

    if isinstance(cf_snap, dict):
        # 1. Billing problem / failed charges (deduplicated across subscriptions & alerts; skip stale >21d seed alerts)
        billing_services: list[tuple[str, set[str]]] = []
        for sub in cf_snap.get("subscriptions") or []:
            if not isinstance(sub, dict):
                continue
            if str(sub.get("status") or "") == "billing_problem":
                svc = str(sub.get("service") or "订阅服务").strip()
                note = str(sub.get("note") or "")
                if _is_stale_dated_alert(f"{sub.get('id', '')} {note}", today):
                    continue
                billing_services.append((svc.lower(), _service_match_tokens(svc)))
                _add(
                    {
                        "id": f"fin-billing-{svc.lower()}",
                        "raw_alert_id": str(sub.get("id") or ""),
                        "kind": "billing_problem",
                        "severity": "high",
                        "title": f"{svc} 扣款失败",
                        "detail": note or "请尽快核对扣款方式，避免服务中断。",
                        "target_segment": "cashflow",
                        "action_label": "查看订阅",
                    }
                )
        for alert in cf_snap.get("alerts") or []:
            if not isinstance(alert, dict):
                continue
            kind = str(alert.get("kind") or "")
            if kind == "billing_problem":
                title = str(alert.get("title") or "订阅扣款失败").strip()
                detail = str(alert.get("detail") or "")
                raw_aid = str(alert.get("id") or "")
                if _is_stale_dated_alert(f"{raw_aid} {alert.get('date', '')} {detail}", today):
                    continue
                title_lower = title.lower()
                title_tokens = _service_match_tokens(title)
                is_dup = any(
                    (svc in title_lower) or (len(toks & title_tokens) >= 2)
                    for svc, toks in billing_services
                )
                if not is_dup:
                    _add(
                        {
                            "id": f"fin-alert-{raw_aid or title}",
                            "raw_alert_id": raw_aid,
                            "kind": "billing_problem",
                            "severity": "high",
                            "title": title,
                            "detail": detail or "请及时检查支付方式。",
                            "target_segment": "cashflow",
                            "action_label": "查看订阅",
                        }
                    )

        # 2a. Credit card due date within 0..5 days
        latest_due = (cf_snap.get("sources") or {}).get("latest_cmb_due_date")
        if latest_due:
            try:
                due_days = (date.fromisoformat(str(latest_due)[:10]) - today).days
                if 0 <= due_days <= DUE_OR_RENEWAL_WARN_DAYS:
                    _add(
                        {
                            "id": f"fin-cmb-due-{str(latest_due)[:10]}",
                            "kind": "cmb_due_date",
                            "severity": "medium",
                            "title": f"招行信用卡最后还款日临近（还有 {due_days} 天）",
                            "detail": f"最后还款日 {str(latest_due)[:10]}，请确认还款储蓄卡余额充足。",
                            "target_segment": "cashflow",
                            "action_label": "查看收支",
                        }
                    )
            except ValueError:
                pass

        # 2b. Upcoming auto-renewal within 0..5 days
        for sub in cf_snap.get("subscriptions") or []:
            if not isinstance(sub, dict) or str(sub.get("status") or "") != "active":
                continue
            days_until = sub.get("days_until")
            next_date = sub.get("next_date")
            if days_until is None and next_date:
                try:
                    days_until = (date.fromisoformat(str(next_date)[:10]) - today).days
                except ValueError:
                    days_until = None
            if isinstance(days_until, int) and 0 <= days_until <= DUE_OR_RENEWAL_WARN_DAYS:
                svc = str(sub.get("service") or "订阅").strip()
                _add(
                    {
                        "id": f"fin-renewal-{svc.lower()}-{next_date or days_until}",
                        "kind": "upcoming_renewal",
                        "severity": "medium",
                        "title": f"{svc} 将在 {days_until} 天后自动续费",
                        "detail": f"预计 {next_date or '近期'} 扣费，如不再需要请提前取消。",
                        "target_segment": "cashflow",
                        "action_label": "查看订阅",
                    }
                )

    # 3. Portfolio actionable trade ledger / duplicate conflicts ONLY (auto-resolved market quote disagreements are excluded)
    lc = int(port.get("ledger_conflicts_count") or 0)
    dc = int(port.get("possible_duplicates_count") or 0)
    if lc > 0 or dc > 0:
        parts: list[str] = []
        if lc > 0:
            parts.append(f"{lc} 条账本冲突")
        if dc > 0:
            parts.append(f"{dc} 条疑似重复成交")
        _add(
            {
                "id": "fin-portfolio-conflicts",
                "kind": "portfolio_conflict",
                "severity": "high" if lc > 0 else "medium",
                "title": "Portfolio 账本存在待裁决冲突",
                "detail": "；".join(parts) + "，请前往投资分段处理。",
                "target_segment": "investing",
                "action_label": "去投资处理",
            }
        )

    sev_rank = {"high": 0, "medium": 1, "info": 2}
    items.sort(key=lambda x: (sev_rank.get(str(x.get("severity")), 9), str(x.get("title") or "")))
    return items


def build_finance_overview(
    *,
    now: datetime | None = None,
    cashflow_data_dir: Path | None = None,
    portfolio_dashboard: dict[str, Any] | None = None,
    portfolio_export: dict[str, Any] | None = None,
    cashflow_snap: dict[str, Any] | None = None,
    include_exact: bool = True,
) -> dict[str, Any]:
    """Build unified read-only Finance overview combining portfolio and cashflow domains."""
    now = now or common.now_utc()
    today = now.astimezone().date()

    port = _load_portfolio_inputs(
        portfolio_dashboard=portfolio_dashboard,
        portfolio_export=portfolio_export,
    )

    cf = cashflow_snap
    if cf is None:
        _, cf_loaded, _, _ = aggregate.select_latest_cashflow_snapshot(
            aggregate.ROOT / "domains" / "cashflow",
            data_dir=cashflow_data_dir,
        )
        cf = cf_loaded

    cf_available = isinstance(cf, dict)
    cf_summary = (cf.get("summary") or {}) if cf_available else {}
    cf_analytics = (cf.get("analytics") or {}) if cf_available else {}
    accounts_ov = dict(cf.get("accounts_overview") or {}) if cf_available else {}

    has_cash_anchor = bool(accounts_ov.get("has_cash_anchor", False))
    has_liabilities_anchor = bool(accounts_ov.get("has_liabilities_anchor", False))
    has_illiquid_anchor = bool(accounts_ov.get("has_illiquid_anchor", False))
    accounts_count = int(accounts_ov.get("accounts_count") or 0)
    has_any_account = bool(accounts_ov.get("has_any_account", accounts_count > 0))
    stale_accounts = list(accounts_ov.get("stale_accounts") or [])

    securities_cny = port.get("securities_cny") if port.get("available") else None
    liquid_cash_cny = round(float(accounts_ov.get("liquid_cash_cny") or 0.0), 2) if has_cash_anchor else None
    illiquid_assets_cny = round(float(accounts_ov.get("illiquid_assets_cny") or 0.0), 2) if has_illiquid_anchor else 0.0
    credit_due_cny = round(float(accounts_ov.get("credit_due_cny") or 0.0), 2) if has_liabilities_anchor else 0.0
    loans_cny = round(float(accounts_ov.get("loans_cny") or 0.0), 2) if has_liabilities_anchor else 0.0
    total_liabilities_cny = round(float(accounts_ov.get("total_liabilities_cny") or (credit_due_cny + loans_cny)), 2)

    has_any_balance = (securities_cny is not None) or has_cash_anchor or has_illiquid_anchor or has_liabilities_anchor
    sec_num = float(securities_cny or 0.0)
    cash_num = float(liquid_cash_cny or 0.0)
    illiquid_num = float(illiquid_assets_cny or 0.0)

    total_assets_cny = round(sec_num + cash_num + illiquid_num, 2) if has_any_balance else None
    net_worth_cny = round(total_assets_cny - total_liabilities_cny, 2) if total_assets_cny is not None else None
    net_worth_complete = bool((securities_cny is not None) and has_cash_anchor)

    if total_assets_cny and total_assets_cny > 0:
        sec_pct = round((sec_num / total_assets_cny) * 100.0, 1)
        cash_pct = round((cash_num / total_assets_cny) * 100.0, 1)
        illiquid_pct = round(max(0.0, 100.0 - sec_pct - cash_pct) if illiquid_num > 0 else 0.0, 1)
    else:
        sec_pct = cash_pct = illiquid_pct = 0.0

    allocation_items = [
        {
            "key": "securities",
            "label": "金融投资",
            "tone": "indigo",
            "pct": sec_pct,
            "calibrated": securities_cny is not None,
            **({"amount_cny": round(sec_num, 2)} if include_exact else {}),
        },
        {
            "key": "liquid_cash",
            "label": "流动现金",
            "tone": "green",
            "pct": cash_pct,
            "calibrated": has_cash_anchor,
            **({"amount_cny": liquid_cash_cny} if include_exact else {}),
        },
        {
            "key": "illiquid_assets",
            "label": "非流动资产",
            "tone": "blue",
            "pct": illiquid_pct,
            "calibrated": has_illiquid_anchor,
            **({"amount_cny": round(illiquid_num, 2)} if include_exact else {}),
        },
    ]

    avg_spend_6m, avg_months_used = _compute_avg_monthly_spend_6m(cf) if cf_available else (None, 0)
    runway_months: float | None = None
    runway_missing_reason: str | None = None
    if has_cash_anchor and liquid_cash_cny is not None:
        if avg_spend_6m is None or avg_spend_6m <= 0:
            runway_missing_reason = "近 6 个月暂无有效消费账单，暂无法估算月均支出"
        else:
            runway_months = round(liquid_cash_cny / avg_spend_6m, 1)

    missing_hints: list[str] = []
    if securities_cny is None and not has_any_account:
        missing_hints.append("暂未读取到自动同步的资产快照")

    net_worth_note: str | None = None
    if net_worth_cny is not None and not has_cash_anchor:
        net_worth_note = "已自动汇总金融投资；银行与公积金短信到达后自动并入"
    elif net_worth_cny is None:
        net_worth_note = "暂未同步到资产数据"

    dismissed_ids = load_dismissed_alert_ids()
    attention_items = _collect_attention_items(
        port=port,
        cf_snap=cf,
        accounts_overview=accounts_ov,
        today=today,
        dismissed_ids=dismissed_ids,
    )

    focus_month = cf_analytics.get("focus_month") or cf_summary.get("focus_month") or cf_summary.get("current_month")
    focus_spend = _safe_float(cf_analytics.get("focus_month_total_cny"))
    if focus_spend is None:
        focus_spend = _safe_float(cf_summary.get("focus_month_spend_cny"))
    if focus_spend is None:
        focus_spend = _safe_float(cf_summary.get("current_month_spend_cny"))

    monthly_spend_payload: dict[str, Any] = {
        "focus_month": focus_month,
        "focus_month_mom_pct": _safe_float(cf_analytics.get("focus_month_mom_pct")),
        "current_month": cf_summary.get("current_month"),
        "avg_months_used": avg_months_used,
        "active_subscriptions_count": int(cf_summary.get("active_subscriptions_count") or 0),
        "at_risk_subscriptions_count": int(cf_summary.get("at_risk_subscriptions_count") or 0),
    }
    if include_exact:
        monthly_spend_payload.update(
            {
                "focus_month_spend_cny": focus_spend,
                "current_month_spend_cny": _safe_float(cf_summary.get("current_month_spend_cny")),
                "avg_monthly_spend_6m_cny": avg_spend_6m,
                "estimated_monthly_subs_cny": _safe_float(cf_summary.get("estimated_monthly_subs_cny")),
                "estimated_annual_subs_cny": _safe_float(cf_summary.get("estimated_annual_subs_cny")),
            }
        )

    history_pts = port.get("history") or []
    trend_payload: dict[str, Any] = {
        "label": "金融投资市值趋势",
        "available": bool(history_pts),
        "start_date": history_pts[0]["date"] if history_pts else None,
        "end_date": history_pts[-1]["date"] if history_pts else None,
        "points": history_pts if include_exact else [],
    }

    overview: dict[str, Any] = {
        "available": bool(port.get("available") or cf_available or has_any_account),
        "privacy_mode": "full" if include_exact else "ratios_only",
        "generated_at": now.isoformat(),
        "as_of_date": today.isoformat(),
        "portfolio_available": bool(port.get("available")),
        "cashflow_available": cf_available,
        "portfolio_generated_at": port.get("generated_at"),
        "portfolio_valuation_date": port.get("valuation_date"),
        "cashflow_generated_at": cf.get("generated_at") if cf_available else None,
        "net_worth_complete": net_worth_complete,
        "net_worth_note": net_worth_note,
        "has_cash_anchor": has_cash_anchor,
        "has_liabilities_anchor": has_liabilities_anchor,
        "has_illiquid_anchor": has_illiquid_anchor,
        "has_any_account": has_any_account,
        "accounts_count": accounts_count,
        "stale_accounts_count": len(stale_accounts),
        "portfolio_performance": port.get("performance") or {},
        "allocation": {
            "securities_pct": sec_pct,
            "liquid_cash_pct": cash_pct,
            "illiquid_assets_pct": illiquid_pct,
            "items": allocation_items,
        },
        "monthly_spend": monthly_spend_payload,
        "runway_months": runway_months,
        "runway_missing_reason": runway_missing_reason,
        "attention_items": attention_items,
        "dismissed_attention_count": len(dismissed_ids),
        "missing_hints": missing_hints,
        "trend": trend_payload,
    }

    if include_exact:
        overview.update(
            {
                "net_worth_cny": net_worth_cny,
                "total_assets_cny": total_assets_cny,
                "total_liabilities_cny": total_liabilities_cny,
                "securities_cny": securities_cny,
                "holding_pnl_cny": port.get("holding_pnl_cny"),
                "holding_pnl_covered": port.get("holding_pnl_covered"),
                "holding_pnl_total": port.get("holding_pnl_total"),
                "liquid_cash_cny": liquid_cash_cny,
                "illiquid_assets_cny": illiquid_assets_cny,
                "credit_due_cny": credit_due_cny,
                "loans_cny": loans_cny,
                "accounts_overview": accounts_ov,
            }
        )
    else:
        overview["accounts_overview"] = {
            "accounts_count": accounts_count,
            "stale_accounts_count": len(stale_accounts),
            "has_cash_anchor": has_cash_anchor,
            "has_liabilities_anchor": has_liabilities_anchor,
            "has_any_account": has_any_account,
        }

    return overview
