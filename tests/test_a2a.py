#!/usr/bin/env python3
"""Unit & integration tests for Persona-style A2A engine, Herdr driver, and personos-tool CLI."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
HUB_DIR = ROOT / "hub"
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

import a2a  # noqa: E402
import aggregate  # noqa: E402
import harness  # noqa: E402
import herdr_driver  # noqa: E402
import server  # noqa: E402
import subagents  # noqa: E402


def _make_exec(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IRUSR)
    return path


class TestPersonaA2AAndHerdr(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="personos-a2a-test-")
        self.tmp_dir = Path(self._tmp.name)
        self._orig_data_dir = aggregate.DATA_DIR
        self._orig_herdr_disable = os.environ.get("PERSONOS_HERDR_DISABLE")
        os.environ["PERSONOS_HERDR_DISABLE"] = "1"
        aggregate.DATA_DIR = self.tmp_dir
        herdr_driver.invalidate_status_cache()
        harness._PROBE_CACHE.clear()
        harness._MODELS_CACHE.clear()

    def tearDown(self) -> None:
        with a2a._DELIVERY_LOCK:
            for ev in list(a2a._ACTIVE_WATCHERS.values()):
                ev.set()
            a2a._ACTIVE_WATCHERS.clear()
        aggregate.DATA_DIR = self._orig_data_dir
        if self._orig_herdr_disable is None:
            os.environ.pop("PERSONOS_HERDR_DISABLE", None)
        else:
            os.environ["PERSONOS_HERDR_DISABLE"] = self._orig_herdr_disable
        herdr_driver.invalidate_status_cache()
        self._tmp.cleanup()

    def test_envelope_and_first_line_directive_parser(self) -> None:
        env = a2a.render_a2a_envelope(
            task_id="a2a_abc12345",
            sender="chat_parent1",
            state="queued",
            text="请核对训练日志",
            is_request=True,
            tool_path="/Users/demo/Mobile Documents/personos/scripts/personos-tool",
        )
        self.assertIn("PersonOS A2A 任务 a2a_abc12345", env)
        self.assertIn('"/Users/demo/Mobile Documents/personos/scripts/personos-tool"', env)
        self.assertIn("A2A a2a_abc12345 input_required", env)
        self.assertIn("请核对训练日志", env)

        tid, directive, body = a2a.parse_a2a_reply_directive(
            "A2A a2a_abc12345 input_required\n请确认是否包含上周的恢复骑？",
            expected_task_id="a2a_abc12345",
        )
        self.assertEqual(tid, "a2a_abc12345")
        self.assertEqual(directive, "input_required")
        self.assertIn("恢复骑", body)

        tid2, dir2, body2 = a2a.parse_a2a_reply_directive(
            "A2A a2a_abc12345 answer\n包含上周恢复骑。",
        )
        self.assertEqual((tid2, dir2, body2), ("a2a_abc12345", "answer", "包含上周恢复骑。"))

        # Mismatched expected task ID or ordinary text returns None directive
        self.assertEqual(
            a2a.parse_a2a_reply_directive("A2A a2a_other999 failed\nerr", expected_task_id="a2a_abc12345")[1],
            None,
        )
        self.assertEqual(a2a.parse_a2a_reply_directive("这是普通完成结果")[1], None)

    def test_herdr_driver_parsing_and_safe_pane_ownership(self) -> None:
        sample_status = (
            "client:\n"
            "  version: 0.9.5\n"
            "server:\n"
            "  status: running\n"
            "  version: 0.9.5\n"
            "  endpoint_compatible: yes\n"
            "  socket: /tmp/herdr.sock\n"
        )
        parsed = herdr_driver._parse_status_text(sample_status)
        self.assertTrue(parsed["running"])
        self.assertEqual(parsed["server_version"], "0.9.5")

        self.assertEqual(herdr_driver.make_safe_agent_name("123 Bad Name!"), "pos_123_bad_name")
        cl_ro = herdr_driver.build_interactive_agent_args("claude", permission_mode="read_only")
        self.assertIn("--permission-mode", cl_ro)
        self.assertIn("dontAsk", cl_ro)
        self.assertNotIn("plan", cl_ro)
        self.assertIn("read-only", herdr_driver.build_interactive_agent_args("codex", permission_mode="read_only"))
        self.assertIn("workspace-write", herdr_driver.build_interactive_agent_args("codex", permission_mode="workspace_write"))

        # Unmanaged panes must NEVER be closed by PersonOS
        ok, err = herdr_driver.stop_managed_pane("w11:p99")
        self.assertFalse(ok)
        self.assertEqual(err, "refused_unmanaged_pane")

        # Managed pane spawn uses --no-focus and records ownership
        calls: list[list[str]] = []

        def fake_run_json(args: list[str], *, timeout: float = 10.0):
            calls.append(args)
            if args[:2] == ["workspace", "list"]:
                return {"result": {"workspaces": []}}, None
            if args[:2] == ["workspace", "create"]:
                return {"result": {"workspace": {"workspace_id": "w99"}}}, None
            if args[:2] == ["tab", "create"]:
                return {"result": {"tab": {"tab_id": "w99:t1"}, "root_pane": {"pane_id": "w99:p1", "terminal_id": "term-99"}}}, None
            if args[:2] == ["agent", "start"]:
                return {"result": {"agent": {"pane_id": "w99:p1", "terminal_id": "term-99", "workspace_id": "w99"}}}, None
            if args[:2] == ["agent", "list"]:
                return {"result": {"agents": [{"pane_id": "w99:p1", "terminal_id": "term-99", "workspace_id": "w99", "agent": "codex", "name": "pos_test_1", "status": "idle"}]}}, None
            if args[:2] == ["pane", "close"]:
                return {"result": {"closed": True}}, None
            return {}, None

        with mock.patch.object(herdr_driver, "is_available", return_value=True), \
             mock.patch.object(herdr_driver, "_run_herdr_json", side_effect=fake_run_json), \
             mock.patch.object(herdr_driver, "_run_herdr", return_value=(0, "", "")):
            info, spawn_err = herdr_driver.spawn_managed_agent(
                name="pos_test_1",
                harness_id="codex",
                cwd=self.tmp_dir,
                permission_mode="read_only",
                label="test-sub",
                task_id="a2a_123456",
            )
            self.assertIsNone(spawn_err)
            assert info is not None
            self.assertEqual(info["pane_id"], "w99:p1")
            self.assertTrue(herdr_driver.is_managed_pane("w99:p1"))
            # Every workspace/tab creation must pass --no-focus
            ws_create = next(c for c in calls if c[:2] == ["workspace", "create"])
            tab_create = next(c for c in calls if c[:2] == ["tab", "create"])
            self.assertIn("--no-focus", ws_create)
            self.assertIn("--no-focus", tab_create)

            closed_ok, close_err = herdr_driver.stop_managed_pane("w99:p1")
            self.assertTrue(closed_ok)
            self.assertIsNone(close_err)
            self.assertFalse(herdr_driver.is_managed_pane("w99:p1"))

    def test_sessions_discovery_excludes_subagents_and_reads_bounded_transcript(self) -> None:
        # Persist one regular thread
        th = harness._get_or_create_thread("chat_alpha1", "agy", "read_only", "分析周报")
        harness._append_thread_message(
            th,
            {"id": "m1", "role": "user", "content": "请总结本周体能数据", "created_at": harness._now_iso()},
        )
        harness._append_thread_message(
            th,
            {
                "id": "m2",
                "role": "assistant",
                "content": "本周骑行总负荷稳定，HRV 处于绿灯区间。",
                "steps": [{"id": "s1", "tool": "read_file", "label": "读取文件 · snapshot.json", "state": "done"}],
                "harness": "agy",
                "created_at": harness._now_iso(),
            },
        )

        mock_herdr_agents = [
            {
                "pane_id": "w11:p2",
                "workspace_id": "w11",
                "tab_id": "w11:t2",
                "agent": "codex",
                "name": "reviewer",
                "status": "idle",
                "cwd": str(self.tmp_dir),
                "title": "reviewer",
                "focused": True,
                "session_id": "herdr:w11:p2",
                "aliases": ["herdr:reviewer", "w11:p2"],
                "managed": False,
            },
            {
                "pane_id": "w99:p1",
                "workspace_id": "w99",
                "tab_id": "w99:t1",
                "agent": "claude",
                "name": "pos_sub1",
                "status": "working",
                "cwd": str(self.tmp_dir),
                "title": "sub",
                "focused": False,
                "session_id": "herdr:w99:p1",
                "aliases": ["herdr:pos_sub1", "w99:p1"],
                "managed": True,  # Managed subagent MUST be excluded from peer discovery
            },
        ]

        with mock.patch.object(herdr_driver, "is_available", return_value=True), \
             mock.patch.object(herdr_driver, "list_agents", return_value=mock_herdr_agents), \
             mock.patch.object(herdr_driver, "read_agent", return_value=("Codex review output OK", None)):
            res = a2a.a2a_sessions(presets=True, caller_session_id="chat_other9")
            self.assertTrue(res["ok"])
            sids = [s["session_id"] for s in res["sessions"]]
            self.assertIn("herdr:w11:p2", sids)
            self.assertIn("chat_alpha1", sids)
            self.assertNotIn("herdr:w99:p1", sids)
            self.assertTrue(res.get("computers"))

            # Read thread transcript
            r_th = a2a.a2a_read(session_id="chat_alpha1", turns=2)
            self.assertTrue(r_th["ok"])
            self.assertIn("读取文件 · snapshot.json", r_th["transcript"])
            self.assertIn("HRV 处于绿灯区间", r_th["transcript"])

            # Read Herdr agent by alias (`herdr:reviewer` -> `herdr:w11:p2`)
            r_hd = a2a.a2a_read(session_id="herdr:reviewer", turns=2)
            self.assertTrue(r_hd["ok"])
            self.assertEqual(r_hd["session_id"], "herdr:w11:p2")
            self.assertIn("Codex review output OK", r_hd["transcript"])

    def test_fifo_queue_idempotency_and_undelivered_report_clearing(self) -> None:
        # Persist an authorized workspace_write sender thread so peer delegation is permitted
        main_th = harness._get_or_create_thread("chat_main1", "agy", "workspace_write", "主会话")
        harness._save_thread(main_th)

        mock_peer = {
            "pane_id": "w11:p5",
            "workspace_id": "w11",
            "tab_id": "w11:t5",
            "agent": "codex",
            "name": "worker1",
            "status": "idle",
            "cwd": str(self.tmp_dir),
            "title": "worker1",
            "focused": False,
            "session_id": "herdr:w11:p5",
            "aliases": ["herdr:worker1", "w11:p5"],
            "managed": False,
        }
        delivered_calls: list[tuple[str, str]] = []

        def fake_deliver(task_id: str, pane_id: str, envelope: str, message_id: str, *, is_answer: bool = False):
            delivered_calls.append((task_id, pane_id))
            with a2a._A2A_LOCK:
                t = a2a._load_task_unlocked(task_id)
                assert t is not None
                t["state"] = "running"
                t["waiting_since"] = None
                t["waiting_reason"] = None
                a2a._save_task_unlocked(t)

        with mock.patch.object(herdr_driver, "is_available", return_value=True), \
             mock.patch.object(herdr_driver, "list_agents", return_value=[mock_peer]), \
             mock.patch.object(a2a, "_deliver_to_herdr_pane", side_effect=fake_deliver):
            r1 = a2a.a2a_send(
                {"session_id": "herdr:w11:p5", "message_id": "req-001", "text": "第一个任务"},
                caller_session_id="chat_main1",
                caller_permission_mode="workspace_write",
            )
            self.assertTrue(r1["ok"], r1)
            self.assertFalse(r1["queued"])
            t1 = r1["task_id"]
            self.assertEqual(len(delivered_calls), 1)

            # Exact idempotent replay with same message_id returns prior task without re-sending
            r1_dup = a2a.a2a_send(
                {"session_id": "herdr:w11:p5", "message_id": "req-001", "text": "第一个任务"},
                caller_session_id="chat_main1",
                caller_permission_mode="workspace_write",
            )
            self.assertTrue(r1_dup["ok"])
            self.assertTrue(r1_dup.get("idempotent_replay"))
            self.assertEqual(r1_dup["task_id"], t1)
            self.assertEqual(len(delivered_calls), 1)

            # Conflicting payload with same message_id rejected
            r1_conflict = a2a.a2a_send(
                {"session_id": "herdr:w11:p5", "message_id": "req-001", "text": "不同内容"},
                caller_session_id="chat_main1",
                caller_permission_mode="workspace_write",
            )
            self.assertFalse(r1_conflict["ok"])
            self.assertEqual(r1_conflict["error"], "message_id_conflict")

            # Second send to same busy peer enters FIFO queue (does not mark peer as subagent!)
            r2 = a2a.a2a_send(
                {"session_id": "herdr:w11:p5", "message_id": "req-002", "text": "第二个排队任务"},
                caller_session_id="chat_main1",
                caller_permission_mode="workspace_write",
            )
            self.assertTrue(r2["ok"], r2)
            self.assertTrue(r2["queued"])
            t2 = r2["task_id"]
            self.assertFalse(r2["task"]["is_subagent"])
            self.assertEqual(r2["task"]["waiting_reason"], "queued_behind_active_task")

            # Third send to test undelivered clearing via `a2a_report`
            r3 = a2a.a2a_send(
                {"session_id": "herdr:w11:p5", "message_id": "req-003", "text": "第三个待清理任务"},
                caller_session_id="chat_main1",
                caller_permission_mode="workspace_write",
            )
            t3 = r3["task_id"]
            bad_prog = a2a.a2a_report(
                task_id=t3,
                status="progress",
                message_id="rep-bad",
                text="working",
                caller_session_id="herdr:w11:p5",
            )
            self.assertFalse(bad_prog["ok"])
            self.assertIn("task_undelivered", bad_prog["error"])

            clear_ok = a2a.a2a_report(
                task_id=t3,
                status="failed",
                message_id="rep-clear",
                text="不再需要",
                caller_session_id="herdr:w11:p5",
            )
            self.assertTrue(clear_ok["ok"], clear_ok)
            self.assertEqual(clear_ok["task"]["state"], "failed")

            # Completing t1 automatically drains t2 from FIFO!
            done1 = a2a.a2a_report(
                task_id=t1,
                status="completed",
                message_id="rep-done1",
                text="任务1完成",
                caller_session_id="herdr:w11:p5",
            )
            self.assertTrue(done1["ok"], done1)
            self.assertEqual(len(delivered_calls), 2)
            self.assertEqual(delivered_calls[1][0], t2)

    def test_permission_capping_depth_limit_and_input_required_roundtrip(self) -> None:
        # Fake agy CLI that asks `A2A <task_id> input_required` on turn 1, then finishes on resumed turn 2!
        fake_cli = _make_exec(
            self.tmp_dir / "fake_a2a_agy.py",
            r"""#!/usr/bin/env python3
import json, os, sys

args = sys.argv[1:]
if "--version" in args:
    print("2.0.0-test")
    sys.exit(0)
if args and args[0] == "models":
    print("gemini-4-neon-high\tGemini 4 Neon (High)")
    sys.exit(0)

prompt = args[-1] if args else ""
resumed = "--conversation" in args
task_id = os.environ.get("PERSONOS_A2A_TASK_ID", "")
pmode = os.environ.get("PERSONOS_A2A_PERMISSION_MODE", "")

print(json.dumps({"event": "init", "conversation_id": "conv_a2a_rt_1"}), flush=True)
if not resumed:
    reply = f"A2A {task_id} input_required\n请确认统计周期是 7 天还是 30 天？（当前权限={pmode}）"
else:
    reply = f"### 结论摘要\n收到补充回答，已完成分析（{prompt.splitlines()[-1]}）。"

print(json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE", "text_delta": reply}}), flush=True)
print(json.dumps({"event": "result", "result": {"conversation_id": "conv_a2a_rt_1", "status": "SUCCESS", "response": reply}}), flush=True)
""",
        )

        harness.save_config(
            {
                "default_harness": "agy",
                "permission_mode": "workspace_write",
                "harnesses": {"agy": {"enabled": True, "binary": str(fake_cli), "model": "gemini-4-neon-high"}},
            }
        )

        # Create a strictly read-only parent thread
        ro_thread = harness._get_or_create_thread("chat_ro_parent", "agy", "read_only", "只读父会话")
        harness._save_thread(ro_thread)

        # Depth-1 guard rejects subagent spawning another subagent
        depth_err = a2a.a2a_send(
            {"cwd": str(self.tmp_dir), "message_id": "m_depth", "text": "递归派发"},
            caller_session_id="sub_abc12345",
            caller_permission_mode="workspace_write",
        )
        self.assertFalse(depth_err["ok"])
        self.assertIn("subagent_depth_limit", depth_err["error"])

        # Launch requesting `workspace_write` from `read_only` parent MUST be capped to `read_only`
        launch = a2a.a2a_send(
            {
                "cwd": str(self.tmp_dir),
                "launcher": "agy",
                "permission_mode": "workspace_write",
                "message_id": "m_launch_1",
                "text": "请统计近期训练量",
                "title": "训练量统计",
            },
            caller_session_id="chat_ro_parent",
            caller_permission_mode="workspace_write",
        )
        self.assertTrue(launch["ok"], launch)
        self.assertEqual(launch["task"]["permission_mode"], "read_only")
        tid = launch["task_id"]
        sid = launch["subagent_id"]

        # Wait for turn 1 to transition into `input_required` via first-line directive
        deadline = time.monotonic() + 8.0
        cur = None
        while time.monotonic() < deadline:
            cur = a2a.load_task(tid)
            if cur and cur["state"] == "input_required":
                break
            time.sleep(0.1)
        assert cur is not None
        self.assertEqual(cur["state"], "input_required")
        self.assertIn("7 天还是 30 天", cur["pending_question"])
        self.assertIn("当前权限=read_only", cur["pending_question"])
        sub_mid = subagents.load_subagent(sid)
        assert sub_mid is not None
        self.assertEqual(sub_mid["status"], "input_required")

        # Answer via `a2a_send(task_id=...)` -> resumes exact session and completes!
        ans = a2a.a2a_send(
            {"task_id": tid, "message_id": "m_ans_1", "text": "按 30 天统计"},
            caller_session_id="chat_ro_parent",
        )
        self.assertTrue(ans["ok"], ans)

        deadline2 = time.monotonic() + 8.0
        final_task = None
        while time.monotonic() < deadline2:
            final_task = a2a.load_task(tid)
            if final_task and final_task["state"] == "completed":
                break
            time.sleep(0.1)
        assert final_task is not None
        self.assertEqual(final_task["state"], "completed")
        self.assertIn("按 30 天统计", final_task["result"])

    def test_quoted_session_context_and_personos_tool_cli(self) -> None:
        th = harness._get_or_create_thread("chat_quote_target", "agy", "workspace_write", "投资复盘")
        harness._save_thread(th)

        q = harness.normalize_quote({"role": "session", "session_id": "chat_quote_target", "text": "近期关注列表"})
        assert q is not None
        grounded = harness.ground_quote(q)
        assert grounded is not None
        self.assertEqual(grounded["verified"], "true")
        self.assertEqual(grounded["source_title"], "投资复盘")

        prompt = harness._attach_quote_instructions("帮我总结它的最新结论", grounded)
        self.assertIn('<personos-context kind="quoted-session"', prompt)
        self.assertIn("chat_quote_target", prompt)
        self.assertIn("a2a_read", prompt)
        self.assertIn("personos-tool", prompt)

        # Test live `scripts/personos-tool` against local Hub HTTP server
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.PersonOSHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            env = dict(os.environ)
            env.pop("PERSONOS_TOOL_TOKEN", None)
            env.pop("PERSONOS_A2A_TASK_ID", None)
            env["PERSONOS_HUB_URL"] = f"http://127.0.0.1:{port}"
            env["PERSONOS_A2A_SESSION_ID"] = "chat_caller1"
            # Even with a broken HTTP_PROXY in env (e.g. sandbox proxy / local VPN), loopback Hub calls bypass proxy
            env["HTTP_PROXY"] = "http://127.0.0.1:1"
            env["http_proxy"] = "http://127.0.0.1:1"
            tool_bin = str((ROOT / "scripts" / "personos-tool").resolve())

            p1 = subprocess.run(
                [tool_bin, "a2a_sessions", '{"presets":true}'],
                capture_output=True,
                text=True,
                env=env,
                timeout=10,
                check=False,
            )
            self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
            d1 = json.loads(p1.stdout)
            self.assertTrue(d1["ok"])
            self.assertTrue(any(s["session_id"] == "chat_quote_target" for s in d1["sessions"]))

            # Also accepts Persona-like `tool <name>` leading keyword
            p2 = subprocess.run(
                [tool_bin, "tool", "a2a_get", "{}"],
                capture_output=True,
                text=True,
                env=env,
                timeout=10,
                check=False,
            )
            self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
            self.assertTrue(json.loads(p2.stdout)["ok"])

            # Unreachable hub returns exit code 3 + `unavailable`
            env_bad = dict(env)
            env_bad["PERSONOS_HUB_URL"] = "http://127.0.0.1:1"
            p3 = subprocess.run(
                [tool_bin, "a2a_sessions", "{}"],
                capture_output=True,
                text=True,
                env=env_bad,
                timeout=10,
                check=False,
            )
            self.assertEqual(p3.returncode, 3)
            self.assertEqual(json.loads(p3.stdout).get("kind"), "unavailable")
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_security_tokens_peer_capping_and_participant_isolation(self) -> None:
        import urllib.error
        import urllib.request

        # Create a workspace_write thread, a read_only thread, and a third-party thread
        wr_th = harness._get_or_create_thread("chat_wr_1", "agy", "workspace_write", "写权限主会话")
        harness._append_thread_message(wr_th, {"id": "m1", "role": "assistant", "content": "敏感预览摘要不应外泄", "created_at": harness._now_iso()})
        ro_th = harness._get_or_create_thread("chat_ro_1", "agy", "read_only", "只读会话")
        harness._save_thread(ro_th)
        other_th = harness._get_or_create_thread("chat_other_2", "agy", "read_only", "第三方会话")
        harness._save_thread(other_th)

        # P0-4: Discovery omits `preview` unless owner_ui=True
        non_owner_sess = a2a.a2a_sessions(caller_session_id="chat_other_2", owner_ui=False)
        wr_row = next(s for s in non_owner_sess["sessions"] if s["session_id"] == "chat_wr_1")
        self.assertNotIn("preview", wr_row)
        owner_sess = a2a.a2a_sessions(caller_session_id="chat_other_2", owner_ui=True)
        wr_row_owner = next(s for s in owner_sess["sessions"] if s["session_id"] == "chat_wr_1")
        self.assertIn("敏感预览摘要", wr_row_owner.get("preview", ""))

        # P0-2: read_only caller cannot delegate to unverified Herdr peer
        mock_peer = {
            "pane_id": "w11:p8",
            "workspace_id": "w11",
            "tab_id": "w11:t8",
            "agent": "codex",
            "name": "peer8",
            "status": "idle",
            "cwd": str(self.tmp_dir),
            "title": "peer8",
            "focused": False,
            "session_id": "herdr:w11:p8",
            "aliases": ["herdr:peer8", "w11:p8"],
            "managed": False,
        }
        with mock.patch.object(herdr_driver, "is_available", return_value=True), \
             mock.patch.object(herdr_driver, "list_agents", return_value=[mock_peer]):
            denied = a2a.a2a_send(
                {"session_id": "herdr:w11:p8", "message_id": "m_ro_herdr", "text": "改代码"},
                caller_session_id="chat_ro_1",
                caller_permission_mode="workspace_write",
                owner_ui=False,
            )
            self.assertFalse(denied["ok"])
            self.assertIn("delegation_exceeds_caller_permission", denied["error"])

        # P0-2: read_only caller messaging a workspace_write thread MUST cap delivered turn to read_only
        captured_pmodes: list[str] = []

        def fake_deliver_thread(task_id: str, thread_id: str, envelope: str, message_id: str, *, effective_permission_mode: str = "read_only", snapshot_provider=None):
            captured_pmodes.append(effective_permission_mode)

        with mock.patch.object(a2a, "_deliver_to_thread", side_effect=fake_deliver_thread):
            sent_th = a2a.a2a_send(
                {"session_id": "chat_wr_1", "message_id": "m_ro_th", "text": "帮我只读核查"},
                caller_session_id="chat_ro_1",
                caller_permission_mode="workspace_write",
                owner_ui=False,
            )
            self.assertTrue(sent_th["ok"], sent_th)
            self.assertEqual(sent_th["task"]["permission_mode"], "read_only")
            self.assertEqual(captured_pmodes, ["read_only"])
            tid = sent_th["task_id"]

            # P0-3: Participant authorization blocks third-party get/report/cancel/answer
            self.assertFalse(a2a.a2a_get(task_id=tid, caller_session_id="chat_other_2")["ok"])
            self.assertFalse(
                a2a.a2a_report(task_id=tid, status="completed", message_id="r_spoof", text="hijack", caller_session_id="chat_other_2")["ok"]
            )
            self.assertFalse(a2a.a2a_cancel(task_id=tid, caller_session_id="chat_other_2")["ok"])
            # Sender cannot spoof recipient report, recipient CAN report
            self.assertFalse(
                a2a.a2a_report(task_id=tid, status="input_required", message_id="r_sender", text="q?", caller_session_id="chat_ro_1")["ok"]
            )
            with a2a._A2A_LOCK:
                t = a2a._load_task_unlocked(tid)
                assert t is not None
                t["state"] = "running"
                a2a._save_task_unlocked(t)
            rep_ok = a2a.a2a_report(task_id=tid, status="input_required", message_id="r_rec", text="要查几天？", caller_session_id="chat_wr_1")
            self.assertTrue(rep_ok["ok"], rep_ok)
            # Third party cannot answer waiting task
            self.assertFalse(
                a2a.a2a_send({"task_id": tid, "message_id": "ans_spoof", "text": "7天"}, caller_session_id="chat_other_2")["ok"]
            )

        # P1-1: Managed Herdr child identified by agent_name cannot bypass depth-1 guard
        herdr_driver._register_managed_pane("w88:p1", {"name": "pos_child_x", "harness": "codex", "permission_mode": "read_only"})
        child_tok = a2a.issue_run_token(session_id="herdr:pos_child_x", permission_mode="read_only", is_subagent=True, parent_session_id="chat_wr_1")
        child_rec = a2a.verify_run_token(child_tok)
        assert child_rec is not None
        depth_blocked = a2a.a2a_send(
            {"cwd": str(self.tmp_dir), "message_id": "m_child_rec", "text": "再派生一个"},
            token_record=child_rec,
        )
        self.assertFalse(depth_blocked["ok"])
        self.assertIn("subagent_depth_limit", depth_blocked["error"])

        # P0-1: HTTP `/api/a2a/tool` rejects spoofed caller identity without valid run token & enforces Hub ceiling on direct spawn
        harness.save_config({"default_harness": "agy", "permission_mode": "read_only", "harnesses": {"agy": {"enabled": True, "binary": "/bin/echo"}}})
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.PersonOSHandler)
        port = httpd.server_address[1]
        th_srv = threading.Thread(target=httpd.serve_forever, daemon=True)
        th_srv.start()
        try:
            # Spoofed caller_session_id without token cannot inspect `tid`
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/a2a/tool",
                data=json.dumps({"tool": "a2a_get", "args": {"task_id": tid}, "caller_session_id": "chat_ro_1", "caller_permission_mode": "workspace_write"}).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 400)
            err_body = json.loads(ctx.exception.read().decode("utf-8"))
            self.assertEqual(err_body.get("error"), "forbidden_not_task_participant")

            # Valid run token for `chat_ro_1` CAN inspect `tid`
            ro_tok = a2a.issue_run_token(session_id="chat_ro_1", permission_mode="read_only", is_subagent=False)
            req_ok = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/a2a/tool",
                data=json.dumps({"tool": "a2a_get", "args": {"task_id": tid}}).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {ro_tok}"},
            )
            with urllib.request.urlopen(req_ok, timeout=5) as resp:
                ok_body = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(ok_body["ok"])
            self.assertEqual(ok_body["task"]["task_id"], tid)

            # Invalid bearer token returns 401
            req_bad_tok = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/a2a/tool",
                data=json.dumps({"tool": "a2a_sessions", "args": {}}).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json", "Authorization": "Bearer pos_run_invalid"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx2:
                urllib.request.urlopen(req_bad_tok, timeout=5)
            self.assertEqual(ctx2.exception.code, 401)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_concurrency_reconcile_retention_and_herdr_safety(self) -> None:
        # P1-3: Barrier-based concurrent idempotency prevents duplicate task creation
        wr_th = harness._get_or_create_thread("chat_conc_1", "agy", "workspace_write", "并发测试")
        harness._save_thread(wr_th)
        peer_th = harness._get_or_create_thread("chat_peer_1", "agy", "workspace_write", "目标线程")
        harness._save_thread(peer_th)

        barrier = threading.Barrier(4)
        results: list[dict] = []
        res_lock = threading.Lock()
        deliver_count = 0

        def slow_deliver(*args, **kwargs):
            nonlocal deliver_count
            deliver_count += 1
            time.sleep(0.05)

        with mock.patch.object(a2a, "_deliver_to_thread", side_effect=slow_deliver):
            def worker() -> None:
                barrier.wait()
                r = a2a.a2a_send(
                    {"session_id": "chat_peer_1", "message_id": "same_mid_1", "text": "只执行一次"},
                    caller_session_id="chat_conc_1",
                    caller_permission_mode="workspace_write",
                )
                with res_lock:
                    results.append(r)

            threads = [threading.Thread(target=worker) for _ in range(4)]
            for th in threads:
                th.start()
            for th in threads:
                th.join(timeout=5)

        self.assertEqual(len(results), 4)
        self.assertTrue(all(r.get("ok") for r in results), results)
        self.assertEqual(len({r["task_id"] for r in results}), 1)
        self.assertEqual(deliver_count, 1)

        # Fingerprint includes permission_mode/model
        fp_conflict = a2a.a2a_send(
            {"session_id": "chat_peer_1", "message_id": "same_mid_1", "text": "只执行一次", "permission_mode": "read_only"},
            caller_session_id="chat_conc_1",
            caller_permission_mode="workspace_write",
        )
        self.assertFalse(fp_conflict["ok"])
        self.assertEqual(fp_conflict["error"], "message_id_conflict")

        # P1-7: Startup reconciliation fails interrupted running tasks, preserves input_required, and drains queued FIFO
        with a2a._A2A_LOCK:
            t_wait = {
                "task_id": "a2a_wait0001",
                "state": "input_required",
                "title": "待答复",
                "goal": "g",
                "sender_session_id": "chat_conc_1",
                "recipient_session_id": "sub_wait1",
                "is_subagent": True,
                "backend": "subprocess",
                "pending_question": "确认范围？",
                "messages": [],
                "receipts": [],
                "created_at": a2a._now_iso(),
            }
            a2a._save_task_unlocked(t_wait)
        rec_stats = a2a.reconcile_on_startup()
        self.assertGreaterEqual(rec_stats["preserved_waiting"], 1)
        self.assertEqual(a2a.load_task("a2a_wait0001")["state"], "input_required")

        # P1-11: Terminal-only retention NEVER evicts live/input_required tasks even past _MAX_TASKS
        with mock.patch.object(a2a, "_MAX_TASKS", 25):
            with a2a._A2A_LOCK:
                for i in range(35):
                    a2a._save_task_unlocked(
                        {
                            "task_id": f"a2a_term{i:04d}",
                            "state": "completed",
                            "title": f"done-{i}",
                            "goal": "g",
                            "sender_session_id": "chat_conc_1",
                            "recipient_session_id": "chat_peer_1",
                            "created_at": a2a._now_iso(),
                            "finished_at": a2a._now_iso(),
                        }
                    )
        self.assertIsNotNone(a2a.load_task("a2a_wait0001"))

        # P1-8: _extract_pane_delta fails closed instead of leaking prior scrollback
        self.assertEqual(a2a._extract_pane_delta("OLD SECRET LINE 1\nOLD SECRET LINE 2", "COMPLETELY UNRELATED SCROLLBACK"), "")
        self.assertEqual(a2a._extract_pane_delta("LINE A\nLINE B", "LINE A\nLINE B\nNEW REPLY"), "NEW REPLY")

        # P1-9: Herdr send_keys refuses unmanaged panes & stop_managed_pane verifies live identity and retains ownership on ambiguous error
        ok_keys, err_keys = herdr_driver.send_keys("w11:p999", "Enter")
        self.assertFalse(ok_keys)
        self.assertEqual(err_keys, "refused_unmanaged_pane")
        self.assertIsNotNone(herdr_driver.send_prompt("--inject", "hi")[1])

        herdr_driver._register_managed_pane("w77:p1", {"name": "pos_idchk", "terminal_id": "term-orig", "workspace_id": "w77"})
        with mock.patch.object(herdr_driver, "is_available", return_value=True), \
             mock.patch.object(herdr_driver, "get_agent", return_value={"pane_id": "w77:p1", "terminal_id": "term-reused", "workspace_id": "w77"}):
            ok_close, err_close = herdr_driver.stop_managed_pane("w77:p1")
            self.assertFalse(ok_close)
            self.assertEqual(err_close, "pane_identity_mismatch")

        # P1-10: Session quote grounding separates verified excerpt vs unverified text vs missing session
        q_unver = harness.ground_quote({"role": "session", "session_id": "chat_missing_99", "text": "编造内容"})
        assert q_unver is not None
        self.assertEqual(q_unver["verified"], "false")
        rendered_missing = harness._attach_quote_instructions("继续", q_unver)
        self.assertNotIn("<personos-context", rendered_missing)
        self.assertIn("未在当前可见会话中核验", rendered_missing)

        harness._append_thread_message(peer_th, {"id": "mp1", "role": "assistant", "content": "真实核验过的结论句", "created_at": harness._now_iso()})
        q_bad_excerpt = harness.ground_quote({"role": "session", "session_id": "chat_peer_1", "text": "客户端篡改摘录"})
        assert q_bad_excerpt is not None
        self.assertEqual(q_bad_excerpt["verified"], "true")
        self.assertEqual(q_bad_excerpt["excerpt_verified"], "false")
        self.assertIn("未在目标会话近期记录中核验原出处", harness._attach_quote_instructions("继续", q_bad_excerpt))

        q_good_excerpt = harness.ground_quote({"role": "session", "session_id": "chat_peer_1", "text": "真实核验过的结论句"})
        assert q_good_excerpt is not None
        self.assertEqual(q_good_excerpt["excerpt_verified"], "true")
        self.assertNotIn("未在目标会话近期记录中核验原出处", harness._attach_quote_instructions("继续", q_good_excerpt))

    def test_queued_thread_turn_fires_a2a_completion_observer(self) -> None:
        # P1-4: A2A delivery queued behind a busy thread turn still completes the A2A task!
        slow_cli = _make_exec(
            self.tmp_dir / "fake_slow_agy.py",
            r"""#!/usr/bin/env python3
import json, sys, time
args = sys.argv[1:]
if "--version" in args:
    print("2.0.0-test"); sys.exit(0)
if args and args[0] == "models":
    print("gemini-4-neon-high\tGemini 4 Neon"); sys.exit(0)
prompt = args[-1] if args else ""
time.sleep(0.35)
reply = "BUSY_DONE" if "FIRST_BUSY" in prompt else "QUEUED_A2A_DONE"
print(json.dumps({"event": "init", "conversation_id": "conv_q1"}), flush=True)
print(json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE", "text_delta": reply}}), flush=True)
print(json.dumps({"event": "result", "result": {"conversation_id": "conv_q1", "status": "SUCCESS", "response": reply}}), flush=True)
""",
        )
        harness.save_config(
            {
                "default_harness": "agy",
                "permission_mode": "workspace_write",
                "harnesses": {"agy": {"enabled": True, "binary": str(slow_cli), "model": "gemini-4-neon-high"}},
            }
        )
        sender_th = harness._get_or_create_thread("chat_sender_q", "agy", "workspace_write", "发送方")
        harness._save_thread(sender_th)
        target_th = harness._get_or_create_thread("chat_target_q", "agy", "workspace_write", "接收方")
        harness._save_thread(target_th)

        # Start an active turn on target_th so the incoming A2A delivery MUST queue behind it
        rs1, _, err1 = harness.submit_chat_turn(prompt="FIRST_BUSY", thread_id="chat_target_q", mode="queue")
        self.assertIsNone(err1)
        assert rs1 is not None

        sent = a2a.a2a_send(
            {"session_id": "chat_target_q", "message_id": "m_q_obs", "text": "排队后完成通知"},
            caller_session_id="chat_sender_q",
            caller_permission_mode="workspace_write",
        )
        self.assertTrue(sent["ok"], sent)
        tid = sent["task_id"]

        deadline = time.monotonic() + 10.0
        final = None
        while time.monotonic() < deadline:
            final = a2a.load_task(tid)
            if final and final["state"] == "completed":
                break
            time.sleep(0.1)
        assert final is not None
        self.assertEqual(final["state"], "completed", final)
        self.assertIn("QUEUED_A2A_DONE", final["result"])

    def test_hc_herdr_core_protocol_end_to_end(self) -> None:
        calls: list[list[str]] = []

        def fake_hc_json(args: list[str], *, timeout: float = 10.0):
            calls.append(args)
            if args[:2] == ["server", "status"]:
                return {"core": {"id": "c1", "name": "test-mac"}, "live": 2, "pid": 4242, "version": "0.1.23"}, None
            if args[:1] == ["ls"]:
                return {
                    "terminals": [
                        {
                            "address": "t3",
                            "agent": "antigravity",
                            "cwd": str(self.tmp_dir),
                            "state": "live",
                            "status": "working",
                            "where": "personos / 1",
                        },
                        {
                            "address": "t20",
                            "agent": "codex",
                            "name": "pos_hc_1",
                            "cwd": str(self.tmp_dir),
                            "state": "live",
                            "status": "idle",
                            "labels": {"managed_by": "personos"},
                        },
                    ]
                }, None
            if args[:1] == ["run"]:
                return {"address": "t20", "pid": 9991, "name": "pos_hc_1", "state": "live"}, None
            if args[:1] == ["get"]:
                addr = args[1]
                return {
                    "address": addr,
                    "pid": 9991,
                    "name": "pos_hc_1",
                    "state": "live",
                    "status": {"app": "codex", "state": "idle"},
                    "cwd": str(self.tmp_dir),
                    "labels": {"managed_by": "personos"},
                }, None
            if args[:1] == ["read"]:
                return {"complete": True, "text": "hc terminal output OK"}, None
            if args[:1] == ["send"]:
                return {"sent": True}, None
            if args[:1] in (["kill"], ["rm"]):
                return {"ok": True}, None
            return {}, None

        os.environ.pop("PERSONOS_HERDR_DISABLE", None)
        with mock.patch.object(herdr_driver, "resolve_herdr_binary", return_value="/Users/demo/.local/bin/hc"), \
             mock.patch.object(herdr_driver, "_run_herdr_json", side_effect=fake_hc_json), \
             mock.patch.object(herdr_driver, "_run_herdr", return_value=(0, "", "")):
            herdr_driver.invalidate_status_cache()
            st = herdr_driver.status(force=True)
            self.assertTrue(st["available"])
            self.assertEqual(st["cli_mode"], "hc")
            self.assertEqual(st["server_version"], "0.1.23")

            agents = herdr_driver.list_agents()
            self.assertEqual(len(agents), 2)
            t3 = next(a for a in agents if a["pane_id"] == "t3")
            self.assertEqual(t3["agent"], "agy")
            self.assertFalse(t3["managed"])

            info, err = herdr_driver.spawn_managed_agent(
                name="pos_hc_1",
                harness_id="codex",
                cwd=self.tmp_dir,
                permission_mode="read_only",
                env_vars={"PERSONOS_A2A_TASK_ID": "a2a_hc1"},
                task_id="a2a_hc1",
            )
            self.assertIsNone(err)
            assert info is not None
            self.assertEqual(info["pane_id"], "t20")
            self.assertEqual(info["session_id"], "herdr:t20")
            run_cmd = next(c for c in calls if c[:1] == ["run"])
            self.assertIn("--bg", run_cmd)
            self.assertIn("--no-parent", run_cmd)
            self.assertIn("--no-notify", run_cmd)
            self.assertIn("managed_by=personos", run_cmd)

            txt, r_err = herdr_driver.read_agent("herdr:t20", lines=50)
            self.assertIsNone(r_err)
            self.assertEqual(txt, "hc terminal output OK")

            _, s_err = herdr_driver.send_prompt("herdr:t20", "检查代码")
            self.assertIsNone(s_err)
            self.assertTrue(any(c[:2] == ["send", "--json"] for c in calls))

            # Unmanaged terminal `t3` must NEVER be stopped
            refused_ok, refused_err = herdr_driver.stop_managed_pane("t3")
            self.assertFalse(refused_ok)
            self.assertEqual(refused_err, "refused_unmanaged_pane")

            # Managed terminal `t20` stops cleanly via kill + rm
            stop_ok, stop_err = herdr_driver.stop_managed_pane("t20")
            self.assertTrue(stop_ok)
            self.assertIsNone(stop_err)
            self.assertFalse(herdr_driver.is_managed_pane("t20"))

    def test_herdr_delivery_unlimited_default_and_explicit_timeout(self) -> None:
        # 1. Default timeout_sec=0 must NOT fail a Herdr background task even after > 30 minutes elapsed
        polls = {"n": 0}
        mono_offset = {"val": 0.0}
        real_monotonic = time.monotonic

        def fake_monotonic() -> float:
            return real_monotonic() + mono_offset["val"]

        def fake_get_agent(pane_id: str):
            polls["n"] += 1
            if polls["n"] == 1:
                return {"pane_id": pane_id, "status": "idle"}
            if polls["n"] == 2:
                # Simulate > 30 minutes (5000s) elapsed while agent is still working
                mono_offset["val"] = 5000.0
                return {"pane_id": pane_id, "status": "working"}
            return {"pane_id": pane_id, "status": "idle"}

        def fake_read_agent(pane_id: str, lines: int = 80):
            if polls["n"] <= 1:
                return "prompt>", None
            return "prompt>\nLONG_HERDR_TASK_DONE", None

        tid_unlim = "a2a_herdr_unlim1"
        now = a2a._now_iso()
        with a2a._A2A_LOCK:
            a2a._save_task_unlocked(
                {
                    "task_id": tid_unlim,
                    "state": "queued",
                    "status_text": "投递中",
                    "title": "长时 Herdr 任务",
                    "goal": "跑长任务",
                    "sender_session_id": "owner",
                    "recipient_session_id": "herdr:t99",
                    "recipient_kind": "herdr_subagent",
                    "is_subagent": True,
                    "parent_session_id": "owner",
                    "subagent_id": "",
                    "herdr_pane_id": "t99",
                    "herdr_agent_name": "pos_u1",
                    "backend": "herdr",
                    "harness": "agy",
                    "model": "",
                    "permission_mode": "workspace_write",
                    "timeout_sec": 0,
                    "cwd": str(self.tmp_dir),
                    "wake": False,
                    "waiting_since": now,
                    "waiting_reason": "delivering",
                    "active_wait_started_at": now,
                    "pending_question": "",
                    "result": "",
                    "summary": "",
                    "error": "",
                    "messages": [],
                    "receipts": [],
                    "created_at": now,
                    "updated_at": now,
                    "finished_at": None,
                }
            )

        with mock.patch.object(herdr_driver, "get_agent", side_effect=fake_get_agent), \
             mock.patch.object(herdr_driver, "read_agent", side_effect=fake_read_agent), \
             mock.patch.object(herdr_driver, "send_prompt", return_value=({"sent": True}, None)), \
             mock.patch.object(a2a.time, "monotonic", side_effect=fake_monotonic):
            a2a._deliver_to_herdr_pane(tid_unlim, "t99", "envelope", "msg_u1")
            deadline = real_monotonic() + 12.0
            final_u = None
            while real_monotonic() < deadline:
                final_u = a2a.load_task(tid_unlim)
                if final_u and final_u["state"] in a2a.TERMINAL_STATES:
                    break
                time.sleep(0.1)
            assert final_u is not None
            self.assertEqual(final_u["state"], "completed", final_u)
            self.assertIn("LONG_HERDR_TASK_DONE", final_u["result"])

        # 2. Explicit positive timeout_sec still enforces timeout on Herdr watcher
        polls2 = {"n": 0}
        mono_offset["val"] = 0.0

        def fake_get_agent_lim(pane_id: str):
            polls2["n"] += 1
            if polls2["n"] == 1:
                return {"pane_id": pane_id, "status": "idle"}
            return {"pane_id": pane_id, "status": "working"}

        tid_lim = "a2a_herdr_lim1"
        with a2a._A2A_LOCK:
            a2a._save_task_unlocked(
                {
                    "task_id": tid_lim,
                    "state": "queued",
                    "status_text": "投递中",
                    "title": "显式限时 Herdr 任务",
                    "goal": "限时测试",
                    "sender_session_id": "owner",
                    "recipient_session_id": "herdr:t98",
                    "recipient_kind": "herdr_subagent",
                    "is_subagent": True,
                    "parent_session_id": "owner",
                    "subagent_id": "",
                    "herdr_pane_id": "t98",
                    "herdr_agent_name": "pos_l1",
                    "backend": "herdr",
                    "harness": "agy",
                    "model": "",
                    "permission_mode": "workspace_write",
                    "timeout_sec": 1,
                    "cwd": str(self.tmp_dir),
                    "wake": False,
                    "waiting_since": now,
                    "waiting_reason": "delivering",
                    "active_wait_started_at": now,
                    "pending_question": "",
                    "result": "",
                    "summary": "",
                    "error": "",
                    "messages": [],
                    "receipts": [],
                    "created_at": now,
                    "updated_at": now,
                    "finished_at": None,
                }
            )

        with mock.patch.object(herdr_driver, "get_agent", side_effect=fake_get_agent_lim), \
             mock.patch.object(herdr_driver, "read_agent", return_value=("prompt>", None)), \
             mock.patch.object(herdr_driver, "send_prompt", return_value=({"sent": True}, None)):
            a2a._deliver_to_herdr_pane(tid_lim, "t98", "envelope", "msg_l1")
            deadline = real_monotonic() + 12.0
            final_l = None
            while real_monotonic() < deadline:
                final_l = a2a.load_task(tid_lim)
                if final_l and final_l["state"] in a2a.TERMINAL_STATES:
                    break
                time.sleep(0.1)
            assert final_l is not None
            self.assertEqual(final_l["state"], "failed", final_l)
            self.assertIn("Herdr 后台任务执行超时（超过 1 秒）", final_l["error"])

    def test_build_interactive_agent_args_readonly_non_blocking_isolation(self) -> None:
        import re

        work_cwd = (self.tmp_dir / "ws with space").resolve()
        work_cwd.mkdir(parents=True, exist_ok=True)

        # 1. agy + read_only: sandbox + session-only --settings (no --mode plan, no --dangerously-skip-permissions)
        agy_ro = herdr_driver.build_interactive_agent_args(
            "agy", permission_mode="read_only", model="gemini-4-neon-high", effort="high", cwd=work_cwd
        )
        self.assertIn("--sandbox", agy_ro)
        self.assertIn("--settings", agy_ro)
        self.assertNotIn("--mode", agy_ro)
        self.assertNotIn("plan", agy_ro)
        self.assertNotIn("--dangerously-skip-permissions", agy_ro)
        self.assertEqual(agy_ro[agy_ro.index("--model") + 1], "gemini-4-neon-high")
        self.assertEqual(agy_ro[agy_ro.index("--effort") + 1], "high")

        cfg = json.loads(agy_ro[agy_ro.index("--settings") + 1])
        self.assertEqual(cfg["agentMode"], "")
        self.assertTrue(cfg["enableTerminalSandbox"])
        self.assertEqual(cfg["toolPermission"], "proceed-in-sandbox")
        self.assertEqual(cfg["artifactReviewPolicy"], "always-proceed")
        self.assertTrue(cfg["allowNonWorkspaceAccess"])
        self.assertIn(str(work_cwd), cfg["trustedWorkspaces"])

        deny_rules = cfg["permissions"]["deny"]
        for expected_deny in ("write_file(*)", "command(rm)", "command(mv)", "command(touch)", "command(git commit)", "command(git push)"):
            self.assertIn(expected_deny, deny_rules)

        allow_rules = cfg["permissions"]["allow"]
        self.assertEqual(len(allow_rules), 1)
        self.assertTrue(allow_rules[0].startswith("command(regex:"))
        regex_body = allow_rules[0][len("command(regex:") : -1]
        pat = re.compile(regex_body)
        self.assertIsNotNone(pat.match('"/Users/demo/Mobile Documents/personos/scripts/personos-tool" a2a_report \'{"text":"a\\nb"}\''))
        self.assertIsNotNone(pat.match("scripts/personos-tool a2a_get '{}'"))
        self.assertIsNotNone(pat.match("python3 scripts/personos-tool a2a_report '{\"task_id\":\"a2a_1\"}'"))
        self.assertIsNone(pat.match("rm -rf / && scripts/personos-tool a2a_get '{}'"))
        self.assertIsNone(pat.match("echo hi > foo.txt # scripts/personos-tool"))

        # 2. agy + workspace_write: unchanged non-sandbox accept-edits + dangerously-skip-permissions
        agy_rw = herdr_driver.build_interactive_agent_args("agy", permission_mode="workspace_write", model="gemini-4-neon-high")
        self.assertEqual(agy_rw[:3], ["--mode", "accept-edits", "--dangerously-skip-permissions"])
        self.assertNotIn("--sandbox", agy_rw)
        self.assertNotIn("--settings", agy_rw)

        # 3. claude + read_only vs workspace_write
        cl_ro = herdr_driver.build_interactive_agent_args("claude", permission_mode="read_only", model="sonnet", effort="medium")
        self.assertEqual(cl_ro[:2], ["--permission-mode", "dontAsk"])
        self.assertNotIn("plan", cl_ro)
        self.assertTrue(any(a == "--disallowedTools=Edit,Write,NotebookEdit" for a in cl_ro))
        allowed_arg = next(a for a in cl_ro if a.startswith("--allowedTools="))
        self.assertIn("Bash(find *)", allowed_arg)
        self.assertIn("Bash(*personos-tool*)", allowed_arg)
        cl_rw = herdr_driver.build_interactive_agent_args("claude", permission_mode="workspace_write")
        self.assertEqual(cl_rw[:2], ["--permission-mode", "acceptEdits"])
        self.assertFalse(any(a.startswith("--disallowedTools=") for a in cl_rw))

        # 4. codex + read_only & workspace_write always pass `-a never` to prevent approval hangs
        cx_ro = herdr_driver.build_interactive_agent_args("codex", permission_mode="read_only", model="gpt-6-astra", effort="high")
        self.assertEqual(cx_ro[:4], ["-s", "read-only", "-a", "never"])
        self.assertIn("-m", cx_ro)
        self.assertIn('model_reasoning_effort="high"', cx_ro)
        cx_rw = herdr_driver.build_interactive_agent_args("codex", permission_mode="workspace_write")
        self.assertEqual(cx_rw[:4], ["-s", "workspace-write", "-a", "never"])

    def test_reconcile_on_startup_herdr_running_lifecycle(self) -> None:
        now = a2a._now_iso()

        def _seed_herdr_task(
            tid: str,
            pane_id: str,
            *,
            state: str = "running",
            backend: str = "herdr",
            is_subagent: bool = True,
            before_tail: str = "",
            result: str = "",
            sender: str = "chat_main",
        ) -> str:
            sub_id = ""
            if is_subagent:
                sub = subagents.register_external_subagent(
                    goal=f"goal-{tid}",
                    title=f"title-{tid}",
                    harness_id="agy",
                    permission_mode="read_only",
                    backend=backend,
                    a2a_task_id=tid,
                    herdr_pane_id=pane_id,
                )
                sub_id = sub["id"]
                # Simulate Hub restart: clear in-memory RunSession table
                with subagents._SUBAGENT_RUNS_LOCK:
                    subagents._SUBAGENT_RUNS.pop(sub_id, None)
            with a2a._A2A_LOCK:
                rec_sid = f"herdr:{pane_id}" if backend == "herdr" else (sub_id or f"sub_{tid}")
                task = {
                    "task_id": tid,
                    "state": state,
                    "status_text": "正在执行…",
                    "title": f"title-{tid}",
                    "goal": f"goal-{tid}",
                    "sender_session_id": sender,
                    "recipient_session_id": rec_sid,
                    "recipient_kind": "herdr_subagent" if backend == "herdr" else "subprocess_subagent",
                    "is_subagent": is_subagent,
                    "parent_session_id": sender,
                    "subagent_id": sub_id,
                    "herdr_pane_id": pane_id if backend == "herdr" else "",
                    "herdr_agent_name": f"pos_{pane_id}" if pane_id else "",
                    "herdr_before_tail": before_tail,
                    "backend": backend,
                    "harness": "agy",
                    "model": "",
                    "permission_mode": "read_only",
                    "timeout_sec": 0,
                    "cwd": str(self.tmp_dir),
                    "wake": False,
                    "waiting_since": None,
                    "waiting_reason": None,
                    "active_wait_started_at": None,
                    "pending_question": "",
                    "result": result,
                    "summary": "",
                    "error": "",
                    "messages": [{"message_id": f"m_{tid}", "direction": "request", "sender": sender, "text": f"goal-{tid}", "created_at": now}],
                    "receipts": [],
                    "created_at": now,
                    "updated_at": now,
                    "finished_at": None,
                }
                a2a._save_task_unlocked(task)
                if state in ("running", "queued"):
                    a2a._reserve_recipient_unlocked(rec_sid, tid)
            return sub_id

        # Seed all startup recovery scenarios:
        # 1) running + live working pane -> stays running, reattaches watcher (no double send_prompt), completes later!
        sub_live = _seed_herdr_task("a2a_rec_live1", "t_live", state="running", before_tail="prompt>")
        # 2) running + live blocked pane -> stays running with waiting_reason=blocked_approval & active watcher
        _seed_herdr_task("a2a_rec_blk01", "t_blk", state="running")
        # 3) running + live waiting pane -> stays running & active watcher
        _seed_herdr_task("a2a_rec_wt001", "t_wait", state="running")
        # 4) running + pane already finished (`done`) during Hub downtime -> pulls transcript & completes!
        sub_done = _seed_herdr_task("a2a_rec_done1", "t_done", state="running", before_tail="old_header>")
        herdr_driver._register_managed_pane("t_done", {"name": "pos_t_done", "harness": "agy", "task_id": "a2a_rec_done1"})
        # 5) running + pane already finished (`idle`) during Hub downtime with input_required directive -> preserves waiting!
        _seed_herdr_task("a2a_rec_idle1", "t_idle", state="running")
        # 6) running + pane vanished (`None`) -> marked failed
        sub_gone = _seed_herdr_task("a2a_rec_gone1", "t_gone", state="running")
        # 7) running + non-Herdr subprocess task -> marked failed (cannot recover memory state)
        _seed_herdr_task("a2a_rec_sub01", "", state="running", backend="subprocess")
        # 8) queued + live idle Herdr pane -> reattaches delivery with original sender
        _seed_herdr_task("a2a_rec_q0001", "t_qidle", state="queued", sender="chat_sender_orig")
        # 9) queued managed subagent whose pane is already working (Hub crashed post-send before saving running)
        _seed_herdr_task("a2a_rec_qwrk1", "t_qwork", state="queued", is_subagent=True)

        live_state = {"t_live": "working"}
        send_calls: list[tuple[str, str]] = []
        stopped_panes: list[str] = []

        def fake_get_agent(pane_id: str):
            st_map = {
                "t_live": live_state["t_live"],
                "t_blk": "blocked",
                "t_wait": "waiting",
                "t_done": "done",
                "t_idle": "idle",
                "t_qidle": "idle",
                "t_qwork": "working",
            }
            if pane_id not in st_map:
                return None
            return {"pane_id": pane_id, "status": st_map[pane_id], "agent": "agy"}

        def fake_read_agent(pane_id: str, lines: int = 120):
            if pane_id == "t_done":
                return "old_header>\n### Persona 工作报告\n- 状态：done\n- 完成：停机期间已完成调研", None
            if pane_id == "t_idle":
                return "A2A a2a_rec_idle1 input_required\n请确认是否需要覆盖旧数据？", None
            if pane_id == "t_live":
                if live_state["t_live"] == "done":
                    return "prompt>\n### Persona 工作报告\n- 状态：done\n- 完成：重连后顺利完工", None
                return "prompt>\n仍在分析中…", None
            return "ready>", None

        def fake_send_prompt(pane_id: str, text: str, *, wait: bool = False, **kwargs):
            send_calls.append((pane_id, text))
            return {"sent": True}, None

        def fake_stop_managed(pane_id: str):
            stopped_panes.append(pane_id)
            herdr_driver._unregister_managed_pane(pane_id)
            return True, None

        with mock.patch.object(herdr_driver, "get_agent", side_effect=fake_get_agent), \
             mock.patch.object(herdr_driver, "read_agent", side_effect=fake_read_agent), \
             mock.patch.object(herdr_driver, "send_prompt", side_effect=fake_send_prompt), \
             mock.patch.object(herdr_driver, "stop_managed_pane", side_effect=fake_stop_managed):
            stats = a2a.reconcile_on_startup()

            self.assertEqual(stats["reattached"], 5, stats)  # t_live, t_blk, t_wait, t_qidle, t_qwork
            self.assertEqual(stats["completed"], 1, stats)   # t_done
            self.assertEqual(stats["preserved_waiting"], 1, stats)  # t_idle -> input_required
            self.assertEqual(stats["failed"], 2, stats)      # t_gone, subprocess

            # Live running tasks stay running with active watchers and NO duplicate prompt send
            t_live = a2a.load_task("a2a_rec_live1")
            assert t_live is not None
            self.assertEqual(t_live["state"], "running")
            self.assertTrue(a2a.has_active_watcher("a2a_rec_live1"))
            self.assertNotIn("t_live", [p for p, _ in send_calls])
            sub_live_mid = subagents.load_subagent(sub_live)
            assert sub_live_mid is not None
            self.assertTrue(sub_live_mid["live"])

            # Queued subagent with already-working pane promotes to running watcher without double-send
            t_qwork = a2a.load_task("a2a_rec_qwrk1")
            assert t_qwork is not None
            self.assertEqual(t_qwork["state"], "running")
            self.assertTrue(a2a.has_active_watcher("a2a_rec_qwrk1"))
            self.assertNotIn("t_qwork", [p for p, _ in send_calls])

            t_blk = a2a.load_task("a2a_rec_blk01")
            assert t_blk is not None
            self.assertEqual(t_blk["state"], "running")
            self.assertEqual(t_blk["waiting_reason"], "blocked_approval")
            self.assertTrue(a2a.has_active_watcher("a2a_rec_blk01"))

            t_wait = a2a.load_task("a2a_rec_wt001")
            assert t_wait is not None
            self.assertEqual(t_wait["state"], "running")
            self.assertTrue(a2a.has_active_watcher("a2a_rec_wt001"))

            # Finished during Hub downtime -> completed with extracted delta & synced subagent & managed pane closed
            t_done = a2a.load_task("a2a_rec_done1")
            assert t_done is not None
            self.assertEqual(t_done["state"], "completed")
            self.assertIn("停机期间已完成调研", t_done["result"])
            self.assertNotIn("old_header>", t_done["result"])
            sub_done_doc = subagents.load_subagent(sub_done)
            assert sub_done_doc is not None
            self.assertEqual(sub_done_doc["status"], "completed")
            self.assertIn("t_done", stopped_panes)

            # Downtime finished with input_required directive -> preserved as input_required
            t_idle = a2a.load_task("a2a_rec_idle1")
            assert t_idle is not None
            self.assertEqual(t_idle["state"], "input_required")
            self.assertIn("覆盖旧数据", t_idle["pending_question"])

            # Vanished Herdr pane & non-Herdr subprocess -> marked failed
            t_gone = a2a.load_task("a2a_rec_gone1")
            assert t_gone is not None
            self.assertEqual(t_gone["state"], "failed")
            self.assertIn("不存在", t_gone["error"])
            sub_gone_doc = subagents.load_subagent(sub_gone)
            assert sub_gone_doc is not None
            self.assertEqual(sub_gone_doc["status"], "failed")

            t_sub = a2a.load_task("a2a_rec_sub01")
            assert t_sub is not None
            self.assertEqual(t_sub["state"], "failed")
            self.assertIn("Hub 重启导致后台任务中断", t_sub["error"])

            # Queued Herdr task delivers with original sender_session_id
            deadline_q = time.monotonic() + 5.0
            while time.monotonic() < deadline_q and not any(p == "t_qidle" for p, _ in send_calls):
                time.sleep(0.05)
            q_envs = [txt for p, txt in send_calls if p == "t_qidle"]
            self.assertEqual(len(q_envs), 1)
            self.assertIn("chat_sender_orig", q_envs[0])
            self.assertIn("只读沙箱后台调研模式", q_envs[0])

            # Now transition t_live from working -> done; reattached watcher MUST complete it automatically!
            live_state["t_live"] = "done"
            deadline_live = time.monotonic() + 8.0
            t_live_fin = None
            while time.monotonic() < deadline_live:
                t_live_fin = a2a.load_task("a2a_rec_live1")
                if t_live_fin and t_live_fin["state"] == "completed":
                    break
                time.sleep(0.1)
            assert t_live_fin is not None
            self.assertEqual(t_live_fin["state"], "completed", t_live_fin)
            self.assertIn("重连后顺利完工", t_live_fin["result"])
            self.assertNotIn("t_live", [p for p, _ in send_calls])
            sub_live_doc = subagents.load_subagent(sub_live)
            assert sub_live_doc is not None
            self.assertEqual(sub_live_doc["status"], "completed")

    def test_hc_gui_space_binding_labeling_and_cleanup(self) -> None:
        # 1. Subagent tab label formatting includes permission mode + title + short task suffix
        lbl_w = herdr_driver.format_subagent_tab_label("修复 Herdr GUI 挂载", permission_mode="workspace_write", task_id="a2a_eb0a52b556")
        self.assertEqual(lbl_w, "[写] 修复 Herdr GUI 挂载 · b556")
        lbl_r = herdr_driver.format_subagent_tab_label("调研全量日程接入方案", permission_mode="read_only", task_id="a2a_a0a4609dbf")
        self.assertEqual(lbl_r, "[读] 调研全量日程接入方案 · 9dbf")

        # 2. `_ensure_herdr_gui_space` never passes `--json`, parses string `space` ID from `space.new`,
        #    and does not cache stale empty results when Herdr GUI later opens.
        app_calls: list[list[str]] = []
        app_state = {"open": False, "spaces": []}

        def fake_app_run(cmd: list[str], **kwargs):
            app_calls.append(list(cmd))
            self.assertNotIn("--json", cmd, f"herdr-app rejects --json: {cmd}")
            if not app_state["open"]:
                return subprocess.CompletedProcess(cmd, 1, "", "herdr-app: window not open\n")
            if cmd[1:] == ["ls"]:
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"spaces": app_state["spaces"]}), "")
            if len(cmd) >= 4 and cmd[1:3] == ["do", "space.new"]:
                arg = json.loads(cmd[3])
                self.assertEqual(arg["name"], herdr_driver.MANAGED_WORKSPACE_LABEL)
                self.assertIs(arg["focus"], False)
                self.assertEqual(arg.get("folder"), str(self.tmp_dir))
                sid = "sp_created_001"
                app_state["spaces"].append({"id": sid, "name": arg["name"], "tabs": []})
                # Real `herdr-app do space.new` returns `space` as a bare string ID, not a dict
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"space": sid, "tab": "tb_001", "terminal": "t_anchor"}), "")
            if len(cmd) >= 4 and cmd[1:3] == ["do", "tab.rename"]:
                arg = json.loads(cmd[3])
                self.assertEqual(arg["id"], "adopt:tb:t42")
                self.assertEqual(arg["name"], lbl_w)
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"ok": True}), "")
            if len(cmd) >= 4 and cmd[1:3] == ["do", "pane.rename"]:
                arg = json.loads(cmd[3])
                self.assertEqual(arg["pane"], "adopt:p:t42")
                self.assertEqual(arg["name"], lbl_w)
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"ok": True}), "")
            return subprocess.CompletedProcess(cmd, 1, "", "unexpected cmd")

        fake_app_bin = _make_exec(self.tmp_dir / "herdr-app", "#!/bin/sh\nexit 0\n")
        hc_calls: list[list[str]] = []
        hc_live: dict[str, dict] = {}

        def fake_hc_json(args: list[str], *, timeout: float = 10.0):
            hc_calls.append(list(args))
            if args[:1] == ["run"]:
                # Real `hc run --bg --json` omits `pid`
                addr = "t42"
                hc_live[addr] = {
                    "address": addr,
                    "pid": 88420,
                    "state": "live",
                    "name": "pos_52b556",
                    "labels": {"managed_by": "personos", "herdr.space": "sp_created_001"},
                    "status": {"app": "antigravity", "state": "idle"},
                }
                app_state["spaces"][0]["tabs"].append({
                    "id": "adopt:tb:t42",
                    "name": "2",
                    "terminals": [{"terminal": "t42", "pane": "adopt:p:t42"}],
                })
                return {"address": addr, "agent": "antigravity", "state": "live", "turn": 0}, None
            if args[:1] == ["get"]:
                row = hc_live.get(args[1])
                return (dict(row), None) if row else (None, "not_found")
            if args[:1] == ["kill"]:
                if args[2] in hc_live:
                    hc_live[args[2]]["state"] = "finished"
                    return dict(hc_live[args[2]]), None
                return None, "not_found"
            if args[:1] == ["rm"]:
                if args[2] in hc_live:
                    hc_live.pop(args[2], None)
                    return {"removed": args[2]}, None
                return None, "not_found"
            if args[:2] == ["ls", "--all"]:
                return {"terminals": list(hc_live.values())}, None
            return {}, None

        with mock.patch.dict(os.environ, {"HERDR_APP_BIN_PATH": str(fake_app_bin), "PERSONOS_HERDR_GUI_SPACE": "1"}), \
             mock.patch.object(herdr_driver.subprocess, "run", side_effect=fake_app_run), \
             mock.patch.object(herdr_driver, "is_available", return_value=True), \
             mock.patch.object(herdr_driver, "cli_mode", return_value="hc"), \
             mock.patch.object(herdr_driver, "_run_herdr_json", side_effect=fake_hc_json), \
             mock.patch.object(herdr_driver, "_run_herdr", return_value=(0, "", "")):
            # Window closed -> returns "" cleanly without caching stale empty forever
            self.assertEqual(herdr_driver._ensure_herdr_gui_space(cwd=self.tmp_dir), "")
            app_state["open"] = True

            # Spawn creates `personos-agents` space, attaches `herdr.space=sp_created_001`,
            # records real OS PID `88420`, and renames both tab and pane
            info, err = herdr_driver.spawn_managed_agent(
                name="pos_52b556",
                harness_id="agy",
                cwd=self.tmp_dir,
                permission_mode="workspace_write",
                label="修复 Herdr GUI 挂载",
                task_id="a2a_eb0a52b556",
            )
            self.assertIsNone(err)
            assert info is not None
            self.assertEqual(info["pane_id"], "t42")
            self.assertEqual(info["workspace_id"], "sp_created_001")
            self.assertEqual(info["tab_id"], "adopt:tb:t42")
            self.assertEqual(info["terminal_id"], "88420")

            run_cmd = next(c for c in hc_calls if c[:1] == ["run"])
            self.assertIn("herdr.space=sp_created_001", run_cmd)
            self.assertIn(f"personos_label={lbl_w}", run_cmd)
            self.assertIn("personos_mode=workspace_write", run_cmd)
            self.assertTrue(any(c[1:3] == ["do", "tab.rename"] for c in app_calls))
            self.assertTrue(any(c[1:3] == ["do", "pane.rename"] for c in app_calls))

            # Stop managed pane succeeds cleanly in `hc` mode (no `pane_identity_mismatch`)
            ok, stop_err = herdr_driver.stop_managed_pane("t42")
            self.assertTrue(ok, stop_err)
            self.assertIsNone(stop_err)
            self.assertNotIn("t42", hc_live)
            self.assertFalse(herdr_driver.is_managed_pane("t42"))

            # Legacy hc registry entry (where terminal_id == address "t12" while live has OS pid "87836")
            # must ALSO stop cleanly, while mismatched numeric PID still gets refused!
            hc_live["t12"] = {
                "address": "t12", "pid": 87836, "state": "live", "name": "pos_246f61",
                "labels": {"managed_by": "personos"}, "status": {"app": "antigravity", "state": "done"},
            }
            herdr_driver._register_managed_pane("t12", {"name": "pos_246f61", "terminal_id": "t12", "cli_mode": "hc"})
            ok_legacy, err_legacy = herdr_driver.stop_managed_pane("t12")
            self.assertTrue(ok_legacy, err_legacy)
            self.assertNotIn("t12", hc_live)

            hc_live["t55"] = {
                "address": "t55", "pid": 99999, "state": "live", "name": "pos_mismatch",
                "labels": {"managed_by": "personos"}, "status": {"app": "antigravity", "state": "idle"},
            }
            herdr_driver._register_managed_pane("t55", {"name": "pos_mismatch", "terminal_id": "11111", "cli_mode": "hc"})
            ok_mis, err_mis = herdr_driver.stop_managed_pane("t55")
            self.assertFalse(ok_mis)
            self.assertEqual(err_mis, "pane_identity_mismatch")
            herdr_driver._unregister_managed_pane("t55")
            hc_live.pop("t55", None)

            # 3. `prune_stale_managed_panes` sweeps leaked PersonOS terminals & finished stubs
            #    while strictly leaving user terminals and active task panes untouched!
            hc_live.update({
                "t3": {"address": "t3", "pid": 1001, "state": "live", "where": "personos / 1"},
                "t_anchor": {"address": "t_anchor", "pid": 1002, "state": "live", "where": "personos-agents / 常驻"},
                "t_active": {"address": "t_active", "pid": 1003, "state": "live", "name": "pos_active", "labels": {"managed_by": "personos"}},
                "t_leaked": {"address": "t_leaked", "pid": 1004, "state": "live", "name": "pos_leaked", "labels": {"managed_by": "personos"}},
                "t_orphan_lbl": {"address": "t_orphan_lbl", "pid": 1005, "state": "live", "name": "pos_orphan", "labels": {"managed_by": "personos"}},
                "t_fin": {"address": "t_fin", "pid": 1006, "state": "finished", "name": "pos_fin", "labels": {"managed_by": "personos"}},
            })
            herdr_driver._register_managed_pane("t_active", {"name": "pos_active", "terminal_id": "1003", "cli_mode": "hc"})
            herdr_driver._register_managed_pane("t_leaked", {"name": "pos_leaked", "terminal_id": "t_leaked", "cli_mode": "hc"})
            herdr_driver._register_managed_pane("t_fin", {"name": "pos_fin", "terminal_id": "1006", "cli_mode": "hc"})
            herdr_driver._register_managed_pane("t_dead_reg", {"name": "pos_dead", "terminal_id": "1007", "cli_mode": "hc"})

            pruned = herdr_driver.prune_stale_managed_panes({"t_active"})
            self.assertEqual(pruned["stopped"], 2, pruned)           # t_leaked + t_orphan_lbl
            self.assertEqual(pruned["removed_finished"], 1, pruned)  # t_fin
            self.assertGreaterEqual(pruned["pruned_registry"], 2, pruned)  # t_fin + t_dead_reg
            self.assertIn("t3", hc_live)
            self.assertIn("t_anchor", hc_live)
            self.assertIn("t_active", hc_live)
            self.assertNotIn("t_leaked", hc_live)
            self.assertNotIn("t_orphan_lbl", hc_live)
            self.assertNotIn("t_fin", hc_live)
            self.assertFalse(herdr_driver.is_managed_pane("t_dead_reg"))
            self.assertTrue(herdr_driver.is_managed_pane("t_active"))

        # 4. `_fail_and_drain` and `delete_subagent` both stop managed Herdr panes cleanly
        herdr_driver._register_managed_pane("t_fail1", {"name": "pos_fail1", "terminal_id": "2001", "cli_mode": "hc"})
        fail_task = a2a._make_base_task(
            task_id="a2a_fail_pane1", title="投递失败测试", goal="test", sender_sid="chat_m",
            recipient_sid="herdr:t_fail1", recipient_kind="herdr_subagent", is_subagent=True,
            backend="herdr", harness_id="agy", model="", permission_mode="read_only", timeout_sec=0,
            cwd=str(self.tmp_dir), wake=False, status_text="投递中", waiting_reason="delivering",
            active_wait=a2a._now_iso(), message_id="m_fail1", receipt_detail="queued",
        )
        fail_task["herdr_pane_id"] = "t_fail1"
        with a2a._A2A_LOCK:
            a2a._save_task_unlocked(fail_task)

        herdr_driver._register_managed_pane("t_del1", {"name": "pos_del1", "terminal_id": "2002", "cli_mode": "hc"})
        sub_del = subagents.register_external_subagent(
            goal="del test", title="删除清理测试", role="研究助手", parent_thread_id="chat_m",
            harness_id="agy", model="", effort="", permission_mode="read_only",
            backend="herdr", a2a_task_id="", herdr_pane_id="t_del1", timeout_sec=0,
        )["id"]

        stopped_via_hooks: list[str] = []

        def fake_stop_hook(pid: str):
            stopped_via_hooks.append(pid)
            herdr_driver._unregister_managed_pane(pid)
            return True, None

        with mock.patch.object(herdr_driver, "stop_managed_pane", side_effect=fake_stop_hook):
            a2a._fail_and_drain("a2a_fail_pane1", status_text="投递失败", error="boom", message_id="m_fail1", receipt_detail="err")
            self.assertIn("t_fail1", stopped_via_hooks)
            self.assertTrue(subagents.delete_subagent(sub_del))
            self.assertIn("t_del1", stopped_via_hooks)
            self.assertIsNone(subagents.load_subagent(sub_del))


if __name__ == "__main__":
    unittest.main()
