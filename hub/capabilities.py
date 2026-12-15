#!/usr/bin/env python3
"""Deterministic Hub capability manifest & fast domain query tools for PersonOS."""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import aggregate
import common
import goals as goals_engine


def _read_json(path: Path) -> dict[str, Any] | None:
    data, err = aggregate.read_json_safe(path)
    return data if (not err and isinstance(data, dict)) else None


def build_capabilities_manifest() -> dict[str, Any]:
    return {
        "ok": True,
        "system": "PersonOS",
        "native_logging": {
            "nutrition_intake": {
                "supported_items": [
                    {"kind": "water", "name": "饮水", "unit": "ml", "range": [10, 3000], "apple_health_sync": True},
                    {"kind": "protein", "name": "蛋白质", "unit": "g", "range": [1, 200], "apple_health_sync": True},
                    {"kind": "carbs", "name": "碳水化合物", "unit": "g", "range": [1, 400], "apple_health_sync": True},
                    {"kind": "calories", "name": "热量", "unit": "kcal", "range": [1, 3000], "apple_health_sync": True},
                ],
                "food_catalog": "内置常见高蛋白/日常食品库，且每次确认拍照饮食卡片时自动记住食品名称、份量与卡路里，加速后续检索和计算",
                "entry_points": [
                    "iOS「今天」页一键快捷按钮（支持撤销）",
                    "iOS 桌面小组件 / Siri 快捷指令（「记录饮水」「记录蛋白」「记录碳水」）",
                    "对话拍照或文字描述饮食 → 先查个人食品库再生成一键确认卡片（含食品清单与卡路里），确认后记入并同步 Apple 健康",
                ],
            },
            "morning_checkin": {"fields": ["体重 (kg)", "体脂 (%)", "腹围 (cm)", "疲劳 (1-5)", "酸痛 (1-5)", "睡眠主观质量 (1-5)", "备注"], "entry_point": "iOS「今天」页右上角「晨起打卡」"},
            "decision_ledger": {"description": "可证伪中长期决策账本（领域、决策内容、依据、前提假设、证伪标准、复核日期、关联指标）", "entry_point": "对话生成 personos-decision 确认卡一键入库，每日 memory_dream 到期提醒复盘"},
            "triage_and_routines": {"description": "待处理项完成/稍后、定时周运动复盘与下周联合训练计划草稿（只读草案，确认后写回外部 App）"},
        },
        "domains": {
            "body": "身体与训练追踪（Intervals.icu 骑行功率/负荷 + 训记力量 + Apple 健康 HRV/睡眠/体成分 + 目标进度）",
            "cashflow": "账单、订阅与轻量账户监控（招行月度电子账单/短信 + Gmail 订阅 + 储蓄卡/货基/公积金/信用卡/贷款余额锚点）",
            "finance": "统一只读财务总账（聚合 Portfolio 证券市值与 Cashflow 现金/负债/消费，计算净资产、资产结构与安全垫月数）",
            "portfolio": "个人资产账本（只读脱敏展示比例与收益率，不暴露精确股数/成本/金额）",
            "investing": "个人投资知识库（12 家公司生意卡复核倒计时、经营结论与待拍板项，纯公司研究严格价格盲）",
        },
        "fast_tools": [
            {"name": "personos_capabilities", "desc": "查看系统支持的全部原生记录项、数据域与确定性工具"},
            {"name": "domain_brief", "desc": "跨 4 个领域的一站式实时摘要（身体/资产脱敏/投资复核/账单/例行）"},
            {"name": "body_query", "desc": "查询恢复准入、目标进度、今日补给、本周课表与近 N 天体征/训练趋势"},
            {"name": "food_catalog_search", "desc": "毫秒级检索个人食品与卡路里库（拍照/文字记饮食前优先查，命中直接精确计算）"},
            {"name": "food_catalog_upsert", "desc": "保存或校正个人常用食品的份量与卡路里/蛋白/碳水基准"},
            {"name": "cashflow_analyze", "desc": "毫秒级查询全部账单多月趋势、消费洞察、分类占比、Top 商户与按月/关键词筛选流水"},
            {"name": "finance_overview", "desc": "只读查询统一财务总览：净资产、总资产/总负债、资产结构占比、应急安全垫月数、账户快照与财务待关注"},
            {"name": "finance_balance_upsert", "desc": "创建/更新轻量现金或负债账户并记录不可变余额锚点（写入 domains/cashflow/data/accounts/）"},
            {"name": "investing_query", "desc": "查询 12 家生意卡复核窗口、现行结论与待决定事项（价格盲）"},
            {"name": "routines_status", "desc": "查询全部定时任务开关、下次执行时间与最近运行结果（等同 schedule_list）"},
            {"name": "schedule_list", "desc": "查看全部定时任务、即将执行时间线与 Mac 底层同步排期（只读）"},
            {"name": "schedule_upsert", "desc": "创建或修改 AI 定时任务（支持一次性/每天/工作日/每周/每 N 小时/手动与推送策略）"},
            {"name": "schedule_manage", "desc": "管理任意定时任务：暂停(pause)、恢复(resume)、跳过下次(skip_next)、取消跳过(clear_skip)、改排期(update_schedule)、立即运行(run_now)、删除(delete)"},
            {"name": "memory_search", "desc": "检索本地运动科学/投资方法论知识与历史决策"},
            {"name": "decision_list", "desc": "查看决策账本（支持按域与到期过滤）"},
        ],
    }


def _pick(d: dict[str, Any] | None, keys: tuple[str, ...]) -> dict[str, Any]:
    src = d or {}
    return {k: src[k] for k in keys if src.get(k) is not None}


def query_domain_brief(snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
    if not (isinstance(snapshot, dict) and snapshot.get("body") is not None):
        return {"ok": True, "brief": aggregate.build_brief()}
    body, cf, inv, port, rt = (snapshot.get(k) or {} for k in ("body", "cashflow", "investing", "portfolio", "routines"))
    upcoming = sorted(
        [{"company": c.get("company"), "verdict": c.get("verdict"), "next_review": c.get("next_review"), "days_to_review": c.get("days_to_review")} for c in (inv.get("companies") or []) if c.get("days_to_review") is not None],
        key=lambda x: x["days_to_review"],
    )[:5]
    return {
        "ok": True, "generated_at": snapshot.get("generated_at"), "overall_status": snapshot.get("overall_status"),
        "overall_issues": snapshot.get("overall_issues") or [],
        "body": {
            "available": body.get("available"), "as_of_date": body.get("as_of_date"), "readiness": body.get("readiness"),
            "goals": body.get("goals"), "intake": body.get("intake"), "fueling": body.get("fueling"), "body_composition": body.get("body_composition"),
            "cycling_summary": _pick(body.get("cycling"), ("ftp", "wkg", "ftp_w", "w_per_kg", "ctl", "atl", "tsb", "acwr", "tss_7d")),
            "strength_summary": _pick(body.get("strength"), ("current_week", "phase_label", "phase", "completed_sessions_total", "recorded_sessions_total", "planned_sessions_total", "completed_sessions", "planned_sessions")),
        },
        "cashflow": {"available": cf.get("available"), "summary": cf.get("summary"), "insights": (cf.get("analytics") or {}).get("insights") or [], "high_alerts": [a for a in (cf.get("alerts") or []) if a.get("severity") == "high"]},
        "investing": {"available": inv.get("available"), "verdict_counts": inv.get("verdict_counts"), "upcoming_reviews": upcoming, "pending_items_count": len(inv.get("pending_items") or [])},
        "portfolio": {"available": port.get("available"), "stale": port.get("stale"), "performance": port.get("performance"), "ledger": port.get("ledger"), "privacy_note": "精确金额与持仓股数已按隐私边界脱敏"},
        "routines": {k: rt.get(k) for k in ("enabled_count", "due_count", "error_count", "next_upcoming")},
        "triage_top": (snapshot.get("triage_queue") or [])[:8],
    }


def query_body(params: dict[str, Any], snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
    days = max(1, min(int(params.get("days") or 14), 90))
    raw_snap = _read_json(aggregate.ROOT / "domains" / "body-tracing" / "data" / "unified" / "snapshot.json")
    body_payload = (snapshot or {}).get("body") if isinstance(snapshot, dict) else None
    if raw_snap is None and not body_payload:
        return {"ok": False, "error": "body_snapshot_unavailable"}
    raw_snap = raw_snap or {}
    bp = body_payload or {}
    daily = list(raw_snap.get("daily_health") or raw_snap.get("health_daily") or (raw_snap.get("health") or {}).get("recent_30d") or [])
    recent_daily = daily[-days:]
    recent_rides = list((raw_snap.get("cycling") or {}).get("recent_activities") or [])[:10]
    goals_data = bp.get("goals")
    if goals_data is None:
        try:
            goals_data = goals_engine.build_goals(snapshot=raw_snap)
        except Exception:
            goals_data = None
    return {
        "ok": True,
        **{k: bp.get(k) or raw_snap.get(k) for k in ("as_of_date", "readiness", "intake", "fueling", "body_composition", "this_week")},
        "goals": goals_data,
        "cycling_metrics": _pick(raw_snap.get("cycling"), ("ftp", "wkg", "ftp_w", "w_per_kg", "ctl", "atl", "tsb", "acwr", "tss_7d", "hours_7d")),
        "recent_rides": [
            {"date": r.get("date") or r.get("start_date_local"), "name": r.get("name"), "duration_min": r.get("duration_min") or r.get("moving_time_min"), "tss": r.get("tss") or r.get("icu_training_load"), "np_w": r.get("np_w") or r.get("weighted_avg_watts"), "avg_hr": r.get("avg_hr") or r.get("average_heartrate")}
            for r in recent_rides
        ],
        "recent_daily_days": len(recent_daily),
        "recent_daily": [
            {"date": d.get("date"), "hrv_overnight": d.get("hrv_sdnn_overnight") or d.get("hrv_overnight") or d.get("hrv_sdnn"), "resting_hr": d.get("resting_hr"), "sleep_hours": d.get("sleep_hours"), "weight_kg": d.get("weight_kg")}
            for d in recent_daily
        ],
    }


def filter_cashflow_transactions(
    all_txns: list[dict[str, Any]], *, month: str = "", category: str = "", q: str = "", limit: int = 120, min_amount: float | None = None, compact: bool = False,
) -> dict[str, Any]:
    """Shared cashflow transaction filter used by both Hub REST and `cashflow_analyze` tool."""
    m_f, c_f, q_f = (month or "").strip(), (category or "").strip(), (q or "").strip().lower()
    matched: list[dict[str, Any]] = []
    net = 0.0
    for t in all_txns:
        if m_f and not str(t.get("date") or "").startswith(m_f):
            continue
        if c_f and str(t.get("category") or "") != c_f:
            continue
        if q_f and q_f not in f"{t.get('merchant') or ''} {t.get('category') or ''} {t.get('date') or ''}".lower():
            continue
        amt = abs(float(t.get("amount_cny") or 0.0))
        if min_amount is not None and amt < min_amount:
            continue
        if t.get("direction") == "expense":
            net += amt
        elif t.get("direction") == "refund":
            net -= amt
        matched.append({k: t.get(k) for k in ("date", "merchant", "category", "amount_cny", "currency", "direction", "large_flag")} if compact else t)
    return {
        "month": m_f or None, "category": c_f or None, "q": q_f or None,
        "matched_count": len(matched), "total_matched": len(matched),
        "net_spend_cny": round(max(0.0, net), 2), "transactions": matched[: max(1, min(limit, 500))],
    }


def query_cashflow(params: dict[str, Any]) -> dict[str, Any]:
    try:
        import server as server_mod
        cf_data_dir = server_mod._cashflow_data_dir()
    except Exception:
        cf_data_dir = aggregate.ROOT / "domains" / "cashflow" / "data"
    chosen, snap, err, _ = aggregate.select_latest_cashflow_snapshot(aggregate.ROOT / "domains" / "cashflow", data_dir=cf_data_dir)
    if err or snap is None:
        return {"ok": False, "error": "cashflow_snapshot_unavailable"}
    month = str(params.get("month") or "").strip()
    category = str(params.get("category") or "").strip()
    q = str(params.get("q") or params.get("query") or "").strip()
    limit = max(1, min(int(params.get("limit") or 30), 200))
    raw_min = params.get("min_amount")
    min_amt = float(raw_min) if raw_min not in (None, "") else None
    out: dict[str, Any] = {
        "ok": True, "generated_at": snap.get("generated_at"), "as_of_date": snap.get("as_of_date"),
        "sources": snap.get("sources"), "summary": snap.get("summary"), "analytics": snap.get("analytics") or {},
        "accounts_overview": snap.get("accounts_overview") or {},
        "alerts": snap.get("alerts") or [], "subscriptions": snap.get("subscriptions") or [],
        "months_series": [{k: m.get(k) for k in ("month", "total_cny", "count", "mom_pct", "categories")} for m in (snap.get("months_series") or [])],
    }
    if month:
        out["selected_month_detail"] = next((m for m in (snap.get("months_series") or []) if m.get("month") == month), None)
    if month or category or q or min_amt is not None:
        idx = _read_json(chosen.parent / "transactions_index.json") if chosen else None
        if idx is None:
            idx = _read_json(cf_data_dir / "transactions_index.json")
        all_txns = list((idx or {}).get("transactions") or snap.get("recent_transactions") or [])
        out["filtered"] = filter_cashflow_transactions(all_txns, month=month, category=category, q=q, limit=limit, min_amount=min_amt, compact=True)
    return out


def query_finance_overview(params: dict[str, Any]) -> dict[str, Any]:
    del params
    import finance as finance_mod
    try:
        import server as server_mod
        cf_data_dir = server_mod._cashflow_data_dir()
    except Exception:
        cf_data_dir = aggregate.ROOT / "domains" / "cashflow" / "data"
    overview = finance_mod.build_finance_overview(cashflow_data_dir=cf_data_dir, include_exact=True)
    return {"ok": True, **overview}


def upsert_finance_balance_tool(params: dict[str, Any], *, permission_mode: str = "read_only") -> dict[str, Any]:
    if str(permission_mode or "read_only").strip() not in ("workspace_write", "full_access"):
        return {"ok": False, "error": "forbidden_read_only_tool:finance_balance_upsert"}
    import server as server_mod
    payload = dict(params or {})
    payload.setdefault("source", "agent_tool")
    ok, res = server_mod.upsert_finance_balance_or_account(payload)
    if not ok:
        return {"ok": False, "error": str(res.get("error") or "更新账户余额失败")}
    fin = server_mod.load_finance_payload(common.now_utc(), include_exact=True)
    return {"ok": True, **res, "finance": fin}


def query_investing(params: dict[str, Any], snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
    """Strictly price-blind query over company business cards ONLY."""
    del snapshot
    cdir = aggregate.ROOT / "domains" / "llm-wiki" / "20-wiki" / "investing" / "companies"
    today = date.today()
    all_co: list[dict[str, Any]] = []
    if cdir.exists():
        for cp in sorted(cdir.glob("*/index.md")):
            if aggregate.is_icloud_dataless(cp):
                continue
            try:
                meta, _ = common.parse_frontmatter(cp.read_text(encoding="utf-8"))
            except OSError:
                continue
            slug = cp.parent.name
            nr = str(meta.get("next_review") or "")
            try:
                days_to: int | None = (date.fromisoformat(nr[:10]) - today).days if nr else None
            except ValueError:
                days_to = None
            all_co.append({"company": meta.get("company") or slug, "slug": slug, "verdict": str(meta.get("verdict") or "unknown"), "next_review": nr, "days_to_review": days_to, "doc_path": f"20-wiki/investing/companies/{slug}/index.md"})
    if not all_co:
        return {"ok": False, "price_blind": True, "error": "investing_cards_unavailable", "companies": []}
    all_co.sort(key=lambda c: (c["days_to_review"] if c["days_to_review"] is not None else 9999, str(c["company"])))
    vc: dict[str, int] = {}
    for c in all_co:
        vc[c["verdict"]] = vc.get(c["verdict"], 0) + 1
    q = str(params.get("company") or params.get("q") or "").strip().lower()
    filtered = [c for c in all_co if q in f"{c['company']} {c['slug']} {c['verdict']}".lower()] if q else all_co
    return {"ok": True, "price_blind": True, "verdict_counts": vc, "companies_count": len(filtered), "companies": filtered}


def _handle_schedule_tool(name: str, params: dict[str, Any], *, snapshot_provider: Any = None, permission_mode: str = "read_only") -> dict[str, Any]:
    import server as server_mod
    from routines import store as routine_store

    if name == "schedule_list":
        rt = server_mod.load_routines_payload(common.now_utc())
        if not rt.get("available"):
            return {"ok": False, "error": rt.get("reason") or "routines_unavailable"}
        compact_tasks = [
            {
                "id": r.get("id"), "name": r.get("name"), "kind": r.get("kind"),
                "enabled": r.get("enabled"), "executor_label": r.get("executor_label"),
                "push_mode": r.get("push_mode"), "goal": r.get("goal") or r.get("description"),
                "schedule_label": r.get("schedule_label"), "next_trigger": r.get("next_trigger"),
                "next_in_seconds": r.get("next_in_seconds"), "next_runs": r.get("next_runs") or [],
                "skipped_next": bool(r.get("skipped_next")), "skipped_trigger": r.get("skipped_trigger"),
                "due": bool(r.get("due")), "last_success_at": r.get("last_success_at"),
                "latest_summary": (r.get("latest_run") or {}).get("summary"),
            }
            for r in (rt.get("routines") or [])
        ]
        return {
            "ok": True,
            "enabled_count": rt.get("enabled_count", 0),
            "due_count": rt.get("due_count", 0),
            "next_upcoming": rt.get("next_upcoming"),
            "upcoming_timeline": rt.get("upcoming_timeline") or [],
            "routines": compact_tasks,
            "system_schedules": rt.get("system_schedules") or [],
        }

    if str(permission_mode or "read_only").strip() not in ("workspace_write", "full_access"):
        return {"ok": False, "error": f"forbidden_read_only_tool:{name}"}

    if name == "schedule_upsert":
        ok, res = server_mod.upsert_agent_routine({"action": "save", **(params or {})})
        return res if ok else {"ok": False, "error": res.get("error") or "保存定时任务失败"}

    # schedule_manage
    rid = str(params.get("id") or "").strip()
    act = str(params.get("action") or "").strip().lower()
    if not rid or not act:
        return {"ok": False, "error": "schedule_manage 需要提供 id 与 action（pause/resume/skip_next/clear_skip/update_schedule/run_now/delete）"}
    if act in ("skip_next", "skip", "clear_skip"):
        ok, res = server_mod.skip_routine(rid, clear=(act == "clear_skip"))
        if not ok:
            return {"ok": False, "error": res.get("error") or "跳过操作失败"}
        rt = server_mod.load_routines_payload(common.now_utc())
        item = next((r for r in (rt.get("routines") or []) if r.get("id") == rid), None)
        return {**res, "next_trigger": (item or {}).get("next_trigger"), "skipped_trigger": (item or {}).get("skipped_trigger")}

    cfg_path = aggregate.ROOT / "routines" / "config.json"
    is_builtin = any(r.get("id") == rid for r in (routine_store.load_config(cfg_path).get("routines") or []))
    if act in ("pause", "resume"):
        enabled = act == "resume"
        if is_builtin:
            upd, err = routine_store.update_routine_config(rid, {"enabled": enabled}, config_path=cfg_path)
            if err or upd is None:
                return {"ok": False, "error": err or "更新开关失败"}
            server_mod.invalidate_state_cache()
        else:
            ok, res = server_mod.upsert_agent_routine({"action": "toggle", "id": rid, "enabled": enabled})
            if not ok:
                return {"ok": False, "error": res.get("error") or "更新开关失败"}
        rt = server_mod.load_routines_payload(common.now_utc())
        item = next((r for r in (rt.get("routines") or []) if r.get("id") == rid), None)
        return {"ok": True, "id": rid, "enabled": enabled, "next_trigger": (item or {}).get("next_trigger"), "schedule_label": (item or {}).get("schedule_label")}

    if act == "update_schedule":
        if is_builtin:
            upd, err = routine_store.update_routine_config(rid, params, config_path=cfg_path)
            if err or upd is None:
                return {"ok": False, "error": err or "更新排期失败"}
            server_mod.invalidate_state_cache()
        else:
            existing = next((t for t in server_mod._load_agent_routines() if t.get("id") == rid), None)
            if existing is None:
                return {"ok": False, "error": f"未找到定时任务：{rid}"}
            merged = {**existing, **params, "action": "save", "id": rid}
            ok, res = server_mod.upsert_agent_routine(merged)
            if not ok:
                return {"ok": False, "error": res.get("error") or "更新排期失败"}
        rt = server_mod.load_routines_payload(common.now_utc())
        item = next((r for r in (rt.get("routines") or []) if r.get("id") == rid), None)
        return {"ok": True, "id": rid, "schedule_label": (item or {}).get("schedule_label"), "next_trigger": (item or {}).get("next_trigger"), "next_runs": (item or {}).get("next_runs") or []}

    if act == "delete":
        if is_builtin:
            return {"ok": False, "error": "内置定时任务不可删除，可改用 pause 暂停"}
        ok, res = server_mod.upsert_agent_routine({"action": "delete", "id": rid})
        return res if ok else {"ok": False, "error": res.get("error") or "删除失败"}

    if act == "run_now":
        if is_builtin:
            from routines import runner as routine_runner
            cfg = routine_store.load_config(cfg_path)
            target = next((r for r in (cfg.get("routines") or []) if r.get("id") == rid), None)
            if target is None:
                return {"ok": False, "error": f"未找到定时任务：{rid}"}
            rdir = aggregate.ROOT / "routines"
            try:
                res = routine_runner.execute_routine(target, trigger="manual", do_sync=bool(params.get("sync", False)), offline_only=bool(params.get("offline", False)), personos_root=aggregate.ROOT, data_dir=rdir / "data", runs_dir=rdir / "data" / "runs", quiet_cfg=cfg.get("quiet_hours"))
            except routine_store.RoutineLockBusy as exc:
                return {"ok": False, "error": str(exc)}
            server_mod.invalidate_state_cache()
            return {"ok": res.get("status") == "ok", "id": rid, "result": res}
        ok, res = server_mod.run_agent_routine(rid, trigger="manual")
        return res if ok else {"ok": False, "error": res.get("error") or "执行失败"}

    return {"ok": False, "error": f"不支持的操作：{act}"}


def dispatch_domain_tool(name: str, params: dict[str, Any], *, snapshot_provider: Any = None, permission_mode: str = "read_only") -> dict[str, Any] | None:
    t = (name or "").strip().lower()
    if t == "personos_capabilities":
        return build_capabilities_manifest()
    if t == "cashflow_analyze":
        return query_cashflow(params)
    if t == "finance_overview":
        return query_finance_overview(params)
    if t == "finance_balance_upsert":
        return upsert_finance_balance_tool(params, permission_mode=permission_mode)
    if t == "investing_query":
        return query_investing(params)
    if t in ("schedule_list", "schedule_upsert", "schedule_manage"):
        return _handle_schedule_tool(t, params, snapshot_provider=snapshot_provider, permission_mode=permission_mode)
    if t in ("food_catalog_search", "food_catalog_upsert"):
        import body_service
        if t == "food_catalog_search":
            return body_service.search_food_catalog_safe(query=str(params.get("q") or params.get("query") or "").strip(), limit=max(1, min(int(params.get("limit") or 15), 50)))
        if str(permission_mode or "read_only").strip() not in ("workspace_write", "full_access"):
            return {"ok": False, "error": "forbidden_read_only_tool:food_catalog_upsert"}
        return body_service.upsert_food_catalog_safe(params)
    if t in ("domain_brief", "body_query", "routines_status"):
        snap = None
        if callable(snapshot_provider):
            try:
                snap = snapshot_provider()
            except Exception:
                snap = None
        if t == "domain_brief":
            return query_domain_brief(snap)
        if t == "body_query":
            return query_body(params, snap)
        rt = (snap or {}).get("routines") if isinstance(snap, dict) else None
        return {"ok": True, **rt} if (isinstance(rt, dict) and rt.get("available")) else {"ok": False, "error": "routines_unavailable"}
    return None
