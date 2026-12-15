#!/usr/bin/env python3
"""Cross-domain read-only aggregator for personos (stat-cached, single-pass)."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HUB_DIR = Path(__file__).resolve().parent
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

import common  # noqa: E402
import goals as goals_mod  # noqa: E402

ROOT = HUB_DIR.parent
REGISTRY_PATH = ROOT / "registry.json"
_env_data_dir = os.environ.get("PERSONOS_DATA_DIR", "").strip()
DATA_DIR = Path(_env_data_dir).expanduser() if _env_data_dir else (ROOT / "hub" / "data")

safe_hostname = common.safe_hostname
is_icloud_dataless = common.is_icloud_dataless
parse_iso_dt = common.parse_iso_dt
hours_since = common.hours_since
write_atomic = common.write_atomic_json

_ICLOUD_REQUESTS: dict[str, float] = {}
_ICLOUD_RETRY_SEC = 300.0
_UPDATED_RE = re.compile(r"^updated:\s*(\S+)\s*$", re.MULTILINE)
_AMOUNT_REDACT_RE = re.compile(r"(?:US\$|HK\$|RMB|CNY|USD|HKD|EUR|GBP|¥|￥|\$|€|£)\s*\d+(?:,\d{3})*(?:\.\d+)?|\d+(?:,\d{3})*(?:\.\d+)?\s*(?:元|人民币|美元|港币|USD|CNY|HKD|RMB)", re.IGNORECASE)


def _redact_brief_text(text: Any) -> str:
    return _AMOUNT_REDACT_RE.sub("[已脱敏]", str(text or "")).strip()


def resolve_domain_path(rel_path: str) -> Path:
    rel = Path(rel_path)
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"Domain path escapes personos root: {rel_path}")
    root_res = ROOT.resolve()
    cand = (root_res / rel).resolve()
    try:
        cand.relative_to(root_res)
        return cand
    except ValueError as exc:
        domains_dir = root_res / "domains"
        if rel.parts and rel.parts[0] == "domains":
            if domains_dir.is_symlink():
                try:
                    cand.relative_to(domains_dir.resolve())
                    return cand
                except ValueError:
                    pass
            elif len(rel.parts) >= 2:
                dom_link = domains_dir / rel.parts[1]
                if dom_link.is_symlink():
                    try:
                        cand.relative_to(dom_link.resolve())
                        return cand
                    except ValueError:
                        pass
        raise ValueError(f"Domain path escapes personos root: {rel_path}") from exc


def rel_to_root(path: Path) -> str:
    root_res, res = ROOT.resolve(), path.resolve()
    try:
        return str(res.relative_to(root_res))
    except ValueError:
        domains_dir = root_res / "domains"
        if domains_dir.is_symlink():
            try:
                return str(Path("domains") / res.relative_to(domains_dir.resolve()))
            except ValueError:
                pass
        elif domains_dir.is_dir():
            for child in domains_dir.iterdir():
                if child.is_symlink():
                    try:
                        return str(Path("domains") / child.name / res.relative_to(child.resolve()))
                    except ValueError:
                        continue
        raise


def _safe_rel(path: Path) -> str:
    try:
        return rel_to_root(path)
    except ValueError:
        return path.name


def request_icloud_download(path: Path) -> bool:
    key, now = str(path), time.monotonic()
    if (last := _ICLOUD_REQUESTS.get(key)) is not None and now - last < _ICLOUD_RETRY_SEC:
        return False
    _ICLOUD_REQUESTS[key] = now
    try:
        subprocess.Popen(["brctl", "download", key], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


def read_json_safe(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    if not path.exists():
        return None, "missing"
    if is_icloud_dataless(path):
        request_icloud_download(path)
        return None, "icloud_dataless"
    data, err = common.read_json_stat_cached(path)
    if err is not None:
        return None, err
    return (data, None) if isinstance(data, dict) else (None, "invalid_json_root")


def select_latest_portfolio_export(domain_dir: Path, pattern: str = "devices/*/today.json") -> tuple[Path | None, dict[str, Any] | None, str | None, list[str]]:
    """Select the freshest non-stale portfolio device export (shared by aggregate, server, portfolio_bridge)."""
    candidates = sorted(domain_dir.glob(pattern))
    if not candidates:
        return None, None, "no_device_exports", []
    loaded: list[tuple[Path, dict[str, Any], datetime | None]] = []
    skipped: list[str] = []
    for path in candidates:
        data, err = read_json_safe(path)
        if err == "icloud_dataless":
            skipped.append(rel_to_root(path))
        elif not err and data is not None:
            loaded.append((path, data, parse_iso_dt(data.get("generatedAt"))))
    if not loaded:
        return None, None, ("icloud_dataless" if skipped else "unreadable_exports"), skipped
    pool = [x for x in loaded if not x[1].get("stale", False)] or loaded
    pool.sort(key=lambda x: x[2] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return pool[0][0], pool[0][1], None, skipped


def select_latest_cashflow_snapshot(
    domain_dir: Path,
    *,
    data_dir: Path | None = None,
) -> tuple[Path | None, dict[str, Any] | None, str | None, list[str]]:
    """Prefer freshest valid `data/devices/*/snapshot.json`, falling back to legacy `data/snapshot.json`."""
    base = Path(data_dir) if data_dir is not None else (domain_dir / "data")
    candidates = sorted(base.glob("devices/*/snapshot.json"))
    loaded: list[tuple[datetime, float, Path, dict[str, Any]]] = []
    skipped: list[str] = []
    for path in candidates:
        data, err = read_json_safe(path)
        if err == "icloud_dataless":
            skipped.append(_safe_rel(path))
        elif not err and data is not None:
            try:
                mtime = path.stat().st_mtime
            except OSError:
                mtime = 0.0
            dt = parse_iso_dt(data.get("generated_at")) or datetime.fromtimestamp(mtime, tz=timezone.utc)
            loaded.append((dt, mtime, path, data))
    if loaded:
        loaded.sort(key=lambda x: (x[0], x[1], str(x[2])), reverse=True)
        return loaded[0][2], loaded[0][3], None, skipped

    legacy = base / "snapshot.json"
    if legacy.exists():
        data, err = read_json_safe(legacy)
        if err == "icloud_dataless":
            skipped.append(_safe_rel(legacy))
            return legacy, None, "icloud_dataless", skipped
        if not err and data is not None:
            return legacy, data, None, skipped
        return legacy, None, err or "unreadable_snapshot", skipped

    if skipped:
        return None, None, "icloud_dataless", skipped
    return base / "snapshot.json", None, "missing", []


def _load_json_domain(domain_dir: Path, pattern: str, now: datetime, sla_hours: float, preloaded: dict[str, Any] | None = None) -> tuple[Path, dict[str, Any] | None, float | None, list[str], dict[str, Any] | None]:
    snap_path = domain_dir / pattern
    if preloaded is not None:
        data, err = preloaded, None
    else:
        data, err = read_json_safe(snap_path)
    if err or data is None:
        return snap_path, None, None, [], {"status": "degraded", "reason": err, "source": rel_to_root(snap_path)}
    age_h = hours_since(parse_iso_dt(data.get("generated_at")), now)
    issues = [f"snapshot_stale ({age_h}h > {sla_hours}h)"] if (age_h is not None and age_h > sla_hours) else []
    return snap_path, data, age_h, issues, None


def extract_body(domain_dir: Path, pattern: str, now: datetime, sla_hours: float, *, preloaded: dict[str, Any] | None = None, goals_data: dict[str, Any] | None = None) -> dict[str, Any]:
    snap_path, data, age_h, issues, err_res = _load_json_domain(domain_dir, pattern, now, sla_hours, preloaded)
    if err_res is not None or data is None:
        return err_res or {"status": "degraded", "reason": "missing", "source": rel_to_root(snap_path)}
    rd, bc, cyc, st = data.get("readiness") or {}, data.get("body_composition") or {}, data.get("cycling") or {}, data.get("strength") or {}
    sig = rd.get("signals") or {}
    lag = rd.get("data_lag_days")
    if isinstance(lag, int) and lag >= 1:
        issues.append(f"health_data_lag_{lag}d")

    goals_summary = None
    try:
        g = goals_data if goals_data is not None else goals_mod.build_goals(snapshot=data, body_root=domain_dir, now=now)
        if g.get("available"):
            goals_summary = {
                "headline": g.get("headline"),
                "items": [{k: it.get(k) for k in ("key", "title", "status", "value_text", "target_text", "summary", "detail", "nudge")} for it in g.get("items") or []],
            }
    except Exception:
        pass
    return {
        "status": "degraded" if (age_h is not None and age_h > sla_hours) else "ok",
        "source": rel_to_root(snap_path),
        "generated_at": data.get("generated_at"),
        "as_of_date": data.get("as_of_date"),
        "age_hours": age_h,
        "issues": issues,
        "summary": {
            "goals": goals_summary,
            "readiness": {
                "level": rd.get("level"), "recommendation": rd.get("recommendation"), "data_lag_days": lag,
                "reasons": rd.get("reasons") or [], "hrv_overnight_ms": (sig.get("hrv") or {}).get("overnight_value"),
                "rhr_bpm": (sig.get("rhr") or {}).get("value"), "sleep_hours": (sig.get("sleep") or {}).get("hours"),
            },
            "body_composition": {k: bc.get(k) for k in ("weight_kg", "weight_date", "body_fat_pct", "lean_mass_kg", "target_weight_kg")},
            "cycling": {k: cyc.get(k) for k in ("ftp", "wkg", "ctl", "atl", "tsb", "acwr", "tss_7d")},
            "strength": {k: st.get(k) for k in ("current_week", "phase_label", "recorded_sessions_total", "planned_sessions_total")},
        },
    }


def extract_portfolio(domain_dir: Path, pattern: str, now: datetime, sla_hours: float) -> dict[str, Any]:
    chosen, data, err, skipped = select_latest_portfolio_export(domain_dir, pattern)
    if err or data is None or chosen is None:
        out: dict[str, Any] = {"status": "degraded", "reason": err or "missing"}
        if err == "no_device_exports":
            out["source"] = pattern
        if skipped:
            out["skipped_dataless"] = skipped
        return out
    age_h = hours_since(parse_iso_dt(data.get("generatedAt")), now)
    ledger, market, val, port, prod, perf = (data.get(k) or {} for k in ("ledger", "market", "valuation", "portfolio", "producer", "performance"))
    issues: list[str] = []
    if data.get("stale"):
        issues.append(f"stale: {data.get('staleReasons')}")
    if ledger.get("syncComplete") is False:
        issues.append("sync_incomplete")
    if ledger.get("conflicts"):
        issues.append(f"ledger_conflicts={len(ledger['conflicts'])}")
    if ledger.get("possibleDuplicates"):
        issues.append(f"possible_duplicates={len(ledger['possibleDuplicates'])}")
    unresolved_market = [
        c for c in (market.get("conflicts") or [])
        if not isinstance(c, dict) or c.get("winningValue") is None
    ]
    if unresolved_market:
        issues.append(f"market_conflicts={len(unresolved_market)}")
    if val.get("complete") is False:
        issues.append("valuation_incomplete")
    if age_h is not None and age_h > sla_hours:
        issues.append(f"export_stale ({age_h}h > {sla_hours}h)")
    return {
        "status": "degraded" if issues else "ok",
        "source": rel_to_root(chosen),
        "generated_at": data.get("generatedAt"),
        "age_hours": age_h,
        "issues": issues,
        "privacy_note": "精确持仓与金额不写入跨领域简报；需查看明细时请直接读取 source 指定文件。",
        "summary": {
            "producer_device_id": prod.get("deviceId"), "producer_device_name": prod.get("deviceName"),
            "valuation_date": val.get("valuationDate"), "valuation_complete": val.get("complete"),
            "priced_holdings": val.get("pricedHoldings"), "total_holdings": val.get("totalHoldings"),
            "holdings_as_of": port.get("holdingsAsOf"), "sync_complete": ledger.get("syncComplete"),
            "event_count": ledger.get("eventCount"), "ledger_content_hash": ledger.get("contentHash"),
            "conflicts_count": len(ledger.get("conflicts") or []),
            "possible_duplicates_count": len(ledger.get("possibleDuplicates") or []),
            "market_conflicts_count": len(market.get("conflicts") or []),
            "performance": {
                "since_inception": perf.get("sinceInception"), "year": perf.get("year"),
                "month": perf.get("month"), "annualized_status": perf.get("annualizedStatus"),
            },
        },
    }


def extract_wiki_pending(domain_dir: Path, pattern: str, now: datetime, sla_hours: float) -> dict[str, Any]:
    doc_path = domain_dir / pattern
    if not doc_path.exists():
        return {"status": "degraded", "reason": "missing", "source": rel_to_root(doc_path)}
    if is_icloud_dataless(doc_path):
        return {"status": "degraded", "reason": "icloud_dataless", "source": rel_to_root(doc_path)}
    text = doc_path.read_text(encoding="utf-8")
    m = _UPDATED_RE.search(text)
    updated_str = m.group(1) if m else None
    age_h = hours_since(parse_iso_dt(updated_str), now)
    pending: list[str] = []
    in_sec = False
    for line in text.splitlines():
        if line.startswith("## 待决定与待跟踪"):
            in_sec = True
        elif in_sec:
            if line.startswith("## "):
                break
            if (st := line.strip()).startswith("- "):
                pending.append(st[2:].strip())
    issues = [f"updated_ago ({age_h}h > {sla_hours}h)"] if (age_h is not None and age_h > sla_hours) else []
    return {
        "status": "ok", "source": rel_to_root(doc_path), "updated": updated_str, "age_hours": age_h,
        "issues": issues, "summary": {"pending_count": len(pending), "pending_items": pending},
    }


def extract_cashflow(domain_dir: Path, pattern: str, now: datetime, sla_hours: float, *, preloaded: dict[str, Any] | None = None, preloaded_source: Path | None = None) -> dict[str, Any]:
    del pattern
    if preloaded is not None:
        snap_path = preloaded_source or (domain_dir / "data" / "snapshot.json")
        data, err, skipped = preloaded, None, []
    else:
        snap_path, data, err, skipped = select_latest_cashflow_snapshot(domain_dir)
    if err or data is None:
        out: dict[str, Any] = {"status": "degraded", "reason": err or "missing", "source": _safe_rel(snap_path) if snap_path else "domains/cashflow/data/devices/*/snapshot.json"}
        if skipped:
            out["skipped_dataless"] = skipped
        return out
    age_h = hours_since(parse_iso_dt(data.get("generated_at")), now)
    issues = [f"snapshot_stale ({age_h}h > {sla_hours}h)"] if (age_h is not None and age_h > sla_hours) else []
    s, alerts, sources = data.get("summary") or {}, data.get("alerts") or [], data.get("sources") or {}
    acc_ov = data.get("accounts_overview") or {}
    dismissed_ids: set[str] = set()
    fa_path = DATA_DIR / "finance_alerts_state.json"
    if fa_path.exists():
        fa_raw, _ = read_json_safe(fa_path)
        if isinstance(fa_raw, dict):
            dismissed_ids = {str(x) for x in (fa_raw.get("dismissed_ids") or []) if x}
    high = [
        a for a in alerts
        if a.get("severity") == "high"
        and str(a.get("id") or "") not in dismissed_ids
        and f"fin-alert-{a.get('id') or a.get('title') or ''}" not in dismissed_ids
    ]
    if high:
        issues.append(f"high_alerts={len(high)}")
    stale_accounts = acc_ov.get("stale_accounts") or []
    return {
        "status": "degraded" if issues else "ok",
        "source": _safe_rel(snap_path) if snap_path else "domains/cashflow/data/devices/*/snapshot.json",
        "generated_at": data.get("generated_at"),
        "as_of_date": data.get("as_of_date"),
        "age_hours": age_h,
        "issues": issues,
        "privacy_note": "精确消费金额与账户余额不写入跨领域简报；需查看明细时请读取本地快照或使用 finance_overview。",
        "summary": {
            "active_subscriptions_count": s.get("active_subscriptions_count"),
            "at_risk_subscriptions_count": s.get("at_risk_subscriptions_count"),
            "current_month": s.get("current_month"),
            "budget_used_pct": s.get("budget_used_pct"),
            "high_alert_count": len(high),
            "high_alert_titles": [_redact_brief_text(a.get("title")) for a in high[:5]],
            "cmb_statements": sources.get("cmb_statements", 0),
            "total_transactions": s.get("total_transactions", 0),
            "accounts_count": int(acc_ov.get("accounts_count") or s.get("accounts_count") or 0),
            "stale_accounts_count": len(stale_accounts),
            "has_cash_anchor": bool(acc_ov.get("has_cash_anchor", False)),
        },
    }


def extract_feed(domain_dir: Path, pattern: str, now: datetime, sla_hours: float, *, preloaded: dict[str, Any] | None = None) -> dict[str, Any]:
    snap_path, data, age_h, issues, err_res = _load_json_domain(domain_dir, pattern, now, sla_hours, preloaded)
    if err_res is not None or data is None:
        return err_res or {"status": "degraded", "reason": "missing", "source": rel_to_root(snap_path)}
    s, highlights = data.get("summary") or {}, data.get("highlights") or []
    if s.get("all_sources_failed") or (int(s.get("sources_enabled") or 0) > 0 and int(s.get("sources_ok") or 0) == 0):
        issues.append("all_sources_failed")
    return {
        "status": "degraded" if issues else "ok", "source": rel_to_root(snap_path),
        "generated_at": data.get("generated_at"), "as_of_date": data.get("as_of_date"), "age_hours": age_h, "issues": issues,
        "summary": {
            "visible_count": s.get("visible_count", 0), "saved_count": s.get("saved_count", 0),
            "sources_ok": s.get("sources_ok", 0), "sources_enabled": s.get("sources_enabled", 0),
            "by_topic": s.get("by_topic") or {},
            "top_titles": [h.get("title") for h in highlights[:5] if isinstance(h, dict) and h.get("title")],
        },
    }


def build_brief(now: datetime | None = None, *, preloaded: dict[str, Any] | None = None) -> dict[str, Any]:
    now = now or common.now_utc()
    registry, reg_err = read_json_safe(REGISTRY_PATH)
    if reg_err or registry is None:
        raise FileNotFoundError(f"Missing registry: {REGISTRY_PATH}")
    pre = preloaded or {}
    domains_out: dict[str, Any] = {}
    overall_issues: list[str] = []

    for entry in registry.get("domains", []):
        dom_id, rel_path, mode, pattern = entry["id"], entry["path"], entry.get("snapshot_mode", "generic"), entry.get("snapshot_pattern", "")
        sla = float(entry.get("freshness_sla_hours", 48))
        domain_dir = resolve_domain_path(rel_path)
        if not domain_dir.exists():
            domains_out[dom_id] = {"name": entry.get("name", dom_id), "path": rel_path, "status": "missing", "reason": "domain_directory_not_found"}
            overall_issues.append(f"{dom_id}: directory missing ({rel_path})")
            continue
        if mode == "body_unified_snapshot":
            res = extract_body(domain_dir, pattern, now, sla, preloaded=pre.get("body_snap"), goals_data=pre.get("body_goals"))
        elif mode == "portfolio_latest_non_stale":
            res = extract_portfolio(domain_dir, pattern, now, sla)
        elif mode == "wiki_pending_decisions":
            res = extract_wiki_pending(domain_dir, pattern, now, sla)
        elif mode == "cashflow_snapshot":
            res = extract_cashflow(domain_dir, pattern, now, sla, preloaded=pre.get("cashflow_snap"), preloaded_source=pre.get("cashflow_source"))
        elif mode == "feed_snapshot":
            res = extract_feed(domain_dir, pattern, now, sla, preloaded=pre.get("feed_snap"))
        else:
            sp = domain_dir / pattern
            res = {"status": "ok" if sp.exists() else "degraded", "source": rel_to_root(sp), "reason": None if sp.exists() else "missing"}
        res.update({"name": entry.get("name", dom_id), "path": rel_path, "privacy": entry.get("privacy")})
        domains_out[dom_id] = res
        if res.get("status") != "ok":
            overall_issues.append(f"{dom_id}: {res.get('reason') or ', '.join(res.get('issues', []))}")

    return {
        "schema_version": 1, "project": registry.get("project", "personos"), "generated_at": now.isoformat(),
        "producer_host": safe_hostname(), "status": "degraded" if overall_issues else "ok",
        "issues": overall_issues, "domains": domains_out,
    }


def format_markdown(brief: dict[str, Any]) -> str:
    lines = [f"# personos 跨领域简报（{brief['generated_at'][:19]}Z · {brief['producer_host']}）", "", f"- **整体状态**：`{brief['status']}`"]
    if brief.get("issues"):
        lines.append(f"- **待关注异常**：{'；'.join(brief['issues'])}")
    lines.append("")
    domains = brief.get("domains", {})

    if body := domains.get("body"):
        lines.append("## 1. 身体与训练（body-tracing）")
        if s := body.get("summary"):
            r, bc, c, st = s["readiness"], s["body_composition"], s["cycling"], s["strength"]
            lines += [
                f"- **恢复准入**：`{r.get('level')}` · {r.get('recommendation')}（数据日期 `{body.get('as_of_date')}`，滞后 {r.get('data_lag_days')} 天）",
                f"- **生理信号**：夜间 HRV {r.get('hrv_overnight_ms')} ms｜静息心率 {r.get('rhr_bpm')} bpm｜睡眠 {r.get('sleep_hours')} h",
                f"- **体成分**：体重 {bc.get('weight_kg')} kg（{bc.get('weight_date')}，目标 {bc.get('target_weight_kg')} kg）｜体脂 {bc.get('body_fat_pct')}%｜瘦体重 {bc.get('lean_mass_kg')} kg",
                f"- **骑行负荷**：FTP {c.get('ftp')} W（{c.get('wkg')} W/kg）｜CTL {c.get('ctl')} / ATL {c.get('atl')} / TSB {c.get('tsb')}｜ACWR {c.get('acwr')}｜近 7 天 TSS {c.get('tss_7d')}",
            ]
            for it in (s.get("goals") or {}).get("items") or []:
                extra = "；".join(x for x in (it.get("detail"), it.get("nudge")) if x)
                lines.append(f"- **目标·{it.get('title')}**：{it.get('value_text')} / {it.get('target_text')}｜{it.get('summary')}" + (f"（{extra}）" if extra else ""))
            lines.append(f"- **力量课表**：第 {st.get('current_week')} 周（{st.get('phase_label')}）｜已记录 {st.get('recorded_sessions_total')}/{st.get('planned_sessions_total')} 次")
        else:
            lines.append(f"- 状态：`{body.get('status')}`（{body.get('reason')}）")
        lines.append("")

    if port := domains.get("portfolio"):
        lines.append("## 2. 个人资产账本（portfolio）")
        if s := port.get("summary"):
            lines += [
                f"- **估值与同步**：估值日 `{s.get('valuation_date')}`（完整={s.get('valuation_complete')}，已报价 {s.get('priced_holdings')}/{s.get('total_holdings')}）｜账本同步完整={s.get('sync_complete')}（{s.get('event_count')} 条事件，来源 `{s.get('producer_device_name')}`）",
                f"- **冲突检查**：账本冲突 {s.get('conflicts_count')}｜疑似重复 {s.get('possible_duplicates_count')}｜行情分歧 {s.get('market_conflicts_count')}",
                f"- **隐私边界**：{port.get('privacy_note')}",
            ]
        else:
            lines.append(f"- 状态：`{port.get('status')}`（{port.get('reason')}）")
        lines.append("")

    if wiki := domains.get("investing-wiki"):
        lines.append("## 3. 个人投资知识库（llm-wiki）")
        if s := wiki.get("summary"):
            lines.append(f"- **待决定与待跟踪（{s.get('pending_count')} 项，更新于 `{wiki.get('updated')}`）**：")
            lines.extend(f"  - {item}" for item in s.get("pending_items", []))
        else:
            lines.append(f"- 状态：`{wiki.get('status')}`（{wiki.get('reason')}）")
        lines.append("")

    if cf := domains.get("cashflow"):
        lines.append("## 4. 账单与订阅监控（cashflow）")
        if s := cf.get("summary"):
            lines += [
                f"- **订阅与预算**：在用订阅 {s.get('active_subscriptions_count')} 项（异常 {s.get('at_risk_subscriptions_count')} 项）｜{s.get('current_month')} 预算已用 {s.get('budget_used_pct')}%｜已登记账户 {s.get('accounts_count', 0)} 个",
                f"- **数据源**：招行电子账单已入库 {s.get('cmb_statements')} 份｜累计记录 {s.get('total_transactions')} 笔",
                f"- **隐私边界**：{cf.get('privacy_note')}",
                *(f"  - ⚠️ {t}" for t in s.get("high_alert_titles") or []),
            ]
        else:
            lines.append(f"- 状态：`{cf.get('status')}`（{cf.get('reason')}）")
        lines.append("")

    if fd := domains.get("feed"):
        lines.append("## 5. 关注领域内容推送（feed）")
        if s := fd.get("summary"):
            lines += [
                f"- **精选池**：共 {s.get('visible_count')} 条（收藏 {s.get('saved_count')} 条｜源 {s.get('sources_ok')}/{s.get('sources_enabled')} 正常）",
                *(f"  - {t}" for t in s.get("top_titles") or []),
            ]
        else:
            lines.append(f"- 状态：`{fd.get('status')}`（{fd.get('reason')}）")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build personos cross-domain read-only brief.")
    parser.add_argument("--markdown", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--no-write", action="store_true")
    args = parser.parse_args(argv)
    brief = build_brief()
    out_path = DATA_DIR / f"brief--{brief['producer_host']}.json"
    if not args.no_write:
        write_atomic(out_path, brief)
    if args.json:
        print(json.dumps(brief, ensure_ascii=False, indent=2))
    elif args.markdown:
        print(format_markdown(brief), end="")
    else:
        print(f"status={brief['status']} host={brief['producer_host']} output={out_path}")
        for issue in brief.get("issues") or []:
            print(f"  - {issue}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
