#!/usr/bin/env python3
"""Unit & integration tests for native macOS notification SSE stream & osascript retirement."""
from __future__ import annotations

import http.client
import json
import os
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

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "hub") not in sys.path:
    sys.path.insert(0, str(ROOT / "hub"))

import aggregate  # noqa: E402
import harness  # noqa: E402
import notify  # noqa: E402
import server  # noqa: E402


def _parse_sse_frames(raw: str) -> list[dict[str, str]]:
    frames: list[dict[str, str]] = []
    cur_id = ""
    cur_event = "message"
    cur_data: list[str] = []
    for line in raw.splitlines():
        if not line:
            if cur_data:
                frames.append({"id": cur_id, "event": cur_event, "data": "\n".join(cur_data)})
                cur_id, cur_event, cur_data = "", "message", []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("id:"):
            cur_id = line[3:].strip()
        elif line.startswith("event:"):
            cur_event = line[6:].strip()
        elif line.startswith("data:"):
            v = line[5:]
            cur_data.append(v[1:] if v.startswith(" ") else v)
    if cur_data:
        frames.append({"id": cur_id, "event": cur_event, "data": "\n".join(cur_data)})
    return frames


class NotifyStreamTests(unittest.TestCase):
    def setUp(self) -> None:
        notify.get_event_bus().reset()

    def tearDown(self) -> None:
        notify.get_event_bus().reset()

    def test_macos_channel_publishes_to_stream_and_never_runs_osascript_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_data = Path(tmp) / "hub_data"
            tmp_data.mkdir(parents=True, exist_ok=True)
            with (
                mock.patch.object(aggregate, "DATA_DIR", tmp_data),
                mock.patch.object(notify, "is_test_or_suppressed_env", return_value=False),
                mock.patch.object(notify, "is_quiet_hours", return_value=False),
                mock.patch.object(notify.subprocess, "run") as m_subproc,
                mock.patch.dict(os.environ, {}, clear=False),
            ):
                os.environ.pop("PERSONOS_NOTIFY_OSASCRIPT_FALLBACK", None)
                self.assertFalse(notify.osascript_fallback_enabled())

                res = notify.dispatch(
                    "PersonOS 对话已完成",
                    "### 结论\n- **有氧状态良好**，详见 /Users/alice/.env\n- 账户余额 ¥128,000，持仓 500 股",
                    key="main_chat:msg_stream_1",
                    category="chat",
                    deeplink="personos://chat",
                    thread_id="chat_main",
                    channels=("macos",),
                )
                self.assertTrue(res["sent"])
                self.assertEqual(res["channels"], ["macos"])
                # Default MUST NOT invoke osascript ("Script Editor")!
                m_subproc.assert_not_called()

                events = notify.get_event_bus().recent_events()
                self.assertEqual(len(events), 1)
                ev = events[0]
                self.assertEqual(ev["dedup_key"], "main_chat:msg_stream_1")
                self.assertEqual(ev["deeplink"], "personos://chat")
                self.assertEqual(ev["thread_id"], "chat_main")
                self.assertIn("有氧状态良好", ev["body"])
                for forbidden in ("/Users/alice", "128,000", "500 股", "###", "**"):
                    self.assertNotIn(forbidden, ev["body"])

                # Same key deduplicates on second dispatch
                res_dup = notify.dispatch(
                    "PersonOS 对话已完成",
                    "重复通知",
                    key="main_chat:msg_stream_1",
                    category="chat",
                    channels=("macos",),
                )
                self.assertEqual(res_dup.get("skipped"), "dedup")
                self.assertEqual(len(notify.get_event_bus().recent_events()), 1)

    def test_osascript_fallback_requires_explicit_env_and_respects_test_suppression(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_data = Path(tmp) / "hub_data"
            tmp_data.mkdir(parents=True, exist_ok=True)
            with (
                mock.patch.object(aggregate, "DATA_DIR", tmp_data),
                mock.patch.object(notify.subprocess, "run") as m_subproc,
                mock.patch.object(notify.shutil, "which", return_value="/usr/bin/osascript"),
                mock.patch.object(notify.sys, "platform", "darwin"),
                mock.patch.dict(os.environ, {"PERSONOS_NOTIFY_OSASCRIPT_FALLBACK": "1"}, clear=False),
            ):
                # In test env, even with PERSONOS_NOTIFY_OSASCRIPT_FALLBACK=1, osascript is strictly blocked!
                self.assertTrue(notify.is_test_or_suppressed_env())
                self.assertFalse(notify.send_macos_notification("Blocked", "In test"))
                m_subproc.assert_not_called()

                # Outside test env with explicit opt-in, fallback executes
                with mock.patch.object(notify, "is_test_or_suppressed_env", return_value=False):
                    self.assertTrue(notify.send_macos_notification("OptIn", "Allowed"))
                    self.assertEqual(m_subproc.call_count, 1)
                    self.assertEqual(m_subproc.call_args[0][0][0], "osascript")

    def test_last_event_id_replay_and_hot_upgrade_recovery(self) -> None:
        bus = notify.NotificationEventBus(maxlen=16)
        e1 = bus.publish("第一条", "正文 1", key="k1", category="chat")
        e2 = bus.publish("第二条", "正文 2", key="k2", category="routines")
        e3 = bus.publish("第三条", "正文 3", key="k3", category="body")

        # Same-process Last-Event-ID replays strictly newer events only
        replayed = bus.recent_events(after_id=e1["id"])
        self.assertEqual([e["dedup_key"] for e in replayed], ["k2", "k3"])

        # Numeric seq also supported
        replayed_num = bus.recent_events(after_id="2")
        self.assertEqual([e["dedup_key"] for e in replayed_num], ["k3"])

        # Different boot_id (after Hub hot-upgrade restart) replays recent buffered events so nothing is dropped
        replayed_hot = bus.recent_events(after_id="1700000000-99999-abcdef:42")
        self.assertEqual([e["dedup_key"] for e in replayed_hot], ["k1", "k2", "k3"])

        # Empty after_id does not dump old history on fresh app launch
        self.assertEqual(bus.recent_events(after_id=""), [])

        # Sensitive title/body are sanitized inside bus.publish too
        e4 = bus.publish("账户余额 ¥500,000", "持仓 2000 股，密码：Secret123", key="k4")
        self.assertNotIn("500,000", e4["title"])
        self.assertNotIn("2000", e4["body"])
        self.assertNotIn("Secret123", e4["body"])

    def test_http_notify_stream_loopback_only_live_push_and_replay(self) -> None:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.PersonOSHandler)
        port = srv.server_port
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            # 1. Proxy headers / mismatched Host rejected with 403 on loopback-only stream & publish
            req_proxy = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/notify/stream",
                headers={"X-Forwarded-For": "10.0.0.5"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_p:
                urllib.request.urlopen(req_proxy, timeout=3)
            self.assertEqual(ctx_p.exception.code, 403)
            ctx_p.exception.close()

            req_host = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/notify/stream",
                headers={"Host": "evil.example.com"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_h:
                urllib.request.urlopen(req_host, timeout=3)
            self.assertEqual(ctx_h.exception.code, 403)
            ctx_h.exception.close()

            # 2. Mobile /api/v1/notify/stream without auth is rejected (401)
            with self.assertRaises(urllib.error.HTTPError) as ctx_m:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/notify/stream", timeout=3)
            self.assertEqual(ctx_m.exception.code, 401)
            ctx_m.exception.close()

            # 3. Publish via POST /api/notify/publish & live-consume over GET /api/notify/stream
            received: dict[str, str] = {}

            def reader() -> None:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/api/notify/stream?max_events=1&heartbeat=0.2")
                resp = conn.getresponse()
                received["status"] = str(resp.status)
                received["ctype"] = resp.getheader("Content-Type", "")
                received["body"] = resp.read().decode("utf-8")
                conn.close()

            rt = threading.Thread(target=reader, daemon=True)
            rt.start()
            time.sleep(0.15)

            pub_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/notify/publish",
                data=json.dumps(
                    {
                        "title": "PersonOS · 周复盘",
                        "body": "本周训练复盘已生成，账号余额 ¥88,888 请忽略",
                        "key": "routine:weekly:1",
                        "category": "routines",
                        "deeplink": "personos://routines",
                    },
                    ensure_ascii=False,
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(pub_req, timeout=3) as pub_resp:
                pub_obj = json.loads(pub_resp.read().decode("utf-8"))
                self.assertTrue(pub_obj["ok"])
                first_id = pub_obj["event"]["id"]

            rt.join(timeout=4)
            self.assertFalse(rt.is_alive(), "SSE stream reader timed out")
            self.assertEqual(received.get("status"), "200")
            self.assertIn("text/event-stream", received.get("ctype", ""))

            frames = _parse_sse_frames(received.get("body", ""))
            self.assertGreaterEqual(len(frames), 2)
            self.assertEqual(frames[0]["event"], "ready")
            self.assertEqual(frames[1]["event"], "notification")
            payload = json.loads(frames[1]["data"])
            self.assertEqual(payload["id"], first_id)
            self.assertEqual(payload["dedup_key"], "routine:weekly:1")
            self.assertEqual(payload["deeplink"], "personos://routines")
            self.assertNotIn("88,888", payload["body"])

            # 4. Publish second event while disconnected, then reconnect with Last-Event-ID -> replays second only
            ev2 = notify.publish_notification_event(
                "PersonOS 对话已完成",
                "第二条断线期间消息",
                key="main_chat:msg_2",
                category="chat",
                deeplink="personos://chat",
                thread_id="chat_main",
            )
            conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn2.request(
                "GET",
                "/api/notify/stream?max_events=1&heartbeat=0.2",
                headers={"Last-Event-ID": first_id},
            )
            resp2 = conn2.getresponse()
            self.assertEqual(resp2.status, 200)
            body2 = resp2.read().decode("utf-8")
            conn2.close()
            frames2 = _parse_sse_frames(body2)
            notifs2 = [json.loads(f["data"]) for f in frames2 if f["event"] == "notification"]
            self.assertEqual(len(notifs2), 1)
            self.assertEqual(notifs2[0]["id"], ev2["id"])
            self.assertEqual(notifs2[0]["dedup_key"], "main_chat:msg_2")
        finally:
            notify.close_stream_subscribers()
            srv.shutdown()
            srv.server_close()

    def test_main_chat_notify_harness_integration_publishes_without_osascript(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_data = Path(tmp) / "hub_data"
            tmp_data.mkdir(parents=True, exist_ok=True)
            with (
                mock.patch.object(aggregate, "DATA_DIR", tmp_data),
                mock.patch.object(notify, "is_test_or_suppressed_env", return_value=False),
                mock.patch.object(notify, "is_quiet_hours", return_value=False),
                mock.patch.object(notify.subprocess, "run") as m_subproc,
                mock.patch.dict(os.environ, {}, clear=False),
            ):
                os.environ.pop("PERSONOS_NOTIFY_OSASCRIPT_FALLBACK", None)
                # <10s skipped
                r_fast = harness._notify_main_chat_turn(
                    thread_id=harness.MAIN_THREAD_ID, message_id="m_fast", duration_ms=5_000, content="快回复"
                )
                self.assertEqual((r_fast or {}).get("skipped"), "below_threshold")
                self.assertEqual(len(notify.get_event_bus().recent_events()), 0)

                # >=10s published to SSE stream, zero osascript
                r_slow = harness._notify_main_chat_turn(
                    thread_id=harness.MAIN_THREAD_ID, message_id="m_slow", duration_ms=11_500, content="今日恢复充沛，可按计划训练"
                )
                self.assertTrue((r_slow or {}).get("sent"))
                self.assertEqual((r_slow or {}).get("channels"), ["macos"])
                m_subproc.assert_not_called()
                evs = notify.get_event_bus().recent_events()
                self.assertEqual(len(evs), 1)
                self.assertEqual(evs[0]["dedup_key"], "chat_turn:m_slow")
                self.assertIn("今日恢复充沛", evs[0]["body"])

    def test_feishu_open_id_resolution_priority_and_cmd_building(self) -> None:
        # 1. Parse both nested identities.user.openId and flat user.openId
        status_nested = json.dumps({"identities": {"user": {"openId": "ou_nested_abc123"}}})
        status_flat = json.dumps({"user": {"openId": "ou_flat_xyz789"}})
        self.assertEqual(notify.parse_feishu_open_id(status_nested), "ou_nested_abc123")
        self.assertEqual(notify.parse_feishu_open_id(status_flat), "ou_flat_xyz789")
        self.assertEqual(notify.parse_feishu_open_id("not json"), "")

        # 2. Priority: env > keychain > lark-cli auth status
        with (
            mock.patch.dict(os.environ, {"PERSONOS_FEISHU_OPEN_ID": "ou_from_env_1"}, clear=False),
            mock.patch.object(notify, "read_keychain_secret", return_value="ou_from_kc_2") as m_kc,
            mock.patch.object(notify.subprocess, "run") as m_run,
        ):
            self.assertEqual(notify.resolve_feishu_open_id(lark_bin="/usr/bin/lark-cli"), "ou_from_env_1")
            m_kc.assert_not_called()
            m_run.assert_not_called()

        with (
            mock.patch.dict(os.environ, {"PERSONOS_FEISHU_OPEN_ID": ""}, clear=False),
            mock.patch.object(notify, "read_keychain_secret", return_value="ou_from_kc_2"),
            mock.patch.object(notify.subprocess, "run") as m_run,
        ):
            self.assertEqual(notify.resolve_feishu_open_id(lark_bin="/usr/bin/lark-cli"), "ou_from_kc_2")
            m_run.assert_not_called()

        fake_proc = mock.Mock(returncode=0, stdout=status_nested, stderr="")
        with (
            mock.patch.dict(os.environ, {"PERSONOS_FEISHU_OPEN_ID": ""}, clear=False),
            mock.patch.object(notify, "read_keychain_secret", return_value=""),
            mock.patch.object(notify.subprocess, "run", return_value=fake_proc) as m_run,
        ):
            self.assertEqual(notify.resolve_feishu_open_id(lark_bin="/opt/homebrew/bin/lark-cli"), "ou_nested_abc123")
            self.assertEqual(m_run.call_args[0][0], ["/opt/homebrew/bin/lark-cli", "auth", "status", "--json"])

        # 3. Command construction with --as bot, --user-id, --markdown, --idempotency-key
        cmd = notify.build_feishu_send_cmd(
            "ou_nested_abc123",
            "**每日晨报**\n- 可上强度",
            lark_bin="/opt/homebrew/bin/lark-cli",
            idempotency_key="daily_morning_brief:2026-12-08",
        )
        self.assertEqual(cmd[:6], ["/opt/homebrew/bin/lark-cli", "im", "+messages-send", "--as", "bot", "--user-id"])
        self.assertEqual(cmd[6], "ou_nested_abc123")
        self.assertIn("--markdown", cmd)
        self.assertIn("--idempotency-key", cmd)
        self.assertEqual(cmd[cmd.index("--idempotency-key") + 1], "daily_morning_brief:2026-12-08")

        # Long idempotency key gets hashed within <=50 chars
        cmd_long = notify.build_feishu_send_cmd("ou_nested_abc123", "hi", idempotency_key="x" * 90)
        idem_val = cmd_long[cmd_long.index("--idempotency-key") + 1]
        self.assertLessEqual(len(idem_val), 50)

    def test_feishu_suppression_sanitization_and_dispatch_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_data = Path(tmp) / "hub_data"
            tmp_data.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(aggregate, "DATA_DIR", tmp_data):
                # In test env, send_feishu MUST be suppressed and never call subprocess
                with mock.patch.object(notify.subprocess, "run") as m_sub:
                    r_sup = notify.send_feishu("标题", "正文")
                    self.assertFalse(r_sup["ok"])
                    self.assertEqual(r_sup.get("skipped"), "test_env")
                    m_sub.assert_not_called()

                # Outside test env: sensitive lines stripped, pure-sensitive blocked
                with (
                    mock.patch.object(notify, "is_test_or_suppressed_env", return_value=False),
                    mock.patch.object(notify, "is_quiet_hours", return_value=False),
                    mock.patch.object(notify, "resolve_lark_cli_bin", return_value="/opt/homebrew/bin/lark-cli"),
                    mock.patch.object(notify, "resolve_feishu_open_id", return_value="ou_user_mock_1"),
                ):
                    with mock.patch.object(notify.subprocess, "run") as m_sub_blk:
                        r_blk = notify.send_feishu("敏感", "账户余额 ¥500,000，持仓 1000 股")
                        self.assertFalse(r_blk["ok"])
                        self.assertIn("敏感", r_blk["error"])
                        m_sub_blk.assert_not_called()

                    # Missing bot permission error is parsed cleanly without blocking macOS channel
                    err_stderr = json.dumps({
                        "ok": False,
                        "identity": "bot",
                        "error": {
                            "type": "authorization",
                            "subtype": "missing_scope",
                            "code": 99991672,
                            "message": "missing im:message:send_as_bot",
                            "missing_scopes": ["im:message:send_as_bot"],
                            "console_url": "https://open.feishu.cn/app/cli_mock/auth",
                        },
                    })
                    with mock.patch.object(notify.subprocess, "run", return_value=mock.Mock(returncode=1, stdout="", stderr=err_stderr)):
                        res = notify.dispatch(
                            "每日晨报 · 12-08 周二",
                            "练：卧推 · 蛋白 152 g / 碳水 550 g",
                            feishu_body="**每日晨报**\n- 卧推 65 kg\n- 余额 ¥99,999（应被过滤）",
                            key="brief:2026-12-08",
                            category="chat",
                            deeplink="personos://chat",
                            channels=("macos", "feishu"),
                        )
                    self.assertTrue(res["sent"])
                    self.assertEqual(res["channels"], ["macos"])
                    self.assertIn("im:message:send_as_bot", res["channel_errors"]["feishu"])
                    self.assertEqual(res["channel_details"]["feishu"]["console_url"], "https://open.feishu.cn/app/cli_mock/auth")

                    # Default channels do NOT invoke feishu
                    with mock.patch.object(notify, "send_feishu") as m_default_f:
                        notify.dispatch("普通通知", "测试默认渠道", key="default_ch:1")
                        m_default_f.assert_not_called()

    def test_append_proactive_message_to_main_thread_idempotent_and_isolated(self) -> None:
        # Guard against touching real DATA_DIR during unit tests
        with mock.patch.object(aggregate, "DATA_DIR", ROOT / "hub" / "data"):
            guard_res = harness.append_proactive_message_to_main_thread(
                "**每日晨报**", dedup_key="daily_morning_brief:2026-12-08"
            )
            self.assertFalse(guard_res["written"])
            self.assertEqual(guard_res.get("skipped"), "test_env_real_data_dir")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_data = Path(tmp) / "hub_data"
            tmp_data.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(aggregate, "DATA_DIR", tmp_data):
                # Concurrent writes with identical dedup_key -> strictly written ONCE
                results: list[dict[str, object]] = []
                barrier = threading.Barrier(6)

                def worker() -> None:
                    barrier.wait()
                    results.append(
                        harness.append_proactive_message_to_main_thread(
                            "**每日晨报 · 12-08 周二**\n- 可上强度",
                            dedup_key="daily_morning_brief:2026-12-08",
                            proactive_meta={"kind": "routine", "routine_id": "daily_morning_brief"},
                        )
                    )

                threads = [threading.Thread(target=worker) for _ in range(6)]
                for th in threads:
                    th.start()
                for th in threads:
                    th.join(timeout=5)

                written = [r for r in results if r.get("written")]
                dups = [r for r in results if r.get("duplicate")]
                self.assertEqual(len(written), 1)
                self.assertEqual(len(dups), 5)

                main_t = harness.load_main_thread()
                self.assertEqual(len(main_t["messages"]), 1)
                self.assertEqual(main_t["messages"][0]["role"], "assistant")
                self.assertIn("每日晨报", main_t["messages"][0]["content"])

                # Next day's dedup_key writes cleanly as a second message
                r_next = harness.append_proactive_message_to_main_thread(
                    "**每日晨报 · 12-09 周三**\n- 降强度",
                    dedup_key="daily_morning_brief:2026-12-09",
                )
                self.assertTrue(r_next["written"])
                self.assertEqual(len(harness.load_main_thread()["messages"]), 2)


if __name__ == "__main__":
    unittest.main()
