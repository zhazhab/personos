#!/usr/bin/env python3
"""Daily `memory_dream` routine handler (memory sedimentation + due decision review)."""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from . import body_common as bc


def run(ctx: dict[str, Any]) -> dict[str, Any]:
    hub_dir = str((Path(ctx.get("personos_root") or Path(__file__).resolve().parents[2]) / "hub").resolve())
    if hub_dir not in sys.path:
        sys.path.insert(0, hub_dir)
    import memory  # noqa: E402

    params, today = ctx.get("params") or {}, datetime.now().astimezone().date().isoformat()
    dream_res = memory.run_memory_dream(offline=bool(ctx.get("offline_only", False) or params.get("offline", False)), harness_id=str(params.get("harness") or "").strip() or None, force=bool(params.get("force", False)))
    summary = memory.build_memory_summary(today=today)
    draft, due_decs = summary.get("pending_draft"), summary.get("due_decisions") or []
    due_total = int(summary.get("due_decisions_count") or len(due_decs))
    active_cnt, prefs_cnt, theories_cnt = (int(summary.get(k) or 0) for k in ("active_decisions_count", "preferences_count", "theory_topics_count"))
    ev_cnt, raw_st = int(dream_res.get("evidence_count") or 0), str(dream_res.get("status") or "no_change")
    status_cn = {"draft_ready": "生成候选偏好草稿", "no_change": "无新增长期偏好", "no_new_evidence": "无新对话记录"}.get(raw_st, raw_st)

    draft_body = [
        f"- 候选草稿 ID：`{draft['draft_id']}`（方式：`{draft.get('mode')}`，样本 {draft.get('evidence_count', 0)} 条）",
        "- **只读草稿**：确认后合并写入本机 `hub/data/memory--<host>/preferences.md`，绝不静默修改 Git 跟踪的 `profile/USER.md`。",
        *bc.md_sub("本次提炼要点", bc.md_bullets(draft.get("highlights") or [])),
        *bc.md_section("候选偏好正文", [draft.get("proposed_body") or ""], 3),
        *(bc.md_section("变更对比", bc.md_code(draft["diff_preview"], "diff"), 3) if draft.get("diff_preview") else []),
    ] if draft else ["本次未发现需要新增或修订的长期偏好。"]

    due_body = (
        ([f"> 共 **{due_total}** 条到期决策，以下展示最早到期的 **{len(due_decs)}** 条。", ""] if due_total > len(due_decs) else [])
        + [
            ln for d in due_decs for ln in (
                f"### {d['title']}（{d['domain']} · {'已逾期 ' + str(abs(d['days_to_review'])) + ' 天' if isinstance(d.get('days_to_review'), int) and d['days_to_review'] < 0 else '今日到期'}）",
                bc.md_kv("当时决策", d["decision"]),
                *([bc.md_kv("依据", d["rationale"])] if d.get("rationale") else []),
                bc.md_kv("可证伪条件", "；".join(d.get("falsification_criteria") or [])),
                bc.md_kv("复盘动作", "结合最新实测数据，在「系统 → 长期记忆与决策」或直接对话判定为 `已验证 / 已证伪 / 已替代`。"), "",
            )
        ]
    ) if due_decs else [f"当前没有到期的决策复盘（进行中决策共 {active_cnt} 条）。"]

    lines = [
        f"# 记忆沉淀与决策复盘简报（{today}）", "",
        f"> 本次扫描近期对话 **{ev_cnt}** 条 · 提炼状态：**{status_cn}** · 本机已确认偏好 **{prefs_cnt}** 条 · 进行中决策 **{active_cnt}** 条（到期 **{due_total}** 条）· 领域理论底座 **{theories_cnt}** 篇。",
        *bc.md_section("一、偏好沉淀草稿（`memory_dream`）", draft_body),
        *bc.md_section("二、到期需复盘决策", due_body),
    ]
    highlights = ([f"生成候选偏好草稿（含 {len(draft.get('highlights') or []) or '若干'} 项更新），待一键确认"] if draft else []) + ([f"有 {due_total} 项决策到期复盘：" + "、".join(d["title"] for d in due_decs[:3])] if due_total else []) or [f"已扫描 {ev_cnt} 条近期消息，长期偏好与决策账本均处于最新状态"]
    actions = (["在 Studio「系统」页或今天待处理中一键确认或忽略本次偏好草稿"] if draft else []) + (["对照当前实测指标完成到期决策复盘（已验证 / 已证伪）"] if due_total else []) or ["继续正常对话即可，重要决定可用决策卡片一键沉淀"]
    summary_line = f"扫描 {ev_cnt} 条消息 · {status_cn}" + (f" · {due_total} 项决策待复盘" if due_total else f" · 进行中决策 {active_cnt} 项")
    coach_prompt = f"请结合 {today} 的记忆沉淀与决策复盘简报：" + (f"先帮我审查候选偏好草稿（{draft['draft_id']}）；" if draft else "") + (f"并逐项对照最新事实数据复盘到期决策：{'、'.join(d['title'] for d in due_decs[:3])}。" if due_decs else "检查当前进行中的决策是否需要补充或调整。")
    return {
        "title": f"记忆沉淀与决策复盘（{today[5:]}）", "grade": "caution" if due_total else ("info" if draft else "good"),
        "grade_label": "有待复盘项" if due_total else ("有候选偏好待确认" if draft else "已同步"),
        "summary": summary_line, "awaiting_confirmation": bool(draft or due_total), "period": {"start": today, "end": today},
        "kpis": [
            {"label": "扫描消息", "value": f"{ev_cnt} 条", "sub": status_cn},
            {"label": "已确认偏好", "value": f"{prefs_cnt} 条", "sub": "待确认 1 份" if draft else "无待确认草稿"},
            {"label": "到期决策", "value": f"{due_total} 项", "sub": f"进行中共 {active_cnt} 项"},
            {"label": "理论底座", "value": f"{theories_cnt} 篇", "sub": "运动科学 + 投资框架"},
        ],
        "highlights": highlights[:3], "warnings": [f"决策「{d['title']}」已到复盘日（{d['review_date']}），请对照最新数据验收" for d in due_decs[:4]],
        "actions": actions[:4], "coach_prompt": coach_prompt, "markdown": "\n".join(lines),
        "notify_title": "PersonOS · 记忆沉淀与决策复盘", "notify_body": summary_line,
    }
