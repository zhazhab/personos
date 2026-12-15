#!/usr/bin/env python3
"""Isolated ephemeral PersonOS Hub server for deterministic Web & iOS UI E2E tests.

- Uses a temporary `DATA_DIR` so real chat threads, tokens, and harness configs are NEVER modified.
- Reads real read-only domain snapshots (body/investing/cashflow/routines) so UI renders realistic data.
- Registers fast, deterministic fake local CLI harnesses (`agy` / `claude` / `codex`) so UI E2E tests
  exercise real SSE streaming, model dropdowns, tool steps, Markdown code blocks, and confirmation cards
  with zero external LLM API calls or flakiness.
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
from datetime import date, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HUB_DIR = ROOT / "hub"
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

import aggregate  # noqa: E402
import harness  # noqa: E402
import server  # noqa: E402


FAKE_AGY_SCRIPT = r"""#!/usr/bin/env python3
import json, sys, time

args = sys.argv[1:]
if "--version" in args:
    print("2.0.0-e2e", flush=True)
    sys.exit(0)
if args and args[0] == "models":
    print("gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)")
    print("gemini-4-neon-high\tGemini 4 Neon (High)")
    print("claude-sonnet-5-5-high\tClaude Sonnet 5.5 (High)")
    print("claude-opus-5-5-high\tClaude Opus 5.5 (High)")
    sys.exit(0)

prompt = args[-1] if args else ""
user_line = prompt.splitlines()[-1].strip() if prompt else ""
resumed = "--conversation" in args
is_subagent = "<personos-subagent-protocol>" in prompt
is_summarizer = "<EVICTED_MESSAGES>" in prompt and not is_subagent
has_quote = ("[用户选中并引用了" in prompt) or ("[用户提供的摘录" in prompt)
is_slow = ("排队测试" in user_line or "慢一点" in user_line) and not is_subagent and not is_summarizer
wants_subagent = any(k in user_line for k in ("后台", "子任务", "长程")) and not is_subagent and not is_summarizer
conv_id = "conv_e2e_sum" if is_summarizer else ("conv_e2e_sub" if is_subagent else "conv_e2e_fixed")

print(json.dumps({"event": "init", "conversation_id": conv_id}), flush=True)
if not is_summarizer:
    time.sleep(0.06)
    print(
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "step_type": "tool",
                    "tool_name": "read_file",
                    "tool_info": {"name": "read_file", "parameters": {"path": "profile/USER.md"}},
                    "state": "ACTIVE",
                },
            }
        ),
        flush=True,
    )
    time.sleep(6.0 if is_slow else (0.35 if is_subagent else 0.08))
    print(
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "step_type": "tool",
                    "tool_name": "read_file",
                    "tool_info": {"name": "read_file", "parameters": {"path": "profile/USER.md"}},
                    "state": "DONE",
                    "duration_seconds": 6.0 if is_slow else 0.1,
                },
            }
        ),
        flush=True,
    )

if is_summarizer:
    reply = (
        "### 推进中事项\n"
        "- 已派发后台子任务完成近 4 周训练与睡眠相关性深度复盘。\n\n"
        "### 已拍板结论\n"
        "- 训前 1 小时补充 40 g 易吸收碳水，训后 30 分钟内补充 30 g 蛋白与 50 g 碳水。\n"
        "- 保持每周 2 次高强度与 1 次长耐力，睡眠目标 7.5 小时以上。\n\n"
        "### 用户偏好与约束\n"
        "- 回答先给结论、短段落列表，严禁包含精确金额与密钥。\n\n"
        "### 未决问题\n"
        "- 待确认下周阈值课与长耐力骑行的具体日期安排。"
    )
elif is_subagent:
    reply = (
        "### 结论摘要\n"
        "- 近 4 周有氧基础稳定，睡眠达标率与高功率输出呈明显正相关。\n"
        "- 建议保持每周 2 次高强度与 1 次长耐力，并把睡眠稳定在 7.5 小时以上。\n\n"
        "### 详细分析\n"
        "已在独立后台子 Agent 中完成多文件核对，未阻塞主会话。"
    )
elif wants_subagent:
    reply = (
        "收到，这项深度复盘较耗时，我已派发独立后台子 Agent 在后台执行，你可以继续在主会话里聊其他事。\n\n"
        "```personos-subagent\n"
        '{"title":"近4周训练深度复盘","role":"训练分析师","goal":"全面复盘近4周骑行功率与睡眠相关性并给出建议","permission_mode":"read_only"}\n'
        "```"
    )
elif has_quote:
    reply = (
        f"已收到你的引用回复「{user_line}」。\n\n"
        "### 针对引用片段的补充\n"
        "- 已精准定位你引用的内容，补充执行细节：训前 1 小时补充 40 g 易吸收碳水，训后 30 分钟内补充 30 g 优质蛋白。"
    )
elif is_slow:
    reply = (
        f"已完成慢速分析「{user_line}」。\n\n"
        "### 负荷评估\n"
        "- 当前 ACWR 处于安全区间，可按计划推进主课。"
    )
else:
    reply = (
        f"已收到「{user_line}」{'（续接会话）' if resumed else ''}。\n\n"
        "### 核心结论\n"
        "- **界面与流式响应正常**：已通过端到端测试。\n"
        "- 建议训后及时补充 30 g 蛋白和 50 g 碳水。\n\n"
        "```swift\nlet status = \"ok\"\n```"
    )
    if any(k in user_line for k in ("补给", "蛋白", "碳水", "餐盘", "鸡胸")):
        reply += (
            "\n\n```personos-intake\n"
            '{"foods":[{"name":"鸡胸肉","portion":"150g","calories":248,"protein_g":30},{"name":"米饭","portion":"150g","calories":174,"carbs_g":50}],"items":[{"kind":"calories","amount":422,"label":"本餐热量"},{"kind":"protein","amount":30,"label":"鸡胸肉"},{"kind":"carbs","amount":50,"label":"米饭"}],"note":"E2E 识别"}\n'
            "```"
        )

mid = max(1, len(reply) // 2)
for chunk, st in ((reply[:mid], "ACTIVE"), (reply[mid:], "DONE")):
    step_obj = {
        "step_type": "agent_response",
        "state": st,
        "text_delta": chunk,
    }
    if st == "DONE":
        step_obj["usage"] = {"input_tokens": 820, "output_tokens": 160, "thinking_tokens": 240, "total_tokens": 980}
    print(
        json.dumps(
            {
                "event": "step_update",
                "step_update": step_obj,
            }
        ),
        flush=True,
    )
    time.sleep(0.25 if is_slow else 0.05)

print(
    json.dumps(
        {
            "event": "result",
            "result": {"conversation_id": conv_id, "status": "SUCCESS", "response": reply},
        }
    ),
    flush=True,
)
"""


def _write_exec(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IRUSR)
    return path


def main() -> int:
    tmp = tempfile.TemporaryDirectory(prefix="personos-ui-test-")
    tmp_root = Path(tmp.name)
    data_dir = tmp_root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    token = secrets.token_hex(32)
    tok_file = data_dir / ".mobile_token"
    tok_file.write_text(token + "\n", encoding="utf-8")
    os.chmod(tok_file, 0o600)

    fake_agy = _write_exec(tmp_root / "fake_agy.py", FAKE_AGY_SCRIPT)

    # Isolate all mutable hub data & feed data to tmp_root while keeping read-only domain snapshots from ROOT
    feed_data_dir = tmp_root / "feed_data"
    feed_data_dir.mkdir(parents=True, exist_ok=True)
    seed_feed = {
        "schema_version": 1,
        "generated_at": "2026-12-03T01:30:00+00:00",
        "as_of_date": "2026-12-03",
        "topics": [
            {"id": "ai_eng", "label": "知识分享"},
            {"id": "fitness", "label": "健身"},
        ],
        "sources": [
            {"id": "anthropic_eng", "name": "Anthropic Engineering", "topic": "ai_eng", "topic_label": "知识分享", "kind": "rss", "url": "https://raw.githubusercontent.com/Olshansk/rss-feeds/main/feeds/feed_anthropic_engineering.xml", "enabled": True, "builtin": True, "status": "ok", "count": 1, "error": ""},
            {"id": "poteto_en", "name": "土豆姐 (@poteto) · 英文分享与访谈", "topic": "ai_eng", "topic_label": "知识分享", "kind": "rss", "url": "https://news.google.com/rss", "enabled": True, "builtin": True, "status": "ok", "count": 1, "error": ""},
            {"id": "sbs", "name": "Stronger By Science", "topic": "fitness", "topic_label": "健身", "kind": "rss", "url": "https://www.strongerbyscience.com/feed/", "enabled": True, "builtin": True, "status": "ok", "count": 1, "error": ""},
            {"id": "yt_jeff_nippard", "name": "Jeff Nippard 力量课程", "topic": "fitness", "topic_label": "健身", "kind": "youtube_atom", "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UC68TLK0mAEzUyHx5x5k-S1Q", "enabled": True, "builtin": True, "status": "ok", "count": 1, "error": ""},
        ],
        "summary": {
            "total_fetched": 4,
            "visible_count": 4,
            "returned_count": 4,
            "saved_count": 0,
            "dismissed_count": 0,
            "sources_enabled": 4,
            "sources_ok": 4,
            "sources_failed": 0,
            "by_topic": {"ai_eng": 2, "fitness": 2},
        },
        "all_items": [
            {
                "id": "fd_e2e_1",
                "title": "Migrating Our Messages API to Rust",
                "url": "https://www.anthropic.com/engineering/messages-api-rust",
                "discussion_url": None,
                "summary": "How Anthropic redesigned high-throughput streaming gateways with predictable tail latency.",
                "source_id": "anthropic_eng",
                "source_name": "Anthropic Engineering",
                "topic": "ai_eng",
                "topic_label": "知识分享",
                "content_kind": "article",
                "published_at": "2026-12-03T00:10:00+00:00",
                "score": None,
                "comments": None,
                "matched_companies": [],
                "relevance_reasons": ["匹配 AI / 工程关注"],
                "relevance_score": 5.4,
                "age_hours": 1.3,
                "ai_prompt": "请精读这篇工程实践文章",
                "saved": False,
                "dismissed": False,
                "read": False,
            },
            {
                "id": "fd_e2e_2",
                "title": "Why AI Agents Are Turning Into Bots — Lauren Tan (@poteto)",
                "url": "https://example.com/poteto-agents-bots",
                "discussion_url": None,
                "summary": "Lauren Tan shares how high-trust verification loops and harnesses scale autonomous PR delivery.",
                "source_id": "poteto_en",
                "source_name": "土豆姐 (@poteto) · 英文分享与访谈",
                "topic": "ai_eng",
                "topic_label": "知识分享",
                "content_kind": "article",
                "published_at": "2026-12-02T14:00:00+00:00",
                "score": None,
                "comments": None,
                "matched_companies": [],
                "relevance_reasons": ["土豆姐 (@poteto) 分享"],
                "relevance_score": 6.2,
                "age_hours": 11.5,
                "ai_prompt": "请精读土豆姐这篇 AI Coding 分享",
                "saved": False,
                "dismissed": False,
                "read": False,
            },
            {
                "id": "fd_e2e_3",
                "title": "Science-Based Hypertrophy & Strength Block Guide",
                "url": "https://www.youtube.com/watch?v=abc123",
                "discussion_url": None,
                "summary": "Evidence-based weekly set volume and RPE autoregulation for squat, bench, and deadlift.",
                "source_id": "yt_jeff_nippard",
                "source_name": "Jeff Nippard 力量课程",
                "topic": "fitness",
                "topic_label": "健身",
                "content_kind": "video_course",
                "published_at": "2026-12-02T10:00:00+00:00",
                "score": None,
                "comments": None,
                "matched_companies": [],
                "relevance_reasons": ["新训练课程 / 视频", "匹配你的骑行/力量训练"],
                "relevance_score": 5.1,
                "age_hours": 15.5,
                "ai_prompt": "请提炼这期力量训练课程要点",
                "saved": False,
                "dismissed": False,
                "read": False,
            },
            {
                "id": "fd_e2e_4",
                "title": "Polarized Zone 2 + Hypertrophy Block: 8-Week Evidence Review",
                "url": "https://www.strongerbyscience.com/polarized-hypertrophy",
                "discussion_url": None,
                "summary": "How to schedule Zone 2 cycling rides alongside upper/lower hypertrophy sessions without interference.",
                "source_id": "sbs",
                "source_name": "Stronger By Science",
                "topic": "fitness",
                "topic_label": "健身",
                "content_kind": "article",
                "published_at": "2026-12-02T08:00:00+00:00",
                "score": None,
                "comments": None,
                "matched_companies": [],
                "relevance_reasons": ["匹配你的骑行/力量训练"],
                "relevance_score": 5.0,
                "age_hours": 17.5,
                "ai_prompt": "请提炼这篇训练方法论",
                "saved": False,
                "dismissed": False,
                "read": False,
            },
        ],
        "saved_items": [],
    }
    seed_feed["items"] = list(seed_feed["all_items"])
    seed_feed["highlights"] = list(seed_feed["all_items"])
    (feed_data_dir / "snapshot.json").write_text(json.dumps(seed_feed, ensure_ascii=False, indent=2), encoding="utf-8")

    # Isolate cashflow & accounts data to tmp_root (synthetic bills + subscriptions + accounts; never pollutes real data/)
    cashflow_data_dir = tmp_root / "cashflow_data"
    cashflow_data_dir.mkdir(parents=True, exist_ok=True)
    routines_data_dir = tmp_root / "routines_data"
    routines_data_dir.mkdir(parents=True, exist_ok=True)
    today_d = date.today()
    cur_ym = today_d.strftime("%Y-%m")
    prev_m1 = (today_d.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    prev_m2 = (today_d.replace(day=1) - timedelta(days=35)).strftime("%Y-%m")
    seed_rt_events = [
        {"id": "e2e_cf_1", "date": f"{cur_ym}-02", "merchant": "星巴克咖啡", "amount": 42.0, "currency": "CNY", "direction": "expense", "source": "e2e_seed"},
        {"id": "e2e_cf_2", "date": f"{cur_ym}-03", "merchant": "盒马鲜生", "amount": 386.5, "currency": "CNY", "direction": "expense", "source": "e2e_seed"},
        {"id": "e2e_cf_3", "date": f"{cur_ym}-04", "merchant": "滴滴出行", "amount": 128.0, "currency": "CNY", "direction": "expense", "source": "e2e_seed"},
        {"id": "e2e_cf_4", "date": f"{cur_ym}-05", "merchant": "迪卡侬运动超市", "amount": 640.0, "currency": "CNY", "direction": "expense", "source": "e2e_seed"},
        {"id": "e2e_cf_5", "date": f"{cur_ym}-06", "merchant": "Anthropic Claude", "amount": 145.0, "currency": "CNY", "direction": "expense", "source": "e2e_seed"},
        {"id": "e2e_cf_6", "date": f"{prev_m1}-10", "merchant": "盒马鲜生", "amount": 1820.0, "currency": "CNY", "direction": "expense", "source": "e2e_seed"},
        {"id": "e2e_cf_7", "date": f"{prev_m1}-14", "merchant": "京东商城", "amount": 2150.0, "currency": "CNY", "direction": "expense", "source": "e2e_seed"},
        {"id": "e2e_cf_8", "date": f"{prev_m1}-18", "merchant": "滴滴出行", "amount": 420.0, "currency": "CNY", "direction": "expense", "source": "e2e_seed"},
        {"id": "e2e_cf_9", "date": f"{prev_m2}-11", "merchant": "盒马鲜生", "amount": 1650.0, "currency": "CNY", "direction": "expense", "source": "e2e_seed"},
        {"id": "e2e_cf_10", "date": f"{prev_m2}-19", "merchant": "亚马逊云服务", "amount": 860.0, "currency": "CNY", "direction": "expense", "source": "e2e_seed"},
        {"id": "e2e_cf_11", "date": f"{prev_m1}-25", "merchant": "招商银行 · 代发工资", "amount": 32000.0, "currency": "CNY", "direction": "transfer_in", "transfer_kind": "inflow", "source": "e2e_seed"},
        {"id": "e2e_cf_12", "date": f"{cur_ym}-01", "merchant": "招行信用卡自动还款", "amount": 4390.0, "currency": "CNY", "direction": "repayment", "transfer_kind": "internal", "source": "e2e_seed"},
    ]
    (cashflow_data_dir / "realtime--e2e.jsonl").write_text(
        "\n".join(json.dumps(ev, ensure_ascii=False) for ev in seed_rt_events) + "\n",
        encoding="utf-8",
    )
    cf_engine = ROOT / "domains" / "cashflow" / "core" / "engine.py"
    cf_env = {**os.environ, "PERSONOS_CASHFLOW_DATA_DIR": str(cashflow_data_dir)}
    seed_accounts = [
        {"account_id": "cmb_debit", "name": "招行储蓄卡", "type": "debit", "institution": "招商银行", "balance_cny": 58000, "as_of": today_d.isoformat(), "source": "e2e_seed"},
        {"account_id": "yuebao", "name": "余额宝", "type": "mmf", "institution": "支付宝", "balance_cny": 42000, "as_of": today_d.isoformat(), "source": "e2e_seed"},
        {"account_id": "cmb_credit", "name": "招行信用卡", "type": "credit", "institution": "招商银行", "balance_cny": 6800, "as_of": today_d.isoformat(), "source": "e2e_seed"},
        {"account_id": "housing_fund", "name": "住房公积金", "type": "housing_fund", "institution": "公积金中心", "balance_cny": 85000, "as_of": today_d.isoformat(), "source": "e2e_seed"},
    ]
    if cf_engine.exists():
        for idx, acc in enumerate(seed_accounts):
            args = [sys.executable, str(cf_engine), "--upsert-account"]
            if idx < len(seed_accounts) - 1:
                args.append("--no-rebuild")
            subprocess.run(
                args,
                cwd=str(cf_engine.parent.parent),
                env=cf_env,
                input=json.dumps(acc, ensure_ascii=False),
                text=True,
                capture_output=True,
                check=False,
            )

    os.environ["PERSONOS_HERDR_DISABLE"] = "1"
    os.environ["PERSONOS_DISABLE_BG_SCHEDULER"] = "1"
    os.environ["PERSONOS_DISABLE_NOTIFICATIONS"] = "1"
    os.environ["PERSONOS_FEED_DATA_DIR"] = str(feed_data_dir)
    os.environ["PERSONOS_CASHFLOW_DATA_DIR"] = str(cashflow_data_dir)
    os.environ["PERSONOS_ROUTINES_DATA_DIR"] = str(routines_data_dir)
    aggregate.DATA_DIR = data_dir
    server.FEED_DATA_DIR = feed_data_dir
    server.CASHFLOW_DATA_DIR = cashflow_data_dir
    server.ROUTINES_DATA_DIR = routines_data_dir
    # Seed an isolated weekly_training_plan draft so Web/iOS UI E2E exercises in-app plan confirmation without touching real data
    from datetime import datetime, timezone as _tz
    from routines import store as _rstore
    _seed_now = datetime.now(_tz.utc).isoformat()
    _rstore.persist_run(
        "weekly_training_plan",
        {
            "status": "ok",
            "trigger": "scheduled",
            "slot_key": "2026-12-06",
            "started_at": _seed_now,
            "finished_at": _seed_now,
            "title": "下周联合训练计划（12-07–12-13 · W32/力量W8）",
            "grade": "strong",
            "grade_label": "减量 + CP20 复测周",
            "summary": "目标 W32 / 力量第 8 周（12-07起）· 定调「减量 + CP20 复测周」· 训记模版已一致",
            "awaiting_confirmation": True,
            "period": {"start": "2026-12-07", "end": "2026-12-13", "cycling_week": 32},
            "confirmation": {
                "kind": "weekly_training_plan",
                "proposal_status": "no_change",
                "has_xunji_changes": False,
                "xunji_changes": [],
                "blockers": [],
            },
            "coach_prompt": "请帮我审阅下周 W32 / 力量第 8 周减量与 CP20 复测课表草稿。",
        },
        "# 下周联合训练计划草稿 · W32 / 力量第 8 周\n\n> **开周定调**：减量 + CP20 复测周\n\n- 周一：暂停垫高硬拉 90kg 2×3\n- 周二：杠铃卧推 65kg 2×4 + 减量 Seiler 2×8min\n- 周六：CP20 复测（ERG 关，18m 热身）\n",
        runs_dir=routines_data_dir / "runs",
    )
    # Seed one isolated custom AI scheduled task so Web/iOS UI screenshots exercise both built-in and AI tasks
    (data_dir / "agent_routines.json").write_text(
        json.dumps(
            {
                "updated_at": "2026-12-04T09:00:00+08:00",
                "tasks": [
                    {
                        "id": "agent_e2e_morning",
                        "name": "工作日晨间训练与账单速览",
                        "description": "汇总昨晚恢复状态、今日课表和昨日招行账单异常 → 只在发现异常或需调整课表时提醒。",
                        "goal": "汇总昨晚恢复状态、今日课表和昨日招行账单异常 → 只在发现异常或需调整课表时提醒。",
                        "prompt": "帮我检查昨晚恢复状态、今日训练安排和昨日异常扣款，仅在有需要调整的事项时给出简明建议。",
                        "domain": "agent",
                        "kind": "agent_prompt",
                        "executor": "ai",
                        "executor_label": "本机 AI",
                        "push_mode": "asked",
                        "enabled": True,
                        "schedule": {"kind": "weekdays", "type": "weekdays", "hour": 8, "minute": 30, "time": "08:30", "catch_up_hours": 6},
                        "schedule_label": "工作日 08:30",
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    server.LAN_MODE = True
    harness._PROBE_CACHE.clear()
    harness._MODELS_CACHE.clear()

    saved, err = harness.save_config(
        {
            "default_harness": "agy",
            "permission_mode": "workspace_write",
            "harnesses": {
                "agy": {"enabled": True, "binary": str(fake_agy), "model": "gemini-4-neon-xhigh", "effort": ""},
                "claude": {"enabled": True, "binary": str(fake_agy), "model": "sonnet", "effort": ""},
                "codex": {"enabled": True, "binary": str(fake_agy), "model": "gpt-6-astra", "effort": ""},
            },
        }
    )
    if err or saved is None:
        print(json.dumps({"error": err or "failed_to_init_test_hub"}), file=sys.stderr, flush=True)
        return 1

    # Pre-warm probe & models cache synchronously before announcing readiness
    harness.build_config_payload(force_probe=True)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.PersonOSHandler)
    port = httpd.server_address[1]
    server.ACTIVE_PORT = port
    os.environ["PERSONOS_HUB_PORT"] = str(port)
    os.environ["PERSONOS_HUB_URL"] = f"http://127.0.0.1:{port}"

    def _shutdown(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    ready = {"url": f"http://127.0.0.1:{port}", "port": port, "token": token, "data_dir": str(data_dir)}
    print(json.dumps(ready), flush=True)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        tmp.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
