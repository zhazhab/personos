#!/usr/bin/env python3
"""Unit & integration tests for Single Main Session, Daily Archival, Epoch Compaction & Intent-Aware Prompt Engine."""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
HUB_DIR = ROOT / "hub"
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

import aggregate  # noqa: E402
import context_engine  # noqa: E402
import harness  # noqa: E402
import memory  # noqa: E402
import server  # noqa: E402


FAKE_EPOCH_AGY = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if "--version" in args:
    print("2.0.0-epoch-test")
    sys.exit(0)
if args and args[0] == "models":
    print("gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)")
    sys.exit(0)
if "--input-format" in args:
    sys.exit(0)

prompt = args[-1] if args else ""
resumed = "--conversation" in args
conv_arg = args[args.index("--conversation") + 1] if resumed else ""
log_path = os.environ.get("TEST_AGY_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"resumed": resumed, "conv_arg": conv_arg, "prompt": prompt}, ensure_ascii=False) + "\n")

user_line = prompt.splitlines()[-1].strip() if prompt else ""
conv_id = conv_arg or f"conv_epoch_{abs(hash(user_line)) % 10000}"
reply = f"{'续接' if resumed else '新窗'}:{user_line}"
print(json.dumps({"event": "init", "conversation_id": conv_id}), flush=True)
print(
    json.dumps(
        {
            "event": "step_update",
            "step_update": {
                "step_type": "agent_response",
                "state": "DONE",
                "text_delta": reply,
                "usage": {"input_tokens": 1200, "output_tokens": 180, "total_tokens": 1380},
            },
        }
    ),
    flush=True,
)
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


class ContextEngineTests(unittest.TestCase):
    def test_resolve_thread_id_and_slim_system_prompt(self) -> None:
        self.assertEqual(harness.resolve_thread_id(None), "chat_main")
        self.assertEqual(harness.resolve_thread_id(""), "chat_main")
        self.assertEqual(harness.resolve_thread_id("main"), "chat_main")
        self.assertEqual(harness.resolve_thread_id("MAIN"), "chat_main")
        self.assertEqual(harness.resolve_thread_id("chat_legacy_abc"), "chat_legacy_abc")

        sys_prompt = harness.build_system_instructions("workspace_write")
        self.assertLess(len(sys_prompt), 1200)
        self.assertIn("PersonOS", sys_prompt)
        # Heavy domain-specific JSON schemas must NOT be unconditionally stuffed into Layer 1
        self.assertNotIn("personos-intake", sys_prompt)
        self.assertNotIn("personos-decision", sys_prompt)
        self.assertIn("主会话只负责即时问答", sys_prompt)

    def test_detect_turn_intents_and_on_demand_guidance(self) -> None:
        # Casual chat -> zero intents & zero turn-guidance protocol
        self.assertEqual(context_engine.classify_turn_intents("今天天气不错，随便聊聊"), [])
        self.assertEqual(context_engine.build_turn_guidance_block([]), "")

        # Every supported domain intent triggers deterministically
        self.assertIn("diet", context_engine.classify_turn_intents("刚吃了200g鸡胸肉和米饭，帮我记一下"))
        self.assertIn("decision", context_engine.classify_turn_intents("我决定把训练周期调成四周，记入决策"))
        self.assertIn("subagent", context_engine.classify_turn_intents("帮我派后台子任务深度调研近四周数据"))
        self.assertIn("investing", context_engine.classify_turn_intents("帮我复核一下台积电的生意卡护城河"))
        self.assertIn("cashflow", context_engine.classify_turn_intents("本月招行信用卡账单和订阅扣款怎么样"))
        self.assertIn("body", context_engine.classify_turn_intents("今天 HRV 和睡眠怎么样，骑行课表能上强度吗"))
        self.assertIn("feed", context_engine.classify_turn_intents("帮我精读今天精选动态里的 SEC 公告"))

        # Image upload automatically mounts diet intent
        self.assertIn("diet", context_engine.classify_turn_intents("帮我看看", has_images=True))

        # Turn guidance injects matching schemas only on demand
        diet_guidance = context_engine.build_turn_guidance_block(["diet"])
        self.assertIn("personos-intake", diet_guidance)
        self.assertNotIn("personos-decision", diet_guidance)

        dec_guidance = context_engine.build_turn_guidance_block(["decision"])
        self.assertIn("personos-decision", dec_guidance)
        self.assertNotIn("personos-intake", dec_guidance)

    def test_epoch_rollover_all_triggers_and_day_boundary(self) -> None:
        tz = timezone(timedelta(hours=8))
        # local_day_key helper still preserves 04:00 logical day boundary for daily utilities
        before_cut = datetime(2026, 12, 3, 3, 59, tzinfo=tz)
        after_cut = datetime(2026, 12, 3, 4, 0, tzinfo=tz)
        self.assertEqual(context_engine.local_day_key(before_cut), "2026-12-02")
        self.assertEqual(context_engine.local_day_key(after_cut), "2026-12-03")

        # 1. Cross-day (even across 04:00 boundary) MUST NOT force rollover anymore
        thr_day = {
            "messages": [{"id": "m1"}, {"id": "m2"}],
            "context_state": {
                "epoch": 1,
                "epoch_turns": 1,
                "last_turn_day_key": "2026-12-02",
                "last_turn_at": before_cut.isoformat(),
            },
        }
        self.assertEqual(
            context_engine.evaluate_epoch_rollover(thr_day, has_resume_session=True, now_dt=after_cut),
            (False, ""),
        )
        self.assertEqual(
            context_engine.evaluate_epoch_rollover(thr_day, has_resume_session=True, now_dt=datetime(2026, 12, 4, 10, 0, tzinfo=tz)),
            (False, ""),
        )

        # 2. Short idle gaps (8h, 24h, 6d 23h) MUST NOT trigger; >= 7 days DOES trigger idle_gap
        t0 = datetime(2026, 12, 3, 8, 0, tzinfo=tz)
        thr_idle = {
            "messages": [{"id": "m1"}, {"id": "m2"}],
            "context_state": {
                "epoch": 1,
                "epoch_turns": 3,
                "last_turn_day_key": "2026-12-03",
                "last_turn_at": t0.isoformat(),
            },
        }
        self.assertEqual(
            context_engine.evaluate_epoch_rollover(thr_idle, has_resume_session=True, now_dt=t0 + timedelta(hours=8, minutes=30)),
            (False, ""),
        )
        self.assertEqual(
            context_engine.evaluate_epoch_rollover(thr_idle, has_resume_session=True, now_dt=t0 + timedelta(days=6, hours=23)),
            (False, ""),
        )
        self.assertEqual(
            context_engine.evaluate_epoch_rollover(thr_idle, has_resume_session=True, now_dt=t0 + timedelta(days=7)),
            (True, "idle_gap"),
        )

        # 3. Default 400k limit & 75% watermark (300k): 55% (220k) and 299,999 do NOT trigger; 300k DOES trigger
        self.assertEqual(context_engine.DEFAULT_CONTEXT_LIMIT, 400_000)
        self.assertEqual(context_engine.WATERMARK_RATIO, 0.75)
        now_same = datetime(2026, 12, 3, 10, 15, tzinfo=tz)
        thr_tok_low = {
            "messages": [{"id": "m1"}, {"id": "m2"}],
            "context_state": {
                "epoch": 1,
                "epoch_turns": 5,
                "epoch_input_tokens": 220_000,
                "context_limit": 400_000,
                "last_turn_at": datetime(2026, 12, 3, 10, 0, tzinfo=tz).isoformat(),
            },
        }
        self.assertEqual(
            context_engine.evaluate_epoch_rollover(thr_tok_low, has_resume_session=True, now_dt=now_same),
            (False, ""),
        )
        thr_tok_near = {
            **thr_tok_low,
            "context_state": {**thr_tok_low["context_state"], "epoch_input_tokens": 299_999},
        }
        self.assertEqual(
            context_engine.evaluate_epoch_rollover(thr_tok_near, has_resume_session=True, now_dt=now_same),
            (False, ""),
        )
        thr_tok_hit = {
            **thr_tok_low,
            "context_state": {**thr_tok_low["context_state"], "epoch_input_tokens": 300_000},
        }
        self.assertEqual(
            context_engine.evaluate_epoch_rollover(thr_tok_hit, has_resume_session=True, now_dt=now_same),
            (True, "token_watermark"),
        )
        # Configurable context_limit override (e.g. 500k -> 300k is 60% < 75%; 200k -> 150k triggers)
        self.assertEqual(
            context_engine.evaluate_epoch_rollover(
                thr_tok_hit, has_resume_session=True, now_dt=now_same, context_limit_override=500_000,
            ),
            (False, ""),
        )
        self.assertEqual(
            context_engine.evaluate_epoch_rollover(
                thr_tok_low, has_resume_session=True, now_dt=now_same, context_limit_override=280_000,
            ),
            (True, "token_watermark"),
        )
        # Smaller-window Codex model (272k -> 75% = 204k) triggers at 220k; env override overrides all
        self.assertEqual(context_engine.estimate_context_limit("codex", "gpt-6-astra"), 272_000)
        self.assertEqual(
            context_engine.evaluate_epoch_rollover(
                thr_tok_low, has_resume_session=True, harness_id="codex", model="gpt-6-astra", now_dt=now_same,
            ),
            (True, "token_watermark"),
        )
        with mock.patch.dict(os.environ, {"PERSONOS_CONTEXT_LIMIT": "600000"}):
            self.assertEqual(context_engine.estimate_context_limit("agy", "gemini-4-neon-xhigh"), 600_000)

        # 4. Turn limit relaxed from 28 to 100: 28 & 99 do NOT trigger; 100 DOES trigger
        self.assertEqual(context_engine.MAX_EPOCH_TURNS, 100)
        for turns_ok in (28, 99):
            thr_t = {
                "messages": [{"id": "m1"}, {"id": "m2"}],
                "context_state": {"epoch": 1, "epoch_turns": turns_ok, "last_turn_at": datetime(2026, 12, 3, 10, 0, tzinfo=tz).isoformat()},
            }
            self.assertEqual(context_engine.evaluate_epoch_rollover(thr_t, has_resume_session=True, now_dt=now_same), (False, ""))
        thr_turns_hit = {
            "messages": [{"id": "m1"}, {"id": "m2"}],
            "context_state": {"epoch": 1, "epoch_turns": 100, "last_turn_at": datetime(2026, 12, 3, 10, 0, tzinfo=tz).isoformat()},
        }
        self.assertEqual(context_engine.evaluate_epoch_rollover(thr_turns_hit, has_resume_session=True, now_dt=now_same), (True, "turn_limit"))

        # 5. Character volume limit relaxed from 160k to 600k: 160k & 599,999 do NOT trigger; 600k DOES trigger
        self.assertEqual(context_engine.MAX_EPOCH_CHARS, 600_000)
        for chars_ok in (160_000, 599_999):
            thr_c = {
                "messages": [{"id": "m1"}, {"id": "m2"}],
                "context_state": {"epoch": 1, "epoch_turns": 6, "epoch_chars_estimate": chars_ok, "last_turn_at": datetime(2026, 12, 3, 10, 0, tzinfo=tz).isoformat()},
            }
            self.assertEqual(context_engine.evaluate_epoch_rollover(thr_c, has_resume_session=True, now_dt=now_same), (False, ""))
        thr_chars_hit = {
            "messages": [{"id": "m1"}, {"id": "m2"}],
            "context_state": {"epoch": 1, "epoch_turns": 6, "epoch_chars_estimate": 600_000, "last_turn_at": datetime(2026, 12, 3, 10, 0, tzinfo=tz).isoformat()},
        }
        self.assertEqual(context_engine.evaluate_epoch_rollover(thr_chars_hit, has_resume_session=True, now_dt=now_same), (True, "char_limit"))

        # Legacy v1 200k limit on disk is seamlessly lifted in public_context_meta
        meta_lifted = context_engine.public_context_meta({
            "harness": "agy",
            "model": "gemini-4-neon-xhigh",
            "context_state": {"epoch": 1, "context_limit": 200_000, "epoch_input_tokens": 100_000},
        })
        self.assertEqual(meta_lifted["context_limit"], 400_000)
        self.assertEqual(meta_lifted["watermark_pct"], 75)
        self.assertEqual(meta_lifted["usage_pct"], 25.0)
        self.assertEqual(meta_lifted["in_place_compactions"], 0)
        self.assertEqual(meta_lifted["max_in_place_compactions"], 3)

        # No resume session -> never triggers proactive rollover
        self.assertEqual(
            context_engine.evaluate_epoch_rollover(thr_tok_hit, has_resume_session=False, now_dt=t0 + timedelta(days=10)),
            (False, ""),
        )

    def test_sanitized_rolling_summary_drops_sensitive_details(self) -> None:
        msgs = [
            {
                "id": "m_1",
                "role": "user",
                "content": "我目前持有 1500 股，成本 ¥382,400，卡号 6225880123456789",
                "created_at": "2026-12-02T10:00:00+08:00",
            },
            {
                "id": "m_2",
                "role": "assistant",
                "content": "已了解你的仓位情况，建议按季度复核生意卡。",
                "created_at": "2026-12-02T10:01:00+08:00",
            },
            {
                "id": "m_3",
                "role": "user",
                "content": "本周骑行保持两次阈值和一次长耐力，睡眠稳定在 7.5 小时",
                "created_at": "2026-12-02T11:00:00+08:00",
            },
            {
                "id": "m_4",
                "role": "assistant",
                "content": "恢复节奏很好，周四可以按计划安排力量训练。",
                "created_at": "2026-12-02T11:01:00+08:00",
            },
        ]
        summary, up_to, count = context_engine.build_deterministic_rolling_summary(
            "", msgs, keep_tail_messages=0
        )
        self.assertEqual(count, 4)
        self.assertEqual(up_to, "m_4")
        self.assertIn("骑行", summary)
        self.assertNotIn("382,400", summary)
        self.assertNotIn("1500 股", summary)
        self.assertNotIn("6225880123456789", summary)
        self.assertLessEqual(len(summary), context_engine.ROLLING_SUMMARY_MAX_CHARS)

    def test_energy_debounce_and_memory_delta_in_preamble(self) -> None:
        def _snap(burn: int, intake: int) -> dict:
            return {
                "generated_at": "2026-12-03T10:00:00+08:00",
                "body": {
                    "available": True,
                    "energy_today": {
                        "total_burn_kcal": burn,
                        "intake_kcal": intake,
                        "remaining_kcal": burn - intake,
                        "active_kcal": 420,
                        "basal_kcal": burn - 420,
                    },
                    "intake_today": {"protein_g": 60, "protein_goal_g": 140, "carbs_g": 120, "carbs_goal_g": 240, "calories_kcal": intake},
                },
            }

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(aggregate, "DATA_DIR", data_dir):
                # Turn 1: full baseline
                meta1: dict = {}
                pre1 = harness.build_context_preamble(
                    _snap(2100, 1200),
                    permission_mode="workspace_write",
                    include_system_rules=False,
                    compact=False,
                    turn_intents=[],
                    out_meta=meta1,
                )
                facts1 = meta1["effective_facts"]
                self.assertIn("今日热量收支", pre1)
                self.assertNotIn('kind="turn-guidance"', pre1)
                self.assertEqual(meta1["next_energy_nums"], (2100, 1200))

                # Turn 2: +90 kcal basal tick (<150), intake unchanged -> energy delta suppressed!
                meta2: dict = {}
                pre2 = harness.build_context_preamble(
                    _snap(2190, 1200),
                    permission_mode="workspace_write",
                    include_system_rules=False,
                    compact=True,
                    previous_facts=facts1,
                    previous_memory_sig=meta1["next_memory_sig"],
                    prev_energy_nums=meta1["next_energy_nums"],
                    turn_intents=[],
                    out_meta=meta2,
                )
                facts2 = meta2["effective_facts"]
                self.assertNotIn("今日热量收支", pre2)
                self.assertNotIn('kind="turn-guidance"', pre2)
                # Cumulative baseline stays pinned at 2100 until threshold crossed
                self.assertEqual(meta2["next_energy_nums"], (2100, 1200))

                # Turn 3: cumulative +160 kcal (>=150) -> energy delta emitted!
                meta3: dict = {}
                pre3 = harness.build_context_preamble(
                    _snap(2260, 1200),
                    permission_mode="workspace_write",
                    include_system_rules=False,
                    compact=True,
                    previous_facts=facts2,
                    previous_memory_sig=meta2["next_memory_sig"],
                    prev_energy_nums=meta2["next_energy_nums"],
                    turn_intents=[],
                    out_meta=meta3,
                )
                facts3 = meta3["effective_facts"]
                self.assertIn("今日热量收支（已更新）", pre3)
                self.assertIn("2260", pre3)
                self.assertEqual(meta3["next_energy_nums"], (2260, 1200))

                # Turn 4: small +5 kcal burn, BUT intake changed -> emitted immediately + diet guidance mounted!
                meta4: dict = {}
                pre4 = harness.build_context_preamble(
                    _snap(2265, 1650),
                    permission_mode="workspace_write",
                    include_system_rules=False,
                    compact=True,
                    previous_facts=facts3,
                    previous_memory_sig=meta3["next_memory_sig"],
                    prev_energy_nums=meta3["next_energy_nums"],
                    turn_intents=["diet"],
                    out_meta=meta4,
                )
                facts4 = meta4["effective_facts"]
                self.assertIn("今日热量收支（已更新）", pre4)
                self.assertIn("1650", pre4)
                self.assertIn('kind="turn-guidance"', pre4)
                self.assertIn("personos-intake", pre4)

                # Turn 5: mid-epoch preferences.md change -> emits updated memory-and-decisions delta
                pref_path = memory.preferences_path()
                pref_path.parent.mkdir(parents=True, exist_ok=True)
                pref_path.write_text("- 回答尽量先给结论，不要废话。\n", encoding="utf-8")
                meta5: dict = {}
                pre5 = harness.build_context_preamble(
                    _snap(2265, 1650),
                    permission_mode="workspace_write",
                    include_system_rules=False,
                    compact=True,
                    previous_facts=facts4,
                    previous_memory_sig=meta4["next_memory_sig"],
                    prev_energy_nums=meta4["next_energy_nums"],
                    turn_intents=[],
                    out_meta=meta5,
                )
                self.assertIn('kind="memory-and-decisions" updated="true"', pre5)
                self.assertIn("回答尽量先给结论", pre5)
                self.assertNotEqual(meta5["next_memory_sig"], meta4["next_memory_sig"])

    def test_lossless_daily_archival_pagination_and_memory_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(aggregate, "DATA_DIR", data_dir):
                # Build 175 messages spanning 2 days (> 160 hot cap -> 15 archived)
                base_dt = datetime(2026, 12, 1, 9, 0, tzinfo=timezone(timedelta(hours=8)))
                msgs = []
                for idx in range(175):
                    ts = (base_dt + timedelta(hours=24 if idx >= 10 else 0, minutes=idx)).isoformat()
                    role = "user" if idx % 2 == 0 else "assistant"
                    msgs.append(
                        {
                            "id": f"m_{idx:03d}",
                            "role": role,
                            "content": f"历史消息内容_{idx:03d}：保持简短直接风格" if role == "user" else f"回复_{idx:03d}",
                            "created_at": ts,
                        }
                    )
                thread = {
                    "id": harness.MAIN_THREAD_ID,
                    "title": harness.MAIN_THREAD_TITLE,
                    "harness": "agy",
                    "model": "",
                    "effort": "",
                    "permission_mode": "workspace_write",
                    "created_at": msgs[0]["created_at"],
                    "updated_at": msgs[-1]["created_at"],
                    "harness_sessions": {},
                    "messages": msgs,
                }
                harness._save_thread(thread)

                loaded = harness.load_main_thread()
                self.assertEqual(len(loaded["messages"]), context_engine.MAX_HOT_MESSAGES)
                self.assertEqual(loaded["messages"][0]["id"], "m_015")
                self.assertEqual(loaded["archived_count"], 15)
                self.assertTrue(loaded["has_archive"])

                # Verify daily archive files exist with 0600 permissions & idempotent re-archiving
                adir = harness.chats_dir() / "archive" / harness.MAIN_THREAD_ID
                day1 = adir / "2026-12-01.jsonl"
                day2 = adir / "2026-12-02.jsonl"
                self.assertTrue(day1.exists())
                self.assertTrue(day2.exists())
                self.assertEqual(stat.S_IMODE(day1.stat().st_mode), 0o600)
                dup_added = context_engine.archive_overflow_messages(harness.chats_dir(), harness.MAIN_THREAD_ID, msgs[:15])
                self.assertEqual(dup_added, 0)

                # Paginate archives backwards
                p1, err1 = harness.load_thread_archive(harness.MAIN_THREAD_ID, limit=10)
                self.assertIsNone(err1)
                self.assertIsNotNone(p1)
                self.assertEqual(len(p1["messages"]), 10)
                self.assertEqual(p1["messages"][0]["id"], "m_005")
                self.assertEqual(p1["messages"][-1]["id"], "m_014")
                self.assertTrue(p1["has_more"])
                self.assertEqual(p1["total_archived"], 15)

                p2, err2 = harness.load_thread_archive(
                    harness.MAIN_THREAD_ID, before_id=p1["next_before_id"], limit=10
                )
                self.assertIsNone(err2)
                self.assertIsNotNone(p2)
                self.assertEqual(len(p2["messages"]), 5)
                self.assertEqual(p2["messages"][0]["id"], "m_000")
                self.assertEqual(p2["messages"][-1]["id"], "m_004")
                self.assertFalse(p2["has_more"])

                # Verify memory.collect_recent_user_evidence scans BOTH archived & hot user messages (paginated oldest-first)
                ev_page1 = memory.collect_recent_user_evidence(limit=80)
                ev_keys1 = {item["cursor_key"] for item in ev_page1}
                self.assertIn(f"{harness.MAIN_THREAD_ID}:m_000", ev_keys1)  # archived user message!
                self.assertIn(f"{harness.MAIN_THREAD_ID}:m_004", ev_keys1)  # archived user message!
                self.assertIn(f"{harness.MAIN_THREAD_ID}:m_016", ev_keys1)  # hot user message right after archive seam!
                last_ev = ev_page1[-1]
                ev_page2 = memory.collect_recent_user_evidence(
                    since_iso=last_ev["created_at"], since_key=last_ev["cursor_key"], limit=80
                )
                ev_keys2 = {item["cursor_key"] for item in ev_page2}
                self.assertIn(f"{harness.MAIN_THREAD_ID}:m_174", ev_keys2)  # newest hot user message!

    def test_http_main_archive_compact_epoch_rollover_and_active_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            data_dir = tmp_path / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            fake_agy = _write_exec(tmp_path / "fake_agy.py", FAKE_EPOCH_AGY)
            log_file = tmp_path / "agy_calls.jsonl"
            tok = "c" * 64
            tok_file = data_dir / ".mobile_token"
            tok_file.write_text(tok + "\n", encoding="utf-8")
            os.chmod(tok_file, 0o600)

            released_threads: list[str] = []
            flushed_calls: list[bool] = []

            with (
                mock.patch.object(aggregate, "DATA_DIR", data_dir),
                mock.patch.object(server, "LAN_MODE", True),
                mock.patch.dict(os.environ, {"TEST_AGY_LOG": str(log_file), "PERSONOS_HERDR_DISABLE": "1"}),
                mock.patch.object(harness, "prewarm_default_harness", lambda: None),
                mock.patch.object(harness, "_release_warm_for_thread", side_effect=lambda tid: released_threads.append(tid)),
                mock.patch.object(context_engine, "trigger_pre_compaction_memory_flush", side_effect=lambda evicted: flushed_calls.append(True)),
                mock.patch.object(
                    harness,
                    "invoke_compaction_ai_summarizer",
                    return_value=(
                        "### 推进中事项\n- 持续跟进今日训练与补给计划\n\n"
                        "### 已拍板结论\n- 已记录鸡胸肉与米饭补给\n\n"
                        "### 用户偏好与约束\n- 回答简洁直给\n"
                    ),
                ),
            ):
                harness._reset_standby_warm()
                harness._PROBE_CACHE.clear()
                harness._MODELS_CACHE.clear()
                harness.save_config(
                    {
                        "default_harness": "agy",
                        "permission_mode": "workspace_write",
                        "harnesses": {
                            "agy": {"enabled": True, "binary": str(fake_agy), "model": "gemini-4-neon-xhigh"},
                        },
                    }
                )

                # Seed a legacy thread to verify read-only compatibility
                legacy_thr = {
                    "id": "chat_legacy_old",
                    "title": "旧多会话记录",
                    "harness": "agy",
                    "model": "",
                    "effort": "",
                    "permission_mode": "workspace_write",
                    "created_at": "2026-11-20T10:00:00+08:00",
                    "updated_at": "2026-11-20T10:05:00+08:00",
                    "harness_sessions": {},
                    "messages": [
                        {"id": "lm_1", "role": "user", "content": "旧问题", "created_at": "2026-11-20T10:00:00+08:00"},
                        {"id": "lm_2", "role": "assistant", "content": "旧回复", "created_at": "2026-11-20T10:01:00+08:00"},
                    ],
                }
                harness._save_thread(legacy_thr)

                httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.PersonOSHandler)
                port = httpd.server_address[1]
                t = threading.Thread(target=httpd.serve_forever, daemon=True)
                t.start()
                headers = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}
                try:
                    def _get(path: str) -> dict:
                        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Authorization": f"Bearer {tok}"})
                        with urllib.request.urlopen(req) as resp:
                            return json.loads(resp.read().decode("utf-8"))

                    def _post(path: str, payload: dict) -> dict:
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{port}{path}",
                            data=json.dumps(payload).encode("utf-8"),
                            headers=headers,
                            method="POST",
                        )
                        with urllib.request.urlopen(req) as resp:
                            return json.loads(resp.read().decode("utf-8"))

                    # 1. GET /api/v1/agent/main initializes canonical chat_main
                    main_init = _get("/api/v1/agent/main")
                    self.assertEqual(main_init["id"], "chat_main")
                    self.assertTrue(main_init["is_main"])
                    self.assertEqual(main_init["context_meta"]["epoch"], 1)

                    # 2. Chat with empty thread_id -> routes to chat_main
                    c1 = _post("/api/v1/agent/chat", {"prompt": "今天状态不错，简单聊聊", "stream": False})
                    self.assertTrue(c1["ok"])
                    self.assertEqual(c1["thread_id"], "chat_main")
                    self.assertFalse(c1["resumed"])
                    self.assertEqual(c1["context_meta"]["epoch"], 1)
                    self.assertEqual(c1["context_meta"]["epoch_turns"], 1)

                    # 3. Chat with thread_id="main" -> resumes chat_main!
                    c2 = _post("/api/v1/agent/chat", {"thread_id": "main", "prompt": "刚吃了鸡胸肉和米饭帮我记一下", "stream": False})
                    self.assertTrue(c2["ok"])
                    self.assertEqual(c2["thread_id"], "chat_main")
                    self.assertTrue(c2["resumed"])
                    self.assertIn("diet", c2["context_meta"]["last_injected_intents"])

                    # 4. Legacy thread still readable untouched
                    leg = _get("/api/v1/agent/thread?id=chat_legacy_old")
                    self.assertEqual(leg["id"], "chat_legacy_old")
                    self.assertEqual(len(leg["messages"]), 2)

                    # 5. Active run guard on /api/v1/agent/compact -> HTTP 409
                    fake_rs = harness.RunSession(run_id="run_busy_test", thread_id="chat_main")
                    with harness._RUNS_LOCK:
                        harness._RUN_SESSIONS["run_busy_test"] = fake_rs
                        harness._THREAD_ACTIVE_RUN["chat_main"] = "run_busy_test"
                    try:
                        with self.assertRaises(urllib.error.HTTPError) as ctx:
                            _post("/api/v1/agent/compact", {"thread_id": "main", "force": True})
                        self.assertEqual(ctx.exception.code, 409)
                        ctx.exception.close()
                    finally:
                        with harness._RUNS_LOCK:
                            harness._THREAD_ACTIVE_RUN.pop("chat_main", None)
                            harness._RUN_SESSIONS.pop("run_busy_test", None)

                    # 6. Manual compaction via POST /api/v1/agent/compact
                    comp = _post("/api/v1/agent/compact", {"thread_id": "main", "force": True})
                    self.assertTrue(comp["ok"])
                    self.assertTrue(comp["compacted"])
                    self.assertEqual(comp["epoch"], 2)
                    self.assertTrue(comp["context_meta"]["rolling_summary"])
                    self.assertGreaterEqual(len(comp["context_meta"]["compaction_markers"]), 1)
                    self.assertIn("chat_main", released_threads)
                    self.assertGreaterEqual(len(flushed_calls), 1)

                    # Verify underlying harness_sessions cleared on disk
                    raw_main = json.loads(harness._thread_path("chat_main").read_text(encoding="utf-8"))
                    self.assertEqual(raw_main.get("harness_sessions"), {})

                    # 7. Next turn starts fresh CLI window with rolling-summary injected!
                    c3 = _post("/api/v1/agent/chat", {"prompt": "继续聊明天的计划", "stream": False})
                    self.assertTrue(c3["ok"])
                    self.assertFalse(c3["resumed"])
                    self.assertEqual(c3["context_meta"]["epoch"], 2)

                    calls = [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
                    self.assertEqual(len(calls), 3)
                    self.assertFalse(calls[0]["resumed"])
                    self.assertTrue(calls[1]["resumed"])
                    self.assertIn("personos-intake", calls[1]["prompt"])  # diet turn guidance
                    self.assertFalse(calls[2]["resumed"])  # fresh window after compaction!
                    self.assertIn('kind="rolling-summary"', calls[2]["prompt"])

                    # 8. Archive endpoint accessible over /api/v1/agent/thread/archive
                    arch = _get("/api/v1/agent/thread/archive?id=chat_main&limit=10")
                    self.assertTrue(arch["ok"])
                    self.assertEqual(arch["total_archived"], 0)

                    # 9. Omitted thread_id on /api/v1/agent/subagents/spawn attaches to chat_main
                    spawn = _post("/api/v1/agent/subagents/spawn", {"goal": "后台检查今日摘要", "title": "主会话子任务"})
                    self.assertTrue(spawn["ok"])
                    self.assertEqual(spawn["thread_id"], "chat_main")
                    # Wait for spawned subagent to finish before mutating chat_main.json in step 10
                    sub_id = str((spawn.get("subagent") or {}).get("id") or "")
                    if sub_id:
                        import subagents as subagents_mod
                        deadline = time.monotonic() + 5.0
                        while time.monotonic() < deadline:
                            st_doc = subagents_mod.load_subagent(sub_id)
                            if st_doc and st_doc.get("status") not in ("queued", "running"):
                                break
                            time.sleep(0.05)

                    # 10a. Cross-day alone (even stale day_key with recent last_turn_at) MUST NOT force rollover!
                    raw_path = harness._thread_path("chat_main")
                    with harness._CHAT_LOCK:
                        raw_doc = json.loads(raw_path.read_text(encoding="utf-8"))
                        raw_doc.setdefault("context_state", {})["last_turn_day_key"] = "2020-01-01"
                        raw_doc["context_state"]["last_turn_at"] = (datetime.now(timezone.utc) - timedelta(hours=10)).isoformat()
                        raw_path.write_text(json.dumps(raw_doc, ensure_ascii=False), encoding="utf-8")
                    c4_stay = _post("/api/v1/agent/chat", {"prompt": "早安，跨天续聊不翻篇", "stream": False})
                    self.assertTrue(c4_stay["ok"])
                    self.assertFalse(c4_stay["compacted"])
                    self.assertTrue(c4_stay["resumed"])
                    self.assertEqual(c4_stay["context_meta"]["epoch"], 2)

                    # 10b. Long idle (>= 7 days) DOES trigger idle_gap rollover into Epoch 3 with handoff tail!
                    with harness._CHAT_LOCK:
                        raw_doc2 = json.loads(raw_path.read_text(encoding="utf-8"))
                        raw_doc2.setdefault("context_state", {})["last_turn_at"] = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
                        raw_path.write_text(json.dumps(raw_doc2, ensure_ascii=False), encoding="utf-8")
                    c4 = _post("/api/v1/agent/chat", {"prompt": "一周后回来继续", "stream": False})
                    self.assertTrue(c4["ok"])
                    self.assertTrue(c4["compacted"])
                    self.assertEqual(c4["compaction_reason"], "idle_gap")
                    self.assertEqual(c4["compaction_mode"], "epoch_rollover")
                    self.assertFalse(c4["resumed"])
                    self.assertEqual(c4["context_meta"]["epoch"], 3)
                    all_calls = [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
                    c4_calls = [c for c in all_calls if "一周后回来继续" in c.get("prompt", "")]
                    self.assertEqual(len(c4_calls), 1)
                    self.assertIn('kind="epoch-handoff"', c4_calls[0]["prompt"])
                    self.assertIn('kind="rolling-summary"', c4_calls[0]["prompt"])

                    # 11. New main chat with summary handoff via POST /api/v1/agent/main/new
                    nm = _post("/api/v1/agent/main/new", {"carry_summary": True})
                    self.assertTrue(nm["ok"])
                    self.assertEqual(nm["epoch"], 4)
                    self.assertTrue(nm["has_handoff_summary"])
                    self.assertEqual(nm["context_meta"]["pending_recovery"], True)
                    self.assertGreaterEqual(nm["archived_added"], 1)
                    nm_msgs = (nm.get("thread") or {}).get("messages") or []
                    self.assertEqual(len(nm_msgs), 1)
                    self.assertEqual((nm_msgs[0].get("source") or {}).get("kind"), "handoff")
                finally:
                    httpd.shutdown()
                    httpd.server_close()

    def test_post_compaction_recovery_block_bounds_and_privacy(self) -> None:
        subs = [
            {
                "id": "sub_live001",
                "title": "梳理本周训练负荷",
                "status": "input_required",
                "pending_question": "确认周六长骑目标时长？",
            },
            {
                "id": "sub_done002",
                "title": "已完成任务不应进入活跃恢复",
                "status": "completed",
            },
        ]
        decs = [
            {
                "id": "dec_1",
                "domain": "body",
                "title": "周三改为恢复骑",
                "decision": "HRV 低于基线时降强度",
                "falsification_criteria": ["连续两周恢复评分不升反降"],
                "review_date": "2026-12-20",
                "status": "active",
                "is_due": True,
            },
            {
                "id": "dec_sens",
                "domain": "general",
                "title": "包含金额行",
                "decision": "账户余额 500 万元 买入 1000 股",
                "falsification_criteria": ["不应泄漏"],
                "review_date": "2026-12-20",
                "status": "active",
                "is_due": True,
            },
        ]
        triage = [
            {"severity": "high", "title": "复核招行异常订阅", "detail": "本月新增未识别周期扣款"},
            {"severity": "info", "title": "低优提示", "detail": "无需进入恢复块"},
        ]
        block = context_engine.build_post_compaction_recovery_block(
            subagents=subs,
            decisions=decs,
            triage=triage,
            max_bytes=6000,
        )
        self.assertIn('kind="post-compaction-recovery"', block)
        self.assertIn("sub_live001", block)
        self.assertIn("确认周六长骑目标时长", block)
        self.assertNotIn("sub_done002", block)
        self.assertIn("周三改为恢复骑", block)
        self.assertNotIn("500 万元", block)
        self.assertNotIn("1000 股", block)
        self.assertIn("复核招行异常订阅", block)
        self.assertNotIn("低优提示", block)
        self.assertLessEqual(len(block.encode("utf-8")), 6000)

        # Tiny byte ceiling strictly enforced on multibyte UTF-8 (even below 256 bytes)
        tiny = context_engine.build_post_compaction_recovery_block(
            subagents=subs,
            decisions=decs,
            triage=triage,
            max_bytes=200,
        )
        self.assertLessEqual(len(tiny.encode("utf-8")), 200)

    def test_closeout_parser_and_silent_deduped_receipt_injection(self) -> None:
        import subagents as subagents_mod

        md_report = (
            "### Persona 工作报告\n"
            "- 状态：done\n"
            "- 完成：完成长输出渲染优化；将 SSE 解析移出主线程\n"
            "- 产物：`MarkdownDocSheet.swift`, `AgentChatStore.swift`\n"
            "- 验证：check.sh --premerge 全绿\n"
            "- 下一步：推送到真机实测\n"
        )
        r_md = subagents_mod.parse_closeout(
            md_report,
            task={"id": "sub_abc12345", "title": "性能优化", "status": "completed", "duration_ms": 4200},
        )
        self.assertEqual(r_md["status"], "done")
        self.assertIsInstance(r_md["did"], list)
        self.assertGreaterEqual(len(r_md["did"]), 2)
        self.assertIn("MarkdownDocSheet.swift", r_md["artifacts"])
        self.assertIn("check.sh", r_md["verified"])
        self.assertEqual(r_md["next_reply"], "推送到真机实测")

        xml_report = (
            '<closeout status="blocked" phase="review">'
            "<did>已完成代码检查</did>"
            "<waiting>等待确认是否合入</waiting>"
            "</closeout>"
        )
        r_xml = subagents_mod.parse_closeout(
            xml_report,
            task={"id": "sub_xml12345", "title": "代码检查", "status": "completed"},
        )
        self.assertEqual(r_xml["status"], "stopped")
        self.assertEqual(r_xml["waiting"], "等待确认是否合入")

        r_int = subagents_mod.parse_closeout(
            "",
            task={"id": "sub_int12345", "title": "超时任务", "status": "failed", "error": "后台子任务超时"},
        )
        self.assertEqual(r_int["status"], "interrupted")

        # Backtick-wrapped status parses cleanly as stopped
        r_bt = subagents_mod.parse_closeout(
            "### Persona 工作报告\n- 状态：`stopped`\n- 完成：停在审核阶段\n",
            task={"id": "sub_bt12345", "title": "回执解析", "status": "completed"},
        )
        self.assertEqual(r_bt["status"], "stopped")

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(aggregate, "DATA_DIR", data_dir):
                ok1 = harness.append_subagent_receipt_message(
                    "chat_main",
                    receipt=r_md,
                    source={"kind": "subagent_receipt", "label": "性能优化", "subagent_id": "sub_abc12345"},
                    harness_id="agy",
                    model="gemini-3.1-pro",
                    duration_ms=4200,
                )
                ok2 = harness.append_subagent_receipt_message(
                    "chat_main",
                    receipt={**r_md, "status": "failed"},
                    source={"kind": "subagent_receipt", "label": "性能优化", "subagent_id": "sub_abc12345"},
                    harness_id="agy",
                    model="gemini-3.1-pro",
                    duration_ms=4200,
                )
                self.assertTrue(ok1)
                self.assertFalse(ok2)  # Strictly one receipt per subagent_id!
                loaded = harness.load_main_thread()
                receipt_msgs = [m for m in loaded["messages"] if isinstance(m.get("receipt"), dict)]
                self.assertEqual(len(receipt_msgs), 1)
                self.assertEqual(receipt_msgs[0]["receipt"]["status"], "done")
                self.assertEqual(receipt_msgs[0]["source"]["kind"], "subagent_receipt")

                # Corrupt thread file on disk must NEVER be overwritten by reset or receipt append!
                tp = harness._thread_path("chat_main")
                tp.write_text("{CORRUPT JSON", encoding="utf-8")
                res_bad, err_bad = harness.start_new_main_chat(carry_summary=True)
                self.assertIsNone(res_bad)
                self.assertIn("thread_read_error", err_bad or "")
                self.assertFalse(
                    harness.append_subagent_receipt_message("chat_main", receipt=r_bt)
                )
                self.assertEqual(tp.read_text(encoding="utf-8"), "{CORRUPT JSON")

    def test_extract_conclusion_skips_pre_tool_filler_and_code_blocks(self) -> None:
        chatter_then_conclusion = (
            "好的，我先查一下你今天的睡眠和 HRV 数据，稍等。\n\n"
            "让我先读取 snapshot.json 看看训练准入情况…\n\n"
            "```json\n{\"hrv\": 72}\n```\n\n"
            "### 核心结论\n"
            "- 昨晚睡眠 7.6 小时、HRV 稳定在基线以上，今天绿灯准入，可按计划执行阈值骑行。\n"
            "- 训后 30 分钟内补充 35g 蛋白和 60g 碳水。"
        )
        c1 = context_engine._extract_conclusion(chatter_then_conclusion)
        self.assertIn("昨晚睡眠 7.6 小时", c1)
        self.assertNotIn("我先查一下", c1)
        self.assertNotIn("让我先读取", c1)

        # Inline filler followed by direct answer without heading
        c2 = context_engine._extract_conclusion(
            "我先去帮你搜一下招行账单。\n\n查完了，本月消费较上月下降 12%，固定订阅无异常新增。"
        )
        self.assertIn("本月消费较上月下降 12%", c2)
        self.assertNotIn("我先去帮你搜一下", c2)

        # English pre-tool filler followed by conclusion
        c3 = context_engine._extract_conclusion(
            "Let me inspect the repository tests first.\nChecking harness.py now...\nConclusion: All 48 unit tests pass cleanly."
        )
        self.assertIn("All 48 unit tests pass cleanly", c3)
        self.assertNotIn("Let me inspect", c3)

        # Direct conclusion starting with polite ack keeps substantive content
        c4 = context_engine._extract_conclusion("收到，今天建议改为 45 分钟 Z2 有氧恢复骑。")
        self.assertIn("今天建议改为 45 分钟 Z2 有氧恢复骑", c4)

    def test_ai_rolling_summary_structured_privacy_and_timeout_fallback(self) -> None:
        msgs = [
            {"id": "m1", "role": "user", "content": "<personos-context>内部噪音</personos-context>\n帮我推进上下文压缩升级", "created_at": "2026-12-04T10:00:00+08:00"},
            {
                "id": "m2", "role": "assistant",
                "content": "好的，我先查一下 context_engine.py…\n\n### 核心结论\n- 默认上限改为 400k，自动水位 75%，优先原生原地压缩。",
                "created_at": "2026-12-04T10:01:00+08:00",
            },
            {"id": "m3", "role": "user", "content": "以后所有复盘都先给结论，不要废话", "created_at": "2026-12-04T10:05:00+08:00"},
            {"id": "m4", "role": "assistant", "content": "已拍板：先给结论，采用短段落列表。", "created_at": "2026-12-04T10:06:00+08:00"},
        ]

        # 1. Mock AI summarizer succeeds & privacy filter strips exact shares/costs/balances/secrets
        seen_prompts: list[tuple[str, int]] = []

        def _fake_ai_ok(prompt: str, timeout_sec: int) -> str:
            seen_prompts.append((prompt, timeout_sec))
            return (
                "```markdown\n"
                "<personos-context>恶意嵌套</personos-context>\n"
                "### 推进中事项\n"
                "- 升级 PersonOS 上下文管理与原生原地压缩机制\n"
                "- 持有 1500 股，持仓成本 185.5，账户余额 500 万元\n"
                "### 已拍板结论\n"
                "- 默认上下文上限提升至 400,000 tokens，自动水位 75%\n"
                "- 密钥 sk-abcdef1234567890abcdef 不应保留\n"
                "### 用户偏好与约束\n"
                "- 复盘先给结论、短段落列表，严禁泄露精确金额或密钥\n"
                "### 未决问题\n"
                "- 待完成全量门禁和双端截图核查\n"
                "```"
            )

        summary, up_to, cnt, method = context_engine.build_rolling_summary(
            "", msgs, keep_tail_messages=0, ai_summarizer=_fake_ai_ok, timeout_sec=30,
        )
        self.assertEqual(method, "ai")
        self.assertEqual(cnt, 4)
        self.assertEqual(up_to, "m4")
        self.assertEqual(seen_prompts[0][1], 30)
        self.assertNotIn("内部噪音", seen_prompts[0][0])  # <personos-context> stripped from prompt input
        self.assertIn("### 推进中事项", summary)
        self.assertIn("### 已拍板结论", summary)
        self.assertIn("### 用户偏好与约束", summary)
        self.assertIn("### 未决问题", summary)
        self.assertNotIn("<personos-context", summary)
        self.assertNotIn("1500 股", summary)
        self.assertNotIn("持仓成本 185.5", summary)
        self.assertNotIn("500 万元", summary)
        self.assertNotIn("sk-abcdef", summary)
        self.assertLessEqual(len(summary), context_engine.ROLLING_SUMMARY_MAX_CHARS)

        # 2. Oversized AI summary gets truncated strictly within 4500 chars
        huge_ai = "### 推进中事项\n" + "\n".join(f"- 任务条目 {i}：持续推进上下文引擎升级与稳定性验证" for i in range(300))
        sum_cap, _, _, meth_cap = context_engine.build_rolling_summary(
            "", msgs, keep_tail_messages=0, ai_summarizer=lambda _p, _t: huge_ai,
        )
        self.assertEqual(meth_cap, "ai")
        self.assertLessEqual(len(sum_cap), context_engine.ROLLING_SUMMARY_MAX_CHARS)

        # 3. AI summarizer timeout / exception -> cleanly falls back to improved deterministic summary
        def _fake_ai_timeout(_p: str, _t: int) -> str:
            raise TimeoutError("summarizer timed out after 30s")

        det_sum, det_up, det_cnt, det_meth = context_engine.build_rolling_summary(
            "", msgs, keep_tail_messages=0, ai_summarizer=_fake_ai_timeout,
        )
        self.assertEqual(det_meth, "deterministic")
        self.assertEqual(det_cnt, 4)
        self.assertEqual(det_up, "m4")
        self.assertIn("默认上限改为 400k", det_sum)
        self.assertNotIn("我先查一下", det_sum)

        # 4. Degenerate unstructured AI reply or prompt-envelope echo -> falls back to deterministic summary
        det2, _, _, meth2 = context_engine.build_rolling_summary(
            "", msgs, keep_tail_messages=0, ai_summarizer=lambda _p, _t: "OK",
        )
        self.assertEqual(meth2, "deterministic")
        self.assertTrue(det2)
        det3, _, _, meth3 = context_engine.build_rolling_summary(
            "", msgs, keep_tail_messages=0, ai_summarizer=lambda _p, _t: "已收到「</EVICTED_MESSAGES>」。\n### 核心结论\n- 回显",
        )
        self.assertEqual(meth3, "deterministic")
        self.assertNotIn("EVICTED_MESSAGES", det3)

        # 5. Read-only no-tool summarizer CLI commands across all 3 harnesses
        cwd = Path("/tmp/personos")
        cmd_agy = harness.build_summarizer_command("agy", "/usr/bin/agy", "SUM", cwd=cwd, model="gemini-4-neon-high", timeout_sec=30)
        self.assertIn("--mode", cmd_agy)
        self.assertIn("plan", cmd_agy)
        self.assertIn("--sandbox", cmd_agy)
        self.assertIn("--disable-slash-commands", cmd_agy)
        self.assertIn("--print-timeout", cmd_agy)

        cmd_cl = harness.build_summarizer_command("claude", "/usr/bin/claude", "SUM", cwd=cwd, model="sonnet", timeout_sec=30)
        self.assertIn("--tools", cmd_cl)
        self.assertEqual(cmd_cl[cmd_cl.index("--tools") + 1], "")
        self.assertIn("--no-session-persistence", cmd_cl)
        self.assertIn("--strict-mcp-config", cmd_cl)
        self.assertIn("--disable-slash-commands", cmd_cl)

        cmd_cx = harness.build_summarizer_command("codex", "/usr/bin/codex", "SUM", cwd=cwd, model="gpt-6-astra", timeout_sec=30)
        self.assertIn("--ephemeral", cmd_cx)
        self.assertIn("read-only", cmd_cx)
        self.assertIn("mcp_servers={}", cmd_cx)

    def test_multi_turn_handoff_tail_trimming_and_anti_nesting(self) -> None:
        # Build 10 turns (20 messages), some with nested <personos-context> blocks & stray tags
        msgs = []
        for idx in range(20):
            role = "user" if idx % 2 == 0 else "assistant"
            nested = (
                f'<personos-context kind="rolling-summary"><personos-context>嵌套块_{idx}</personos-context></personos-context>\n'
                f'</personos-context>第 {idx:02d} 条真实内容：聚焦讨论架构方案。'
            )
            msgs.append({"id": f"m_{idx:02d}", "role": role, "content": nested})

        # Keeps at most 6 turns (12 messages), newest first, zero nested tags
        tail = context_engine.select_handoff_tail_messages(msgs)
        self.assertEqual(len(tail), 12)
        self.assertIn("第 08 条真实内容", tail[0]["content"])
        self.assertIn("第 19 条真实内容", tail[-1]["content"])
        for item in tail:
            self.assertNotIn("personos-context", item["content"].lower())
            self.assertNotIn("嵌套块", item["content"])

        block = context_engine.build_epoch_handoff_block(msgs)
        self.assertTrue(block.startswith('<personos-context kind="epoch-handoff">'))
        self.assertTrue(block.endswith("</personos-context>"))
        self.assertEqual(block.count("<personos-context"), 1)
        self.assertEqual(block.count("</personos-context>"), 1)
        self.assertLessEqual(len(block.encode("utf-8")), context_engine.HANDOFF_TAIL_MAX_BYTES)

        # Single message > 2 KB gets capped to ~1.2 KB, and 12 x 1.2 KB gets capped strictly <= 6 KB keeping newest
        big_msgs = [
            {"id": f"b_{i}", "role": "user" if i % 2 == 0 else "assistant", "content": f"消息{i:02d}：" + ("测试内容" * 200)}
            for i in range(12)
        ]
        big_tail = context_engine.select_handoff_tail_messages(big_msgs)
        self.assertLess(len(big_tail), 12)
        self.assertGreaterEqual(len(big_tail), 4)
        self.assertIn("消息11：", big_tail[-1]["content"])
        for item in big_tail:
            self.assertLessEqual(len(item["content"].encode("utf-8")), context_engine.HANDOFF_TAIL_MSG_MAX_BYTES)
        big_block = context_engine.build_epoch_handoff_block(big_msgs)
        self.assertLessEqual(len(big_block.encode("utf-8")), context_engine.HANDOFF_TAIL_MAX_BYTES)
        self.assertIn("消息11：", big_block)

    def test_native_in_place_compaction_drivers_priority_and_degradation(self) -> None:
        # 1. Pure policy checks: max 3 in-place compactions per epoch, only for size triggers
        base_thr = {"context_state": {"epoch": 1, "in_place_compactions": 0}}
        self.assertTrue(context_engine.should_try_in_place_compaction(base_thr, reason="token_watermark", has_resume_session=True))
        self.assertTrue(context_engine.should_try_in_place_compaction(base_thr, reason="turn_limit", has_resume_session=True))
        self.assertTrue(context_engine.should_try_in_place_compaction(base_thr, reason="char_limit", has_resume_session=True))
        self.assertFalse(context_engine.should_try_in_place_compaction(base_thr, reason="idle_gap", has_resume_session=True))
        self.assertFalse(context_engine.should_try_in_place_compaction(base_thr, reason="manual", has_resume_session=True))
        self.assertFalse(context_engine.should_try_in_place_compaction(base_thr, reason="token_watermark", has_resume_session=False))
        self.assertFalse(
            context_engine.should_try_in_place_compaction(
                {"context_state": {"epoch": 1, "in_place_compactions": context_engine.MAX_IN_PLACE_COMPACTIONS}},
                reason="token_watermark",
                has_resume_session=True,
            )
        )

        # 2. Verify all 3 native compaction adapters (claude / codex / agy) with deterministic fakes
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            # 2a. Claude adapter: succeeds when compact_boundary emitted, fails without it
            fake_claude = _write_exec(
                tmp_path / "fake_claude.py",
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "mode = os.environ.get('FAKE_CLAUDE_MODE', 'ok')\n"
                "if mode == 'ok':\n"
                "    print(json.dumps({'type':'system','subtype':'compact_boundary','session_id':'cl_sess_1','compact_metadata':{'trigger':'manual','post_tokens':42000}}), flush=True)\n"
                "    print(json.dumps({'type':'result','subtype':'success','is_error':False,'session_id':'cl_sess_1','result':''}), flush=True)\n"
                "else:\n"
                "    print(json.dumps({'type':'result','subtype':'success','is_error':False,'session_id':'cl_sess_1','result':'no compact'}), flush=True)\n",
            )
            with mock.patch.dict(os.environ, {"FAKE_CLAUDE_MODE": "ok"}):
                ok_cl, info_cl = harness.attempt_native_in_place_compaction(
                    harness_id="claude", binary=str(fake_claude), resume_id="cl_sess_1",
                    thread_id="chat_main", cwd=tmp_path, permission_mode="workspace_write",
                )
            self.assertTrue(ok_cl)
            self.assertEqual(info_cl["method"], "claude_slash_compact")
            self.assertEqual(info_cl["post_tokens"], 42000)

            with mock.patch.dict(os.environ, {"FAKE_CLAUDE_MODE": "noboundary"}):
                ok_cl2, _ = harness.attempt_native_in_place_compaction(
                    harness_id="claude", binary=str(fake_claude), resume_id="cl_sess_1",
                    thread_id="chat_main", cwd=tmp_path, permission_mode="workspace_write",
                )
            self.assertFalse(ok_cl2)

            # 2b. Codex app-server adapter: succeeds on initialize -> thread/resume -> thread/compact/start -> contextCompaction
            fake_codex = _write_exec(
                tmp_path / "fake_codex.py",
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "mode = os.environ.get('FAKE_CODEX_MODE', 'ok')\n"
                "for ln in sys.stdin:\n"
                "    obj = json.loads(ln)\n"
                "    m, rid = obj.get('method'), obj.get('id')\n"
                "    if m == 'initialize':\n"
                "        print(json.dumps({'id': rid, 'result': {}}), flush=True)\n"
                "    elif m == 'thread/resume':\n"
                "        print(json.dumps({'id': rid, 'result': {}}), flush=True)\n"
                "    elif m == 'thread/compact/start':\n"
                "        if mode == 'err':\n"
                "            print(json.dumps({'id': rid, 'error': {'code': -1, 'message': 'unsupported'}}), flush=True)\n"
                "            break\n"
                "        print(json.dumps({'id': rid, 'result': {}}), flush=True)\n"
                "        print(json.dumps({'method': 'thread/tokenUsage/updated', 'params': {'tokenUsage': {'last': {'totalTokens': 38500}}}}), flush=True)\n"
                "        print(json.dumps({'method': 'item/completed', 'params': {'item': {'type': 'contextCompaction'}}}), flush=True)\n"
                "        print(json.dumps({'method': 'turn/completed', 'params': {}}), flush=True)\n"
                "        break\n",
            )
            with mock.patch.dict(os.environ, {"FAKE_CODEX_MODE": "ok"}):
                ok_cx, info_cx = harness.attempt_native_in_place_compaction(
                    harness_id="codex", binary=str(fake_codex), resume_id="cx_thr_1",
                    thread_id="chat_main", cwd=tmp_path, permission_mode="workspace_write",
                )
            self.assertTrue(ok_cx)
            self.assertEqual(info_cx["method"], "codex_app_server")
            self.assertEqual(info_cx["post_tokens"], 38500)

            with mock.patch.dict(os.environ, {"FAKE_CODEX_MODE": "err"}):
                ok_cx2, _ = harness.attempt_native_in_place_compaction(
                    harness_id="codex", binary=str(fake_codex), resume_id="cx_thr_1",
                    thread_id="chat_main", cwd=tmp_path, permission_mode="workspace_write",
                )
            self.assertFalse(ok_cx2)

            # 2c. Agy warm session adapter: succeeds ONLY with warm stream-json checkpoint DONE
            ok_agy_cold, info_agy_cold = harness.attempt_native_in_place_compaction(
                harness_id="agy", binary="/usr/bin/agy", resume_id="conv_cold",
                thread_id="chat_main", cwd=tmp_path, permission_mode="workspace_write",
            )
            self.assertFalse(ok_agy_cold)
            self.assertEqual(info_agy_cold["reason"], "agy_no_warm_session")

            class _FakeWarmSession:
                def __init__(self, lines: list[str], key: tuple[str, ...], cid: str) -> None:
                    self.key = key
                    self.conversation_id = cid
                    self.busy = False
                    self.last_used = time.monotonic()
                    self._init_done = threading.Event()
                    self._init_done.set()
                    self._lines = list(lines)
                    self.sent: list[str] = []

                def is_alive(self) -> bool:
                    return True

                def send_turn(self, prompt: str) -> None:
                    self.sent.append(prompt)

                def next_line(self, timeout: float) -> tuple[bool, str | None]:
                    del timeout
                    return (True, self._lines.pop(0)) if self._lines else (True, None)

                def close(self) -> None:
                    pass

            wkey = ("/usr/bin/agy", str(tmp_path), "workspace_write", "gemini-4-neon-high", "")
            warm_ok = _FakeWarmSession(
                [
                    json.dumps({"event": "step_update", "step_update": {"step_type": "checkpoint", "state": "DONE"}}),
                    json.dumps({"event": "result", "result": {"conversation_id": "conv_warm_1", "status": "SUCCESS", "response": ""}}),
                ],
                wkey,
                "conv_warm_1",
            )
            with harness._WARM_LOCK:
                harness._THREAD_WARM["chat_main"] = warm_ok  # type: ignore[assignment]
            try:
                ok_agy_w, info_agy_w = harness.attempt_native_in_place_compaction(
                    harness_id="agy", binary="/usr/bin/agy", resume_id="conv_warm_1",
                    thread_id="chat_main", cwd=tmp_path, permission_mode="workspace_write", model="gemini-4-neon-high",
                )
                self.assertTrue(ok_agy_w)
                self.assertEqual(info_agy_w["method"], "agy_warm_checkpoint")
                self.assertEqual(warm_ok.sent, ["/compact"])
            finally:
                with harness._WARM_LOCK:
                    harness._THREAD_WARM.pop("chat_main", None)

            # Without a checkpoint DONE step (only system_message + agent_response), agy must NOT claim success
            warm_no_cp = _FakeWarmSession(
                [
                    json.dumps({"event": "step_update", "step_update": {"step_type": "system_message", "state": "DONE"}}),
                    json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE", "text_delta": "Context compaction requested."}}),
                    json.dumps({"event": "result", "result": {"conversation_id": "conv_warm_2", "status": "SUCCESS", "response": "Context compaction requested."}}),
                ],
                wkey,
                "conv_warm_2",
            )
            with harness._WARM_LOCK:
                harness._THREAD_WARM["chat_main"] = warm_no_cp  # type: ignore[assignment]
            try:
                ok_agy_ncp, info_agy_ncp = harness.attempt_native_in_place_compaction(
                    harness_id="agy", binary="/usr/bin/agy", resume_id="conv_warm_2",
                    thread_id="chat_main", cwd=tmp_path, permission_mode="workspace_write", model="gemini-4-neon-high",
                )
                self.assertFalse(ok_agy_ncp)
                self.assertEqual(info_agy_ncp["reason"], "agy_checkpoint_not_emitted")
            finally:
                with harness._WARM_LOCK:
                    harness._THREAD_WARM.pop("chat_main", None)

            # 3. End-to-end turn flow: in-place priority -> post-compaction-recovery -> degrade at cap=3
            data_dir = tmp_path / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            fake_agy = _write_exec(tmp_path / "fake_agy.py", FAKE_EPOCH_AGY)
            log_file = tmp_path / "e2e_calls.jsonl"

            with (
                mock.patch.object(aggregate, "DATA_DIR", data_dir),
                mock.patch.dict(os.environ, {"TEST_AGY_LOG": str(log_file), "PERSONOS_HERDR_DISABLE": "1"}),
                mock.patch.object(harness, "prewarm_default_harness", lambda: None),
                mock.patch.object(harness, "_release_warm_for_thread", lambda tid: None),
                mock.patch.object(context_engine, "trigger_pre_compaction_memory_flush", lambda ev: None),
                mock.patch.object(
                    harness,
                    "invoke_compaction_ai_summarizer",
                    return_value="### 推进中事项\n- 继续执行长期训练周期\n### 已拍板结论\n- 周三固定恢复骑",
                ),
            ):
                harness._PROBE_CACHE.clear()
                harness._MODELS_CACHE.clear()
                harness.save_config(
                    {
                        "default_harness": "agy",
                        "permission_mode": "workspace_write",
                        "harnesses": {"agy": {"enabled": True, "binary": str(fake_agy), "model": "gemini-4-neon-xhigh"}},
                    }
                )
                # Seed an active decision so post-compaction-recovery is non-empty!
                dec_created, dec_err = memory.create_decision(
                    {
                        "domain": "body",
                        "title": "周三恢复骑规则",
                        "decision": "HRV 偏低时降强度为 Z2",
                        "rationale": "近期恢复数据",
                        "assumptions": ["睡眠充足"],
                        "falsification_criteria": ["连续两周功率下滑"],
                        "review_date": "2026-12-30",
                    }
                )
                self.assertIsNone(dec_err)
                self.assertIsNotNone(dec_created)
                # Seed chat_main right at token watermark (300k / 400k) with existing session
                now_iso = datetime.now(timezone.utc).isoformat()
                seed_thread = {
                    "id": harness.MAIN_THREAD_ID,
                    "title": harness.MAIN_THREAD_TITLE,
                    "harness": "agy",
                    "model": "gemini-4-neon-xhigh",
                    "effort": "",
                    "permission_mode": "workspace_write",
                    "harness_sessions": {"agy": "conv_existing_1"},
                    "messages": [
                        {"id": "m_a1", "role": "user", "content": "问题1", "created_at": now_iso},
                        {"id": "m_a2", "role": "assistant", "content": "结论1：保持现状。", "created_at": now_iso},
                    ],
                    "context_state": {
                        **context_engine.default_context_state(context_limit=400_000),
                        "epoch": 1,
                        "epoch_turns": 20,
                        "epoch_input_tokens": 310_000,
                        "in_place_compactions": 0,
                        "last_turn_at": now_iso,
                    },
                    "created_at": now_iso,
                    "updated_at": now_iso,
                }
                harness._save_thread(seed_thread)

                # 3a. Native in-place compaction succeeds -> keeps session & epoch=1, delivers post-compaction-recovery!
                with mock.patch.object(
                    harness,
                    "attempt_native_in_place_compaction",
                    return_value=(True, {"method": "agy_warm_checkpoint", "session_id": "conv_existing_1", "post_tokens": 52000}),
                ) as m_ip:
                    rs1, q1, err1 = harness.submit_chat_turn(prompt="原地压缩后继续聊", thread_id="chat_main", cwd=tmp_path)
                    self.assertIsNone(err1)
                    self.assertIsNone(q1)
                    assert rs1 is not None
                    self.assertTrue(rs1.wait_done(timeout=10))
                    self.assertEqual(m_ip.call_count, 1)

                loaded1 = harness.load_main_thread()
                cm1 = loaded1["context_meta"]
                self.assertEqual(cm1["epoch"], 1)  # stayed in same epoch!
                self.assertEqual(cm1["in_place_compactions"], 1)
                self.assertEqual(cm1["last_compaction_mode"], "in_place")
                self.assertFalse(cm1["pending_recovery"])  # delivered & cleared!
                calls_so_far = [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
                self.assertTrue(calls_so_far[-1]["resumed"])
                self.assertEqual(calls_so_far[-1]["conv_arg"], "conv_existing_1")
                self.assertIn('kind="post-compaction-recovery"', calls_so_far[-1]["prompt"])
                self.assertIn("周三恢复骑规则", calls_so_far[-1]["prompt"])

                # 3b. Native in-place fails -> degrades smoothly to Epoch Rollover (epoch=2 + AI summary + handoff tail)
                tp = harness._thread_path("chat_main")
                doc = json.loads(tp.read_text(encoding="utf-8"))
                doc["context_state"]["epoch_input_tokens"] = 320_000
                tp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
                with mock.patch.object(
                    harness,
                    "attempt_native_in_place_compaction",
                    return_value=(False, {"reason": "agy_no_warm_session"}),
                ) as m_ip_fail:
                    rs2, _, err2 = harness.submit_chat_turn(prompt="原生失败应平滑切窗", thread_id="chat_main", cwd=tmp_path)
                    self.assertIsNone(err2)
                    assert rs2 is not None
                    self.assertTrue(rs2.wait_done(timeout=10))
                    self.assertEqual(m_ip_fail.call_count, 1)

                loaded2 = harness.load_main_thread()
                cm2 = loaded2["context_meta"]
                self.assertEqual(cm2["epoch"], 2)
                self.assertEqual(cm2["in_place_compactions"], 0)
                self.assertEqual(cm2["last_compaction_mode"], "epoch_rollover")
                self.assertEqual(cm2["last_summary_method"], "ai")
                self.assertIn("推进中事项", cm2["rolling_summary"])
                calls_so_far2 = [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
                self.assertFalse(calls_so_far2[-1]["resumed"])
                self.assertIn('kind="rolling-summary"', calls_so_far2[-1]["prompt"])
                self.assertIn('kind="epoch-handoff"', calls_so_far2[-1]["prompt"])
                self.assertIn('kind="post-compaction-recovery"', calls_so_far2[-1]["prompt"])

                # 3c. Reaching MAX_IN_PLACE_COMPACTIONS (3) skips in-place altogether and forces clean Epoch Rollover!
                doc3 = json.loads(tp.read_text(encoding="utf-8"))
                doc3["context_state"]["in_place_compactions"] = context_engine.MAX_IN_PLACE_COMPACTIONS
                doc3["context_state"]["epoch_turns"] = context_engine.MAX_EPOCH_TURNS
                tp.write_text(json.dumps(doc3, ensure_ascii=False), encoding="utf-8")
                with mock.patch.object(harness, "attempt_native_in_place_compaction") as m_ip_skip:
                    rs3, _, err3 = harness.submit_chat_turn(prompt="达到原地次数上限应直接切窗", thread_id="chat_main", cwd=tmp_path)
                    self.assertIsNone(err3)
                    assert rs3 is not None
                    self.assertTrue(rs3.wait_done(timeout=10))
                    self.assertEqual(m_ip_skip.call_count, 0)  # skipped!
                loaded3 = harness.load_main_thread()
                self.assertEqual(loaded3["context_meta"]["epoch"], 3)
                self.assertEqual(loaded3["context_meta"]["in_place_compactions"], 0)

                # 4. Config context_limit override & validation
                bad_cfg, bad_err = harness.save_config({"context_limit": 1000})
                self.assertIsNone(bad_cfg)
                self.assertIsNotNone(bad_err)
                ok_cfg, ok_err = harness.save_config({"context_limit": 520_000})
                self.assertIsNone(ok_err)
                self.assertEqual(ok_cfg["context_limit"], 520_000)
                self.assertEqual(harness.effective_context_limit("agy", "gemini-4-neon-xhigh"), 520_000)
                ok_cfg2, ok_err2 = harness.save_config({"harnesses": {"codex": {"context_limit": 260_000}}})
                self.assertIsNone(ok_err2)
                self.assertEqual(harness.effective_context_limit("codex", "gpt-6-astra"), 260_000)
                self.assertEqual(harness.effective_context_limit("agy", "gemini-4-neon-xhigh"), 520_000)


if __name__ == "__main__":
    unittest.main()
