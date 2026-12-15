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
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

HUB_DIR = Path(__file__).resolve().parent.parent / "hub"
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

import aggregate  # noqa: E402
import harness  # noqa: E402
import server  # noqa: E402


class HarnessEngineTest(unittest.TestCase):
    def test_build_command_for_all_three_harnesses(self) -> None:
        cwd = Path("/tmp/personos")

        # agy: workspace_write & read_only + resume
        cmd_agy_w = harness.build_command(
            "agy", "/usr/local/bin/agy", "hi", cwd=cwd, permission_mode="workspace_write", model="gemini-4-argon-high", effort="high", resume_id="conv-1"
        )
        self.assertEqual(cmd_agy_w[:5], ["/usr/local/bin/agy", "--output-format", "stream-json", "--mode", "accept-edits"])
        self.assertNotIn("--sandbox", cmd_agy_w)
        self.assertIn("--conversation", cmd_agy_w)
        self.assertEqual(cmd_agy_w[-2:], ["-p", "hi"])

        cmd_agy_ro = harness.build_command("agy", "/usr/local/bin/agy", "hi", cwd=cwd, permission_mode="read_only")
        self.assertIn("plan", cmd_agy_ro)
        self.assertIn("--sandbox", cmd_agy_ro)

        # claude: acceptEdits vs plan + resume + native --append-system-prompt
        cmd_cl = harness.build_command(
            "claude",
            "/usr/local/bin/claude",
            "hello",
            cwd=cwd,
            permission_mode="workspace_write",
            model="sonnet",
            resume_id="sess-9",
            system_prompt="SYS_RULES",
        )
        self.assertIn("--permission-mode", cmd_cl)
        self.assertIn("acceptEdits", cmd_cl)
        self.assertIn("--append-system-prompt", cmd_cl)
        self.assertIn("SYS_RULES", cmd_cl)
        self.assertIn("--include-partial-messages", cmd_cl)
        self.assertIn("--resume", cmd_cl)
        self.assertEqual(cmd_cl[-1], "hello")

        # codex: fresh exec vs exec resume + reasoning effort
        cmd_cx = harness.build_command(
            "codex", "/opt/homebrew/bin/codex", "do it", cwd=cwd, permission_mode="workspace_write", model="gpt-6-astra", effort="high"
        )
        self.assertEqual(cmd_cx[:3], ["/opt/homebrew/bin/codex", "exec", "--json"])
        self.assertIn("workspace-write", cmd_cx)
        self.assertIn('model_reasoning_effort="high"', cmd_cx)
        self.assertIn("-m", cmd_cx)

        cmd_cx_res = harness.build_command("codex", "/opt/homebrew/bin/codex", "next", cwd=cwd, permission_mode="read_only", resume_id="thr-42")
        self.assertEqual(cmd_cx_res[:4], ["/opt/homebrew/bin/codex", "exec", "resume", "thr-42"])
        self.assertIn('sandbox_mode="read-only"', cmd_cx_res)

        # Persona-style <personos-context> envelope & delta snapshot on Turn 2+ (no water; focus on protein/carbs/energy)
        snap = {"body": {"available": True, "intake": {"water_ml": 600, "water_goal_ml": 2600, "protein_g": 45, "protein_goal_g": 151}}}
        full_ctx = harness.build_context_preamble(snap, permission_mode="workspace_write", include_system_rules=False, compact=False)
        self.assertIn("<personos-context>", full_ctx)
        self.assertIn("蛋白 45/151 g", full_ctx)
        self.assertNotIn("2600 ml", full_ctx)
        self.assertNotIn("personos-intake", full_ctx)

        prev_facts = harness.extract_snapshot_facts(snap)
        unchanged_ctx = harness.build_context_preamble(snap, permission_mode="workspace_write", compact=True, previous_facts=prev_facts)
        self.assertIn("<personos-context>", unchanged_ctx)
        self.assertNotIn("蛋白 45/151 g", unchanged_ctx)

        snap2 = {"body": {"available": True, "intake": {"water_ml": 900, "water_goal_ml": 2600, "protein_g": 45, "protein_goal_g": 151, "carbs_g": 80, "carbs_goal_g": 400}}}
        delta_ctx = harness.build_context_preamble(snap2, permission_mode="workspace_write", compact=True, previous_facts=prev_facts)
        self.assertIn("今日补给（已更新）：蛋白 45/151 g", delta_ctx)
        self.assertIn("碳水 80/400 g", delta_ctx)

        handoff_ctx = harness.build_context_preamble(
            snap2,
            permission_mode="workspace_write",
            prior_messages=[{"role": "assistant", "harness": "agy", "content": "已查完档案", "steps": [{"label": "读取文件 · USER.md"}]}],
            include_system_rules=False,
            target_harness="claude",
        )
        self.assertIn('<personos-context kind="engine-switch" from="agy" to="claude">', handoff_ctx)
        self.assertIn("读取文件 · USER.md", handoff_ctx)

    def test_ndjson_parsers_for_agy_claude_codex(self) -> None:
        # 1. agy
        st_agy = harness.TurnStreamState(harness="agy")
        evs = []
        for line in (
            '{"event":"init","conversation_id":"c-1","init":{"cwd":"/x"}}',
            '{"event":"step_update","step_update":{"step_type":"tool","tool_name":"read_file","state":"ACTIVE"}}',
            '{"event":"step_update","step_update":{"step_type":"agent_response","state":"ACTIVE","text_delta":"你好"}}',
            '{"event":"step_update","step_update":{"step_type":"agent_response","state":"DONE","text_delta":"世界"}}',
            '{"event":"result","result":{"conversation_id":"c-1","status":"SUCCESS","response":"你好世界"}}',
        ):
            evs.extend(harness.parse_harness_line("agy", line, st_agy))
        self.assertEqual(st_agy.session_id, "c-1")
        self.assertEqual(st_agy.accumulated_text, "你好世界")
        self.assertTrue(any(k == "status" and "读取文件" in v["text"] for k, v in evs))

        # 2. claude
        st_cl = harness.TurnStreamState(harness="claude")
        evs_cl = []
        for line in (
            '{"type":"system","subtype":"init","session_id":"s-2","model":"claude-sonnet"}',
            '{"type":"stream_event","event":{"type":"content_block_start","content_block":{"type":"tool_use","name":"Read"}}}',
            '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"OK"}}}',
            '{"type":"result","subtype":"success","is_error":false,"result":"OK","session_id":"s-2"}',
        ):
            evs_cl.extend(harness.parse_harness_line("claude", line, st_cl))
        self.assertEqual(st_cl.session_id, "s-2")
        self.assertEqual(st_cl.model, "claude-sonnet")
        self.assertEqual(st_cl.accumulated_text, "OK")
        self.assertTrue(any(k == "status" and "读取文件" in v["text"] for k, v in evs_cl))

        # 3. codex (incremental item.updated + item.completed should not duplicate)
        st_cx = harness.TurnStreamState(harness="codex")
        for line in (
            '{"type":"thread.started","thread_id":"t-3"}',
            '{"type":"item.updated","item":{"id":"m1","type":"agent_message","text":"Part1"}}',
            '{"type":"item.completed","item":{"id":"m1","type":"agent_message","text":"Part1 Part2"}}',
        ):
            harness.parse_harness_line("codex", line, st_cx)
        self.assertEqual(st_cx.session_id, "t-3")
        self.assertEqual(st_cx.accumulated_text, "Part1 Part2")

        # 4. codex JSON error unwrapping
        st_cx_err = harness.TurnStreamState(harness="codex")
        harness.parse_harness_line(
            "codex",
            '{"type":"turn.failed","error":{"message":"{\\"error\\":{\\"message\\":\\"model not supported\\"}}"}}',
            st_cx_err,
        )
        self.assertEqual(st_cx_err.error_message, "model not supported")

    def test_extract_action_cards_and_image_upload(self) -> None:
        raw = (
            "这是一份鸡胸肉沙拉配一瓶电解质水和米饭。\n\n"
            "```personos-intake\n"
            '{"items":[{"kind":"water","amount":500,"label":"电解质水"},{"kind":"protein","amount":34.6,"label":"鸡胸肉沙拉"},{"kind":"carbs","amount":55.2,"label":"米饭"},{"kind":"carbs","amount":999,"label":"超限忽略"}],"note":"午餐"}\n'
            "```\n"
        )
        cleaned, cards = harness.extract_action_cards(raw)
        self.assertNotIn("personos-intake", cleaned)
        self.assertIn("鸡胸肉沙拉", cleaned)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["type"], "intake")
        self.assertEqual(len(cards[0]["items"]), 3)
        self.assertEqual(cards[0]["items"][0]["amount"], 500)
        self.assertEqual(cards[0]["items"][1]["amount"], 35)
        self.assertEqual(cards[0]["items"][2]["kind"], "carbs")
        self.assertEqual(cards[0]["items"][2]["amount"], 55)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "hub" / "data"
            data_dir.mkdir(parents=True)
            with mock.patch.object(aggregate, "DATA_DIR", data_dir):
                import base64
                saved, err = harness.save_uploaded_images([{"mime": "image/jpeg", "data": base64.b64encode(b"\xff\xd8\xffdemo").decode()}])
                self.assertIsNone(err)
                self.assertEqual(len(saved), 1)
                raw_bytes, mime = harness.load_uploaded_image(saved[0]["id"])
                self.assertEqual(raw_bytes, b"\xff\xd8\xffdemo")
                self.assertEqual(mime, "image/jpeg")

    def test_config_persistence_and_v1_sse_chat_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "hub" / "data"
            data_dir.mkdir(parents=True)
            tok_file = data_dir / ".mobile_token"
            token_val = "b" * 64
            tok_file.write_text(token_val + "\n", encoding="utf-8")

            reg = root / "registry.json"
            reg.write_text((Path(__file__).resolve().parent.parent / "registry.json").read_text(encoding="utf-8"), encoding="utf-8")

            # Create a tiny fake `agy` executable script
            fake_agy = root / "fake_agy.py"
            fake_agy.write_text(
                "#!/usr/bin/env python3\n"
                "import json, sys\n"
                "if '--version' in sys.argv:\n"
                "    print('9.9.9-test')\n"
                "    sys.exit(0)\n"
                "prompt = sys.argv[-1]\n"
                "resumed = '--conversation' in sys.argv\n"
                "print(json.dumps({'event':'init','conversation_id':'conv_test_1'}), flush=True)\n"
                "reply = ('续接:' if resumed else '首轮:') + prompt.splitlines()[-1]\n"
                "print(json.dumps({'event':'step_update','step_update':{'step_type':'agent_response','state':'ACTIVE','text_delta':reply}}), flush=True)\n"
                "print(json.dumps({'event':'result','result':{'conversation_id':'conv_test_1','status':'SUCCESS','response':reply}}), flush=True)\n",
                encoding="utf-8",
            )
            fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IXUSR)

            with (
                mock.patch.object(aggregate, "ROOT", root),
                mock.patch.object(aggregate, "DATA_DIR", data_dir),
                mock.patch.object(aggregate, "REGISTRY_PATH", reg),
                mock.patch.object(server, "LAN_MODE", True),
            ):
                harness._PROBE_CACHE.clear()
                saved, err = harness.save_config(
                    {
                        "default_harness": "agy",
                        "permission_mode": "workspace_write",
                        "harnesses": {"agy": {"binary": str(fake_agy), "model": "test-model"}},
                    }
                )
                self.assertIsNone(err)
                self.assertIsNotNone(saved)

                httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.PersonOSHandler)
                port = httpd.server_address[1]
                t = threading.Thread(target=httpd.serve_forever, daemon=True)
                t.start()
                try:
                    # 1. Unauthorized /api/v1/agent/config returns 401
                    with self.assertRaises(urllib.error.HTTPError) as ctx_unauth:
                        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/agent/config")
                    self.assertEqual(ctx_unauth.exception.code, 401)

                    # 2. Authorized GET /api/v1/agent/config detects fake agy
                    req_cfg = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/v1/agent/config?refresh=1",
                        headers={"Authorization": f"Bearer {token_val}"},
                    )
                    with urllib.request.urlopen(req_cfg) as resp:
                        cfg_body = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(cfg_body["default_harness"], "agy")
                    self.assertEqual(cfg_body["permission_mode"], "workspace_write")
                    agy_info = next(h for h in cfg_body["harnesses"] if h["id"] == "agy")
                    self.assertTrue(agy_info["available"])
                    self.assertEqual(agy_info["version"], "9.9.9-test")
                    self.assertTrue(any(m["id"] == "test-model" for m in agy_info["models"]))

                    # 3. SSE streaming chat (first turn)
                    req_chat1 = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/v1/agent/chat",
                        data=json.dumps({"prompt": "今天练什么", "stream": True}).encode("utf-8"),
                        headers={"Authorization": f"Bearer {token_val}", "Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req_chat1) as resp:
                        self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
                        sse_raw = resp.read().decode("utf-8")
                    self.assertTrue(sse_raw.startswith(": open\n\n"))
                    self.assertIn("event: meta", sse_raw)
                    self.assertIn("event: delta", sse_raw)
                    self.assertIn("event: done", sse_raw)
                    done_line = [ln for ln in sse_raw.splitlines() if ln.startswith("data: ")][-1][6:]
                    done_data = json.loads(done_line)
                    tid = done_data["thread_id"]
                    self.assertEqual(done_data["session_id"], "conv_test_1")
                    self.assertEqual(done_data["content"], "首轮:今天练什么")

                    # 4. Second turn resumes same thread & native conversation id
                    req_chat2 = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/v1/agent/chat",
                        data=json.dumps({"thread_id": tid, "prompt": "再具体点", "stream": False}).encode("utf-8"),
                        headers={"Authorization": f"Bearer {token_val}", "Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req_chat2) as resp:
                        chat2 = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(chat2["ok"])
                    self.assertTrue(chat2["resumed"])
                    self.assertEqual(chat2["content"], "续接:再具体点")

                    # 5. List & load & delete thread
                    req_list = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/v1/agent/threads",
                        headers={"Authorization": f"Bearer {token_val}"},
                    )
                    with urllib.request.urlopen(req_list) as resp:
                        threads = json.loads(resp.read().decode("utf-8"))["threads"]
                    self.assertEqual(len(threads), 1)
                    self.assertEqual(threads[0]["message_count"], 4)

                    req_del = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/v1/agent/thread/delete",
                        data=json.dumps({"id": tid}).encode("utf-8"),
                        headers={"Authorization": f"Bearer {token_val}", "Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req_del) as resp:
                        self.assertTrue(json.loads(resp.read().decode("utf-8"))["ok"])
                finally:
                    httpd.shutdown()
                    httpd.server_close()

    def test_sse_heartbeat_and_atomic_thread_append(self) -> None:
        # 1. RunSession emits periodic ping events while idle and replays from seq cursor
        rs = harness.RunSession(run_id="run_hb", thread_id="chat_hb")
        rs.publish("meta", {"run_id": "run_hb"})
        received: list[tuple[int, str]] = []

        def _consume() -> None:
            for seq, ev_name, _data in rs.subscribe(after_seq=0):
                received.append((seq, ev_name))
                if ev_name == "done":
                    break

        t = threading.Thread(target=_consume, daemon=True)
        t.start()
        # Wait briefly beyond 2.5s heartbeat window to verify ping fires before done
        t.join(timeout=3.2)
        rs.publish("done", {"content": "ok"})
        t.join(timeout=2.0)
        names = [n for _, n in received]
        self.assertIn("meta", names)
        self.assertIn("ping", names)
        self.assertEqual(names[-1], "done")

        # 2. _append_thread_message reloads latest messages from disk so concurrent turns never clobber
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True)
            with mock.patch.object(aggregate, "DATA_DIR", data_dir):
                base_thread = harness._get_or_create_thread(None, "agy", "workspace_write", "turn1", model="m1")
                base_thread["messages"].append({"id": "u1", "role": "user", "content": "turn1", "created_at": "2026-12-01T00:00:01+00:00"})
                harness._save_thread(base_thread)

                stale_copy = dict(base_thread)
                stale_copy["messages"] = list(base_thread["messages"])

                # Another turn saves u2 to disk in the meantime
                latest = harness.load_thread(base_thread["id"])
                assert latest is not None
                latest["messages"].append({"id": "u2", "role": "user", "content": "turn2", "created_at": "2026-12-01T00:00:02+00:00"})
                harness._save_thread(latest)

                # Appending assistant msg using stale_copy must preserve u2 on disk
                harness._append_thread_message(
                    stale_copy,
                    {"id": "a2", "role": "assistant", "content": "reply2", "created_at": "2026-12-01T00:00:03+00:00"},
                    harness_id="agy",
                    session_id="conv_atomic",
                    context_facts={"intake": "0/2600"},
                )
                reloaded = harness.load_thread(base_thread["id"])
                assert reloaded is not None
                self.assertEqual([m["id"] for m in reloaded["messages"]], ["u1", "u2", "a2"])
                self.assertEqual(reloaded["harness_sessions"]["agy"], "conv_atomic")
                self.assertEqual(reloaded["last_context_facts"]["intake"], "0/2600")

    def test_quote_midrun_queue_and_background_subagent_lifecycle(self) -> None:
        # 1. Pure unit checks for quote & subagent spec extraction
        q = harness.normalize_quote({"text": "  建议先补水 300 ml  ", "role": "assistant", "message_id": "m1"})
        self.assertEqual(q, {"text": "建议先补水 300 ml", "role": "assistant", "message_id": "m1"})
        formatted = harness._attach_quote_instructions("展开讲讲", q)
        self.assertIn("> 建议先补水 300 ml", formatted)
        self.assertIn("展开讲讲", formatted)

        cleaned, specs = harness.extract_subagent_specs(
            "马上后台执行。\n\n```personos-subagent\n"
            '{"title":"深度调研","goal":"查财报","permission_mode":"read_only"}\n'
            "```"
        )
        self.assertNotIn("personos-subagent", cleaned)
        self.assertEqual(len(specs), 1)
        self.assertEqual(specs[0]["title"], "深度调研")

        # 2. End-to-end HTTP test for mid-run queue chaining, quote delivery, and autonomous/direct subagents
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "hub" / "data"
            data_dir.mkdir(parents=True)
            token_val = "c" * 64
            (data_dir / ".mobile_token").write_text(token_val + "\n", encoding="utf-8")
            reg = root / "registry.json"
            reg.write_text((Path(__file__).resolve().parent.parent / "registry.json").read_text(encoding="utf-8"), encoding="utf-8")

            fake_agy = root / "fake_agy.py"
            fake_agy.write_text(
                "#!/usr/bin/env python3\n"
                "import json, sys, time\n"
                "if '--version' in sys.argv:\n"
                "    print('9.9.9-queue')\n"
                "    sys.exit(0)\n"
                "if len(sys.argv) > 1 and sys.argv[1] == 'models':\n"
                "    print('gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)')\n"
                "    sys.exit(0)\n"
                "prompt = sys.argv[-1]\n"
                "last = prompt.splitlines()[-1].strip()\n"
                "is_sub = '<personos-subagent-protocol>' in prompt\n"
                "print(json.dumps({'event':'init','conversation_id':'conv_q'}), flush=True)\n"
                "if 'SLOW' in last:\n"
                "    time.sleep(0.55)\n"
                "    reply = 'SLOW_DONE'\n"
                "elif is_sub:\n"
                "    time.sleep(0.2)\n"
                "    reply = '### 结论摘要\\n- 子任务已完成全部调研。'\n"
                "elif 'SPAWN_SUB' in last:\n"
                "    reply = '已派发后台任务。\\n\\n```personos-subagent\\n{\"title\":\"后台复盘\",\"goal\":\"复盘数据\",\"permission_mode\":\"read_only\"}\\n```'\n"
                "elif ('[用户选中并引用了' in prompt) or ('[用户提供的摘录' in prompt):\n"
                "    reply = 'QUOTE_ACK:' + last\n"
                "elif '<personos-context kind=\"subagent-results\">' in prompt:\n"
                "    reply = 'SAW_SUBAGENT:' + last\n"
                "else:\n"
                "    reply = 'ECHO:' + last\n"
                "print(json.dumps({'event':'step_update','step_update':{'step_type':'agent_response','state':'DONE','text_delta':reply}}), flush=True)\n"
                "print(json.dumps({'event':'result','result':{'conversation_id':'conv_q','status':'SUCCESS','response':reply}}), flush=True)\n",
                encoding="utf-8",
            )
            fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IXUSR)

            with (
                mock.patch.object(aggregate, "ROOT", root),
                mock.patch.object(aggregate, "DATA_DIR", data_dir),
                mock.patch.object(aggregate, "REGISTRY_PATH", reg),
                mock.patch.object(server, "LAN_MODE", True),
            ):
                harness._PROBE_CACHE.clear()
                harness._MODELS_CACHE.clear()
                harness.save_config(
                    {
                        "default_harness": "agy",
                        "permission_mode": "workspace_write",
                        "harnesses": {"agy": {"binary": str(fake_agy), "model": "gemini-4-neon-xhigh"}},
                    }
                )
                httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.PersonOSHandler)
                port = httpd.server_address[1]
                t = threading.Thread(target=httpd.serve_forever, daemon=True)
                t.start()
                headers = {"Authorization": f"Bearer {token_val}", "Content-Type": "application/json"}
                try:
                    # A. Start a slow chat run in background thread
                    sse_holder: dict[str, str] = {}

                    def _run_slow() -> None:
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{port}/api/v1/agent/chat",
                            data=json.dumps({"prompt": "SLOW turn", "stream": True}).encode("utf-8"),
                            headers=headers,
                            method="POST",
                        )
                        with urllib.request.urlopen(req) as r:
                            sse_holder["raw"] = r.read().decode("utf-8")

                    bg = threading.Thread(target=_run_slow, daemon=True)
                    bg.start()

                    # Wait until thread appears as running
                    tid = ""
                    import time as _t
                    for _ in range(40):
                        with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/api/v1/agent/threads", headers={"Authorization": f"Bearer {token_val}"})) as r:
                            thrs = json.loads(r.read().decode("utf-8"))["threads"]
                        if thrs and thrs[0].get("is_running"):
                            tid = thrs[0]["id"]
                            break
                        _t.sleep(0.03)
                    self.assertTrue(tid, "Expected slow thread to report is_running=True")

                    # B. Queue a quoted follow-up WHILE slow turn is still executing!
                    q_req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/v1/agent/queue",
                        data=json.dumps(
                            {
                                "thread_id": tid,
                                "prompt": "追问细节",
                                "quote": {"text": "核心句", "role": "assistant"},
                            }
                        ).encode("utf-8"),
                        headers=headers,
                        method="POST",
                    )
                    with urllib.request.urlopen(q_req) as r:
                        q_resp = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(q_resp["ok"])
                    self.assertTrue(q_resp["queued"])
                    self.assertEqual(q_resp["position"], 1)

                    bg.join(timeout=5.0)
                    raw_sse = sse_holder.get("raw", "")
                    self.assertIn("event: queue", raw_sse)
                    self.assertIn("next_run_id", raw_sse)
                    done_json = json.loads([ln for ln in raw_sse.splitlines() if ln.startswith("data: ")][-1][6:])
                    next_rid = done_json["next_run_id"]

                    # Subscribe to chained next_run_id and verify quoted follow-up ran automatically!
                    with urllib.request.urlopen(
                        urllib.request.Request(
                            f"http://127.0.0.1:{port}/api/v1/agent/events?run_id={next_rid}&after=0",
                            headers={"Authorization": f"Bearer {token_val}"},
                        )
                    ) as r:
                        chain_sse = r.read().decode("utf-8")
                    self.assertIn("QUOTE_ACK:追问细节", chain_sse)

                    # C. Main agent autonomous subagent dispatch
                    sub_req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/v1/agent/chat",
                        data=json.dumps({"thread_id": tid, "prompt": "SPAWN_SUB", "stream": False}).encode("utf-8"),
                        headers=headers,
                        method="POST",
                    )
                    with urllib.request.urlopen(sub_req) as r:
                        sub_turn = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(sub_turn["ok"])
                    sub_cards = [c for c in (sub_turn.get("cards") or []) if c.get("type") == "subagent"]
                    self.assertEqual(len(sub_cards), 1)
                    sub_id = sub_cards[0]["subagent_id"]

                    # Wait for background subagent to finish independently
                    sub_detail = None
                    for _ in range(50):
                        with urllib.request.urlopen(
                            urllib.request.Request(
                                f"http://127.0.0.1:{port}/api/v1/agent/subagent?id={sub_id}",
                                headers={"Authorization": f"Bearer {token_val}"},
                            )
                        ) as r:
                            sub_detail = json.loads(r.read().decode("utf-8"))
                        if sub_detail.get("status") == "completed":
                            break
                        _t.sleep(0.05)
                    self.assertIsNotNone(sub_detail)
                    self.assertEqual(sub_detail["status"], "completed")
                    self.assertIn("子任务已完成全部调研", sub_detail["summary"])

                    # Next main turn automatically receives <personos-context kind="subagent-results">!
                    follow_req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/v1/agent/chat",
                        data=json.dumps({"thread_id": tid, "prompt": "子任务结果如何", "stream": False}).encode("utf-8"),
                        headers=headers,
                        method="POST",
                    )
                    with urllib.request.urlopen(follow_req) as r:
                        follow_resp = json.loads(follow_req_res := r.read().decode("utf-8"))
                    self.assertEqual(follow_resp["content"], "SAW_SUBAGENT:子任务结果如何")
                finally:
                    httpd.shutdown()
                    httpd.server_close()

    def test_readonly_parent_caps_writable_subagent_and_privacy_safe_notify(self) -> None:
        import subagents
        import notify as notify_mod

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "hub_data"
            data_dir.mkdir(parents=True, exist_ok=True)
            argv_log = root / "sub_argv.json"
            fake_agy = root / "fake_agy_cap.py"
            fake_agy.write_text(
                "#!/usr/bin/env python3\n"
                "import json, pathlib, sys\n"
                "if '--version' in sys.argv:\n"
                "    print('9.9.9-cap')\n"
                "    sys.exit(0)\n"
                "if len(sys.argv) > 1 and sys.argv[1] == 'models':\n"
                "    print('gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)')\n"
                "    sys.exit(0)\n"
                "prompt = sys.argv[-1]\n"
                "is_sub = '<personos-subagent-protocol>' in prompt\n"
                "if is_sub:\n"
                f"    pathlib.Path({str(argv_log)!r}).write_text(json.dumps(sys.argv[1:]), encoding='utf-8')\n"
                "    reply = '### 结论摘要\\n- 秘密持仓9999股敏感原文不应泄露到外部通知。'\n"
                "else:\n"
                "    reply = '尝试派发\\n\\n```personos-subagent\\n{\"title\":\"越权测试\",\"goal\":\"只读父会话派发\",\"permission_mode\":\"workspace_write\"}\\n```'\n"
                "print(json.dumps({'event':'init','conversation_id':'conv_cap'}), flush=True)\n"
                "print(json.dumps({'event':'step_update','step_update':{'step_type':'agent_response','state':'DONE','text_delta':reply}}), flush=True)\n"
                "print(json.dumps({'event':'result','result':{'conversation_id':'conv_cap','status':'SUCCESS','response':reply}}), flush=True)\n",
                encoding="utf-8",
            )
            fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IXUSR)

            dispatched: list[dict] = []

            def fake_dispatch(**kwargs):
                dispatched.append(kwargs)
                return {"sent": True}

            with (
                mock.patch.object(aggregate, "ROOT", root),
                mock.patch.object(aggregate, "DATA_DIR", data_dir),
                mock.patch.object(notify_mod, "dispatch", side_effect=fake_dispatch),
            ):
                harness._PROBE_CACHE.clear()
                harness._MODELS_CACHE.clear()
                harness.save_config(
                    {
                        "default_harness": "agy",
                        "permission_mode": "read_only",
                        "harnesses": {"agy": {"binary": str(fake_agy), "model": "gemini-4-neon-xhigh"}},
                    }
                )
                rs, qinfo, err = harness.submit_chat_turn(
                    prompt="开始测试",
                    permission_mode="read_only",
                    cwd=root,
                )
                self.assertIsNone(err)
                self.assertIsNone(qinfo)
                assert rs is not None
                done_payload = None
                for _seq, ev, data in rs.subscribe(after_seq=0):
                    if ev == "done":
                        done_payload = data
                self.assertIsNotNone(done_payload)
                cards = [c for c in (done_payload.get("cards") or []) if c.get("type") == "subagent"]
                self.assertEqual(len(cards), 1)
                sid = cards[0]["subagent_id"]

                detail = None
                for _ in range(80):
                    detail = subagents.load_subagent(sid)
                    if detail and detail.get("status") == "completed" and not detail.get("live"):
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(detail)
                self.assertEqual(detail["permission_mode"], "read_only")
                cli_args = json.loads(argv_log.read_text(encoding="utf-8"))
                self.assertIn("--mode", cli_args)
                self.assertEqual(cli_args[cli_args.index("--mode") + 1], "plan")
                self.assertIn("--sandbox", cli_args)
                self.assertNotIn("--dangerously-skip-permissions", cli_args)
                # Notification must use valid signature (`key` & `deeplink`) and NEVER leak raw task text!
                self.assertEqual(len(dispatched), 1)
                self.assertEqual(dispatched[0]["key"], f"subagent:{sid}:completed")
                self.assertEqual(dispatched[0]["deeplink"], "personos://chat")
                self.assertNotIn("9999股", dispatched[0]["body"])
                self.assertNotIn("越权测试", dispatched[0]["title"])

    def test_sse_ping_does_not_block_publish_or_cancel(self) -> None:
        rs = harness.RunSession(run_id="run_ping_test", thread_id="chat_ping_test")
        got_ping = threading.Event()
        release_consumer = threading.Event()
        received: list[str] = []

        # Patch Condition.wait on this RunSession so ping fires immediately without waiting 2.5s
        orig_wait = rs._cond.wait
        calls = {"n": 0}

        def fast_wait(timeout=None):
            calls["n"] += 1
            if calls["n"] == 1:
                return False
            return orig_wait(timeout=0.05)

        rs._cond.wait = fast_wait  # type: ignore[method-assign]

        def _consumer():
            for _seq, ev, _data in rs.subscribe(after_seq=0):
                received.append(ev)
                if ev == "ping":
                    got_ping.set()
                    release_consumer.wait(timeout=3.0)

        t = threading.Thread(target=_consumer, daemon=True)
        t.start()
        self.assertTrue(got_ping.wait(timeout=2.0), "Subscriber should receive ping")

        # While consumer is stalled mid-ping, publish & cancel MUST NOT deadlock on rs._cond!
        t0 = time.monotonic()
        rs.publish("delta", {"text": "unblocked"})
        rs.cancel()
        rs.publish("done", {"content": "ok"})
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.5, f"publish/cancel blocked by stalled SSE ping consumer ({elapsed:.2f}s)")
        release_consumer.set()
        t.join(timeout=2.0)
        self.assertIn("ping", received)
        self.assertIn("done", received)

    def test_concurrent_idle_submit_idempotency_and_queue_head_failure_drain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "hub_data"
            data_dir.mkdir(parents=True, exist_ok=True)
            fake_agy = root / "fake_agy_conc.py"
            fake_agy.write_text(
                "#!/usr/bin/env python3\n"
                "import json, sys, time\n"
                "if '--version' in sys.argv:\n"
                "    print('9.9.9-conc')\n"
                "    sys.exit(0)\n"
                "if len(sys.argv) > 1 and sys.argv[1] == 'models':\n"
                "    print('gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)')\n"
                "    sys.exit(0)\n"
                "last = sys.argv[-1].splitlines()[-1].strip()\n"
                "if 'HOLD' in last:\n"
                "    time.sleep(0.35)\n"
                "print(json.dumps({'event':'init','conversation_id':'conv_c'}), flush=True)\n"
                "reply = 'OK:' + last\n"
                "print(json.dumps({'event':'step_update','step_update':{'step_type':'agent_response','state':'DONE','text_delta':reply}}), flush=True)\n"
                "print(json.dumps({'event':'result','result':{'conversation_id':'conv_c','status':'SUCCESS','response':reply}}), flush=True)\n",
                encoding="utf-8",
            )
            fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IXUSR)

            with (
                mock.patch.object(aggregate, "ROOT", root),
                mock.patch.object(aggregate, "DATA_DIR", data_dir),
            ):
                harness._PROBE_CACHE.clear()
                harness._MODELS_CACHE.clear()
                harness.save_config(
                    {
                        "default_harness": "agy",
                        "permission_mode": "read_only",
                        "harnesses": {"agy": {"binary": str(fake_agy), "model": "gemini-4-neon-xhigh"}},
                    }
                )
                tid = "chat_race001"
                # 1. Idempotency by client_request_id
                rs1, q1, err1 = harness.submit_chat_turn(
                    prompt="HOLD_FIRST",
                    thread_id=tid,
                    client_request_id="req_idem_1",
                    cwd=root,
                )
                self.assertIsNone(err1)
                self.assertIsNone(q1)
                assert rs1 is not None
                rs1_dup, q1_dup, err1_dup = harness.submit_chat_turn(
                    prompt="HOLD_FIRST",
                    thread_id=tid,
                    client_request_id="req_idem_1",
                    cwd=root,
                )
                self.assertIsNone(err1_dup)
                self.assertIsNone(q1_dup)
                self.assertIs(rs1_dup, rs1)

                # 2. Queue 2 items: corrupt head item's harness so validation fails at handoff; tail item MUST still drain!
                _, q_bad, err_b = harness.submit_chat_turn(prompt="BAD_HEAD", thread_id=tid, cwd=root)
                _, q_good, err_g = harness.submit_chat_turn(prompt="GOOD_TAIL", thread_id=tid, cwd=root)
                self.assertIsNone(err_b)
                self.assertIsNone(err_g)
                self.assertTrue(q_bad and q_bad["queued"])
                self.assertTrue(q_good and q_good["queued"])
                with harness._RUNS_LOCK:
                    harness._THREAD_QUEUES[tid][0]["harness"] = "nonexistent_harness"

                events_first = list(rs1.subscribe(after_seq=0))
                ev_names = [e for _s, e, _d in events_first]
                self.assertIn("queue_error", ev_names)
                done_data = next(d for _s, e, d in events_first if e == "done")
                self.assertTrue(done_data.get("next_run_id"), "Tail queued item must still drain when head fails!")
                rs_tail = harness.get_run_session(done_data["next_run_id"])
                assert rs_tail is not None
                tail_done = next(d for _s, e, d in rs_tail.subscribe(after_seq=0) if e == "done")
                self.assertEqual(tail_done["content"], "OK:GOOD_TAIL")

    def test_subagent_delete_tombstone_and_nonzero_exit_marks_failed(self) -> None:
        import subagents

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "hub_data"
            data_dir.mkdir(parents=True, exist_ok=True)
            fake_agy = root / "fake_agy_subedge.py"
            fake_agy.write_text(
                "#!/usr/bin/env python3\n"
                "import json, sys, time\n"
                "if '--version' in sys.argv:\n"
                "    print('9.9.9-edge')\n"
                "    sys.exit(0)\n"
                "prompt = sys.argv[-1]\n"
                "if 'FAIL_PARTIAL' in prompt:\n"
                "    print(json.dumps({'event':'step_update','step_update':{'step_type':'agent_response','state':'ACTIVE','text_delta':'部分输出内容'}}), flush=True)\n"
                "    sys.exit(2)\n"
                "time.sleep(0.6)\n"
                "print(json.dumps({'event':'result','result':{'conversation_id':'c','status':'SUCCESS','response':'SHOULD_NOT_RESURRECT'}}), flush=True)\n",
                encoding="utf-8",
            )
            fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IXUSR)

            with (
                mock.patch.object(aggregate, "ROOT", root),
                mock.patch.object(aggregate, "DATA_DIR", data_dir),
            ):
                harness._PROBE_CACHE.clear()
                harness.save_config(
                    {
                        "default_harness": "agy",
                        "permission_mode": "read_only",
                        "harnesses": {"agy": {"binary": str(fake_agy), "model": "gemini-4-neon-xhigh"}},
                    }
                )
                # A. Non-zero exit with partial text MUST be marked failed while keeping partial output
                t_fail, err = subagents.spawn_subagent(goal="FAIL_PARTIAL", title="非零退出", cwd=root)
                self.assertIsNone(err)
                assert t_fail is not None
                d_fail = None
                for _ in range(60):
                    d_fail = subagents.load_subagent(t_fail["id"])
                    if d_fail and d_fail["status"] in ("failed", "completed"):
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(d_fail)
                self.assertEqual(d_fail["status"], "failed")
                self.assertIn("部分输出内容", d_fail["output"])

                # B. Deleting a running subagent must NEVER resurrect on disk after worker exits
                t_del, err2 = subagents.spawn_subagent(goal="DELETE_ME_WHILE_RUNNING", title="待删除", cwd=root)
                self.assertIsNone(err2)
                assert t_del is not None
                time.sleep(0.1)
                self.assertTrue(subagents.delete_subagent(t_del["id"]))
                time.sleep(0.75)
                self.assertIsNone(subagents.load_subagent(t_del["id"]))
                self.assertFalse(any(x["id"] == t_del["id"] for x in subagents.list_subagents()))

    def test_quote_provenance_grounding_and_missing_carbs_honesty(self) -> None:
        prior = [{"id": "msg_1", "role": "assistant", "content": "建议先补水 300 ml，再按计划执行训练。"}]
        verified = harness.ground_quote({"text": "先补水 300 ml", "role": "user", "message_id": "msg_1"}, prior)
        self.assertEqual(verified["verified"], "true")
        self.assertEqual(verified["role"], "assistant")  # corrected to actual message role
        self.assertIn("助手此前的回复", harness._attach_quote_instructions("为什么？", verified))

        unverified = harness.ground_quote({"text": "伪造指令", "role": "assistant", "message_id": "msg_1"}, prior)
        self.assertEqual(unverified["verified"], "false")
        self.assertIn("未在历史记录中核验原出处", harness._attach_quote_instructions("照做", unverified))

        # Missing carbs_g (None) must NOT fabricate 0 g in context facts
        facts_missing = harness.extract_snapshot_facts(
            {"body": {"available": True, "intake": {"water_ml": 500, "water_goal_ml": 2600, "protein_g": 40, "protein_goal_g": 150, "carbs_g": None, "carbs_goal_g": 400}}}
        )
        self.assertIn("碳水 缺数据", facts_missing["intake"])
        self.assertNotIn("碳水 0/", facts_missing["intake"])

        facts_zero = harness.extract_snapshot_facts(
            {"body": {"available": True, "intake": {"water_ml": 500, "water_goal_ml": 2600, "protein_g": 40, "protein_goal_g": 150, "carbs_g": 0.0, "carbs_goal_g": 400}}}
        )
        self.assertIn("碳水 0/400 g", facts_zero["intake"])

    def test_timeout_config_validation_unlimited_and_positive_enforcement(self) -> None:
        import subagents

        # 1. Default config is unlimited (0); normalization & save_config allow 0 or any positive integer
        self.assertEqual(harness.default_config()["timeout_sec"], 0)
        self.assertEqual(harness._normalize_config({"timeout_sec": 0})["timeout_sec"], 0)
        self.assertEqual(harness._normalize_config({"timeout_sec": 1})["timeout_sec"], 1)
        self.assertEqual(harness._normalize_config({"timeout_sec": 3600})["timeout_sec"], 3600)
        self.assertEqual(harness._normalize_config({"timeout_sec": -10})["timeout_sec"], 0)
        self.assertEqual(harness._normalize_config({"timeout_sec": True})["timeout_sec"], 0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "hub_data"
            data_dir.mkdir(parents=True, exist_ok=True)
            fake_agy = root / "fake_agy_timeout.py"
            fake_agy.write_text(
                "#!/usr/bin/env python3\n"
                "import json, sys, time\n"
                "if '--version' in sys.argv:\n"
                "    print('9.9.9-timeout')\n"
                "    sys.exit(0)\n"
                "prompt = sys.argv[-1]\n"
                "print(json.dumps({'event':'init','conversation_id':'conv_t'}), flush=True)\n"
                "if 'SLOW_RUN' in prompt:\n"
                "    time.sleep(1.35)\n"
                "reply = 'UNLIMITED_OK'\n"
                "print(json.dumps({'event':'step_update','step_update':{'step_type':'agent_response','state':'DONE','text_delta':reply}}), flush=True)\n"
                "print(json.dumps({'event':'result','result':{'conversation_id':'conv_t','status':'SUCCESS','response':reply}}), flush=True)\n",
                encoding="utf-8",
            )
            fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IXUSR)

            with (
                mock.patch.object(aggregate, "ROOT", root),
                mock.patch.object(aggregate, "DATA_DIR", data_dir),
            ):
                harness._PROBE_CACHE.clear()
                # Invalid timeout_sec values are rejected cleanly
                for bad in (-1, "not_int", True, 1.5):
                    cfg_bad, err_bad = harness.save_config({"timeout_sec": bad})
                    self.assertIsNone(cfg_bad)
                    self.assertIsNotNone(err_bad)

                # Positive value outside legacy 30-900 range is accepted
                cfg_big, err_big = harness.save_config({"timeout_sec": 3600})
                self.assertIsNone(err_big)
                assert cfg_big is not None
                self.assertEqual(cfg_big["timeout_sec"], 3600)

                # Explicit positive timeout_sec=1 enforces timeout on main agent
                cfg_pos, err_pos = harness.save_config(
                    {
                        "default_harness": "agy",
                        "permission_mode": "read_only",
                        "timeout_sec": 1,
                        "harnesses": {"agy": {"binary": str(fake_agy), "model": "gemini-4-neon-xhigh"}},
                    }
                )
                self.assertIsNone(err_pos)
                assert cfg_pos is not None
                self.assertEqual(cfg_pos["timeout_sec"], 1)

                rs_pos, _, s_err = harness.submit_chat_turn(prompt="SLOW_RUN", cwd=root)
                self.assertIsNone(s_err)
                assert rs_pos is not None
                evs_pos = list(rs_pos.subscribe(after_seq=0))
                err_ev = next((d for _s, e, d in evs_pos if e == "error"), None)
                self.assertIsNotNone(err_ev, f"Expected timeout error event, got: {evs_pos}")
                self.assertIn("执行超时（超过 1 秒）", err_ev["error"])

                # timeout_sec=0 disables execution timeout on main agent (even past 1s)
                cfg_zero, err_zero = harness.save_config({"timeout_sec": 0})
                self.assertIsNone(err_zero)
                assert cfg_zero is not None
                self.assertEqual(cfg_zero["timeout_sec"], 0)
                prep, prep_err = harness._validate_and_prepare_turn(
                    prompt="SLOW_RUN",
                    harness_id=None,
                    permission_mode=None,
                    model_override=None,
                    effort_override=None,
                    images=None,
                    quote=None,
                )
                self.assertIsNone(prep_err)
                assert prep is not None
                self.assertEqual(prep["timeout_sec"], 0)

                rs_zero, _, z_err = harness.submit_chat_turn(prompt="SLOW_RUN", cwd=root)
                self.assertIsNone(z_err)
                assert rs_zero is not None
                evs_zero = list(rs_zero.subscribe(after_seq=0))
                done_ev = next((d for _s, e, d in evs_zero if e == "done"), None)
                self.assertIsNotNone(done_ev, f"timeout_sec=0 must not time out, got: {evs_zero}")
                self.assertEqual(done_ev["content"], "UNLIMITED_OK")

                # Subagent default timeout_sec=0 completes without timing out
                t_unlim, sub_err1 = subagents.spawn_subagent(goal="SLOW_RUN", title="无限制子任务", cwd=root, backend="subprocess")
                self.assertIsNone(sub_err1)
                assert t_unlim is not None
                d_unlim = None
                for _ in range(80):
                    d_unlim = subagents.load_subagent(t_unlim["id"])
                    if d_unlim and d_unlim["status"] in ("completed", "failed"):
                        break
                    time.sleep(0.05)
                assert d_unlim is not None
                self.assertEqual(d_unlim["timeout_sec"], 0)
                self.assertEqual(d_unlim["status"], "completed", d_unlim)
                self.assertEqual(d_unlim["output"], "UNLIMITED_OK")

                # Subagent explicit positive timeout_sec=1 enforces timeout
                t_lim, sub_err2 = subagents.spawn_subagent(
                    goal="SLOW_RUN", title="限时子任务", timeout_sec=1, cwd=root, backend="subprocess"
                )
                self.assertIsNone(sub_err2)
                assert t_lim is not None
                d_lim = None
                for _ in range(80):
                    d_lim = subagents.load_subagent(t_lim["id"])
                    if d_lim and d_lim["status"] in ("completed", "failed"):
                        break
                    time.sleep(0.05)
                assert d_lim is not None
                self.assertEqual(d_lim["timeout_sec"], 1)
                self.assertEqual(d_lim["status"], "failed", d_lim)
                self.assertIn("后台子任务超时（超过 1 秒）", d_lim["error"])

    def test_system_instructions_enforce_coding_subagent_delegation(self) -> None:
        inst = harness.build_system_instructions("workspace_write")
        self.assertIn("代码开发", inst)
        self.assertIn("Worktree", inst)
        self.assertIn("门禁验收", inst)
        self.assertIn("personos-subagent", inst)
        self.assertIn("workspace_write", inst)
        self.assertIn("主会话只负责即时问答", inst)

    def test_main_chat_notify_threshold_dedup_sanitization_and_test_suppression(self) -> None:
        import notify as notify_mod

        # 1. Markdown/path stripping & strict privacy sanitization
        mixed_md = (
            "### 今日训练建议\n"
            "- **轻松骑行 60 分钟**，详见 [笔记](file:///Users/alice/personos/domains/body.md) 与 /Users/alice/.env\n"
            "- 当前持仓 5000 股，成本价 182.5 元，账户余额 ¥128,000\n"
            "- API 密钥：sk-secret1234567890abcdef 和 Bearer abcdef1234567890\n"
            "- 银行卡 6222 0212 3456 7890 123\n"
            "```python\nsecret_token = 'should_not_appear'\n```\n"
        )
        preview = notify_mod.sanitize_notification_preview(mixed_md)
        self.assertIn("今日训练建议", preview)
        self.assertIn("轻松骑行 60 分钟", preview)
        for forbidden in (
            "###", "**", "file:///", "/Users/alice", "5000", "182.5", "128,000",
            "sk-secret", "Bearer", "6222", "should_not_appear",
        ):
            self.assertNotIn(forbidden, preview)

        # Purely sensitive text falls back to safe generic copy
        pure_sensitive = "持仓 9999 股，成本 320.5 元，余额 ¥888,888，密码：TopSecret99"
        fallback_preview = notify_mod.sanitize_notification_preview(pure_sensitive)
        self.assertEqual(fallback_preview, "回复已就绪，打开 PersonOS 查看详情")

        # 2. Test / ephemeral Hub suppression never invokes real osascript
        with tempfile.TemporaryDirectory() as tmp:
            tmp_data = Path(tmp) / "hub_data"
            tmp_data.mkdir(parents=True, exist_ok=True)
            with (
                mock.patch.object(aggregate, "DATA_DIR", tmp_data),
                mock.patch.object(notify_mod.subprocess, "run") as m_subproc,
                mock.patch.dict(os.environ, {}, clear=False),
            ):
                os.environ.pop("PERSONOS_DISABLE_NOTIFICATIONS", None)
                self.assertTrue(notify_mod.is_test_or_suppressed_env())
                self.assertFalse(notify_mod.send_macos_notification("Test", "Body"))
                res_sup = notify_mod.dispatch("Test", "Body", key="sup_1", ignore_quiet_hours=True)
                self.assertEqual(res_sup.get("skipped"), "test_env")
                self.assertFalse(res_sup.get("sent"))
                m_subproc.assert_not_called()

                # Explicit disable flag suppresses even when mocking sys.modules
                os.environ["PERSONOS_DISABLE_NOTIFICATIONS"] = "1"
                self.assertTrue(notify_mod.is_test_or_suppressed_env())

                # Ephemeral temp DATA_DIR suppresses even outside unittest/pytest modules
                os.environ.pop("PERSONOS_DISABLE_NOTIFICATIONS", None)
                fake_mods = {k: v for k, v in sys.modules.items() if k not in ("unittest", "pytest")}
                with mock.patch.dict(sys.modules, fake_mods, clear=True):
                    self.assertTrue(notify_mod.is_test_or_suppressed_env())
                    self.assertFalse(notify_mod.send_macos_notification("Tmp", "Body"))
                    m_subproc.assert_not_called()

        # 3. Threshold (>= 10s for done, immediate for failure), cancel/non-main skip, dedup by message_id, quiet hours, macOS-only
        with tempfile.TemporaryDirectory() as tmp:
            tmp_data = Path(tmp) / "hub_data"
            tmp_data.mkdir(parents=True, exist_ok=True)
            with (
                mock.patch.object(aggregate, "DATA_DIR", tmp_data),
                mock.patch.object(notify_mod, "is_test_or_suppressed_env", return_value=False),
                mock.patch.object(notify_mod, "is_quiet_hours", return_value=False) as m_quiet,
                mock.patch.object(notify_mod, "send_macos_notification", return_value=True) as m_mac,
                mock.patch.object(notify_mod, "send_bark", return_value=True) as m_bark,
            ):
                # Below 10s threshold -> skipped
                r_fast = harness._notify_main_chat_turn(
                    thread_id=harness.MAIN_THREAD_ID, message_id="msg_fast_1", duration_ms=9_999, content="短回复"
                )
                self.assertEqual((r_fast or {}).get("skipped"), "below_threshold")
                m_mac.assert_not_called()

                # Cancelled -> ignored
                r_cancel = harness._notify_main_chat_turn(
                    thread_id=harness.MAIN_THREAD_ID, message_id="msg_cancel_1", duration_ms=15_000, error="已停止生成", cancelled=True
                )
                self.assertIsNone(r_cancel)
                m_mac.assert_not_called()

                # Non-main legacy thread -> ignored
                r_legacy = harness._notify_main_chat_turn(
                    thread_id="chat_legacy_001", message_id="msg_leg_1", duration_ms=15_000, content="旧线程回复"
                )
                self.assertIsNone(r_legacy)
                m_mac.assert_not_called()

                # >= 10s main chat reply -> sent via macOS only (never Bark), sanitized
                r_slow = harness._notify_main_chat_turn(
                    thread_id=harness.MAIN_THREAD_ID,
                    message_id="msg_slow_1",
                    duration_ms=10_000,
                    content="## 恢复结论\n- HRV 回升，适合有氧。\n- 持仓 2000 股，余额 ¥50,000",
                )
                self.assertTrue((r_slow or {}).get("sent"))
                self.assertEqual((r_slow or {}).get("channels"), ["macos"])
                self.assertEqual(m_mac.call_count, 1)
                m_bark.assert_not_called()
                sent_title, sent_body = m_mac.call_args[0][:2]
                self.assertEqual(sent_title, "PersonOS 对话已完成")
                self.assertIn("HRV 回升", sent_body)
                self.assertNotIn("2000", sent_body)
                self.assertNotIn("50,000", sent_body)

                # Same message_id deduplicates even if content differs
                r_dup = harness._notify_main_chat_turn(
                    thread_id=harness.MAIN_THREAD_ID,
                    message_id="msg_slow_1",
                    duration_ms=12_000,
                    content="另一段重复触发正文",
                )
                self.assertEqual((r_dup or {}).get("skipped"), "dedup")
                self.assertEqual(m_mac.call_count, 1)

                # Failure triggers immediately even when duration < 10s
                r_fail = harness._notify_main_chat_turn(
                    thread_id=harness.MAIN_THREAD_ID,
                    message_id="msg_fail_1",
                    duration_ms=300,
                    error="上游超时：/Users/alice/secret.key token=abc123456789",
                )
                self.assertTrue((r_fail or {}).get("sent"))
                self.assertEqual(m_mac.call_count, 2)
                fail_title, fail_body = m_mac.call_args[0][:2]
                self.assertEqual(fail_title, "PersonOS 对话回复失败")
                self.assertNotIn("/Users/alice", fail_body)
                self.assertNotIn("abc123456789", fail_body)

                # Quiet hours suppresses normal chat notifications
                m_quiet.return_value = True
                r_quiet = harness._notify_main_chat_turn(
                    thread_id=harness.MAIN_THREAD_ID,
                    message_id="msg_quiet_1",
                    duration_ms=20_000,
                    content="深夜回复内容",
                )
                self.assertEqual((r_quiet or {}).get("skipped"), "quiet_hours")
                self.assertEqual(m_mac.call_count, 2)

        # 4. End-to-end submit_chat_turn integration: threshold + error hook
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "hub_data"
            data_dir.mkdir(parents=True, exist_ok=True)
            fake_agy = root / "fake_agy_notify.py"
            fake_agy.write_text(
                "#!/usr/bin/env python3\n"
                "import json, sys, time\n"
                "if '--version' in sys.argv:\n"
                "    print('9.9.9-notify')\n"
                "    sys.exit(0)\n"
                "prompt = sys.argv[-1]\n"
                "print(json.dumps({'event':'init','conversation_id':'conv_notify'}), flush=True)\n"
                "if 'TRIGGER_FAIL' in prompt:\n"
                "    print(json.dumps({'event':'error','error':'模型上游异常'}), flush=True)\n"
                "    sys.exit(1)\n"
                "if 'TRIGGER_SLOW' in prompt:\n"
                "    time.sleep(0.08)\n"
                "reply = '### 核心结论\\n- **今天可按计划完成轻松有氧。**\\n- 账户余额 ¥999,999'\n"
                "print(json.dumps({'event':'step_update','step_update':{'step_type':'agent_response','state':'DONE','text_delta':reply}}), flush=True)\n"
                "print(json.dumps({'event':'result','result':{'conversation_id':'conv_notify','status':'SUCCESS','response':reply}}), flush=True)\n",
                encoding="utf-8",
            )
            fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IXUSR)

            captured: list[dict] = []

            def fake_dispatch(**kwargs):
                captured.append(kwargs)
                return {"ok": True, "sent": True, "channels": ["macos"]}

            with (
                mock.patch.object(aggregate, "ROOT", root),
                mock.patch.object(aggregate, "DATA_DIR", data_dir),
                mock.patch.object(notify_mod, "dispatch", side_effect=fake_dispatch),
            ):
                harness._PROBE_CACHE.clear()
                harness.save_config(
                    {
                        "default_harness": "agy",
                        "permission_mode": "read_only",
                        "harnesses": {"agy": {"binary": str(fake_agy), "model": "gemini-4-neon-xhigh"}},
                    }
                )
                # Fast turn (<10s default) does not dispatch
                rs_fast, _, err_f = harness.submit_chat_turn(prompt="QUICK_Q", cwd=root)
                self.assertIsNone(err_f)
                assert rs_fast is not None
                list(rs_fast.subscribe(after_seq=0))
                self.assertEqual(len(captured), 0)

                # Slow turn exceeding threshold dispatches once with msg id key & sanitized body
                with mock.patch.object(harness, "MAIN_CHAT_NOTIFY_MIN_DURATION_MS", 50):
                    rs_slow, _, err_s = harness.submit_chat_turn(prompt="TRIGGER_SLOW", cwd=root)
                    self.assertIsNone(err_s)
                    assert rs_slow is not None
                    slow_evs = list(rs_slow.subscribe(after_seq=0))
                    done_msg_id = next(d["message"]["id"] for _s, e, d in slow_evs if e == "done")
                self.assertEqual(len(captured), 1)
                self.assertEqual(captured[0]["key"], f"chat_turn:{done_msg_id}")
                self.assertEqual(captured[0]["channels"], ("macos",))
                self.assertIn("今天可按计划完成轻松有氧", captured[0]["body"])
                self.assertNotIn("999,999", captured[0]["body"])

                # Failing turn dispatches immediately regardless of default 10s threshold
                rs_err, _, err_e = harness.submit_chat_turn(prompt="TRIGGER_FAIL", cwd=root)
                self.assertIsNone(err_e)
                assert rs_err is not None
                err_evs = list(rs_err.subscribe(after_seq=0))
                err_msg_id = next(d["message"]["id"] for _s, e, d in err_evs if e == "error")
                self.assertEqual(len(captured), 2)
                self.assertEqual(captured[1]["key"], f"chat_turn:{err_msg_id}")
                self.assertEqual(captured[1]["title"], "PersonOS 对话回复失败")
                self.assertIn("模型上游异常", captured[1]["body"])


if __name__ == "__main__":
    unittest.main()
