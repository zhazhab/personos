"""End-to-end and unit tests for PersonOS Hub graceful draining, in-place os.execv hot reload,
persistent pending_queue recovery, and zombie state reconciliation."""
from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
HUB_DIR = ROOT / "hub"
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

import aggregate  # noqa: E402
import harness  # noqa: E402
import server  # noqa: E402
import subagents  # noqa: E402


FAKE_RELOAD_AGY = r"""#!/usr/bin/env python3
import json, sys, time

args = sys.argv[1:]
if "--version" in args:
    print("2.0.0-reload-test", flush=True)
    sys.exit(0)
if args and args[0] == "models":
    print("gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)")
    sys.exit(0)

prompt = args[-1] if args else ""
user_line = prompt.splitlines()[-1].strip() if prompt else ""
is_slow = "慢一点" in user_line

print(json.dumps({"event": "init", "conversation_id": "conv_reload_test"}), flush=True)
if is_slow:
    time.sleep(2.0)
else:
    time.sleep(0.12)

reply = f"OK_REPLY:{user_line}"
print(
    json.dumps({
        "event": "step_update",
        "step_update": {
            "step_type": "agent_response",
            "state": "DONE",
            "text_delta": reply,
            "usage": {"input_tokens": 50, "output_tokens": 20, "total_tokens": 70},
        },
    }),
    flush=True,
)
print(
    json.dumps({
        "event": "result",
        "result": {"conversation_id": "conv_reload_test", "status": "SUCCESS", "response": reply},
    }),
    flush=True,
)
"""


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_json(url: str, *, method: str = "GET", body: dict | None = None, headers: dict[str, str] | None = None, timeout: float = 5.0) -> tuple[int, dict, dict]:
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req_headers = dict(headers or {})
    if raw is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=raw, method=method, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8")), dict(resp.headers.items())
    except urllib.error.HTTPError as exc:
        try:
            try:
                data = json.loads(exc.read().decode("utf-8"))
            except Exception:
                data = {}
            return exc.code, data, dict(exc.headers.items())
        finally:
            exc.close()


def _wait_health(base_url: str, predicate, timeout_sec: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout_sec
    last_err: Exception | None = None
    last_data: dict | None = None
    while time.monotonic() < deadline:
        try:
            st, data, _ = _http_json(f"{base_url}/api/health", timeout=1.5)
            last_data = data
            if st == 200 and predicate(data):
                return data
        except Exception as exc:
            last_err = exc
        time.sleep(0.12)
    raise AssertionError(f"Timed out waiting for /api/health condition (last_data={last_data}, last_err={last_err})")


class TestHotReloadE2E(unittest.TestCase):
    def _spawn_isolated_hub(self, tmp_root: Path, port: int) -> tuple[subprocess.Popen, Path]:
        data_dir = tmp_root / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        fake_agy = tmp_root / "fake_agy.py"
        fake_agy.write_text(FAKE_RELOAD_AGY, encoding="utf-8")
        fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IXUSR | stat.S_IRUSR)

        cfg_path = data_dir / f"harness--{aggregate.safe_hostname()}.json"
        cfg_path.write_text(
            json.dumps({
                "schema_version": 1,
                "default_harness": "agy",
                "permission_mode": "workspace_write",
                "inject_context": False,
                "timeout_sec": 30,
                "harnesses": {
                    "agy": {"enabled": True, "binary": str(fake_agy), "model": "gemini-4-neon-xhigh", "effort": ""},
                    "claude": {"enabled": True, "binary": str(fake_agy), "model": "", "effort": ""},
                    "codex": {"enabled": True, "binary": str(fake_agy), "model": "", "effort": ""},
                },
            }),
            encoding="utf-8",
        )
        env = {
            **os.environ,
            "PERSONOS_DATA_DIR": str(data_dir),
            "PERSONOS_HERDR_DISABLE": "1",
            "PERSONOS_DISABLE_BG_SCHEDULER": "1",
            "PERSONOS_DISABLE_IDLE_DREAM": "1",
            "PERSONOS_DISABLE_NOTIFICATIONS": "1",
        }
        proc = subprocess.Popen(
            [sys.executable, str(HUB_DIR / "server.py"), "--port", str(port)],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        return proc, data_dir

    def _stop_proc(self, proc: subprocess.Popen) -> None:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass

    def test_drain_active_run_execv_reload_and_persistent_queue_resume(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personos-hot-reload-") as tmp:
            tmp_root = Path(tmp)
            port = _pick_free_port()
            base_url = f"http://127.0.0.1:{port}"
            proc, data_dir = self._spawn_isolated_hub(tmp_root, port)
            try:
                h0 = _wait_health(base_url, lambda d: d.get("ok") and not d.get("draining"))
                self.assertTrue(h0.get("boot_id"))
                self.assertTrue(h0.get("started_at"))
                self.assertIn("git_sha", h0)
                self.assertEqual(h0.get("active_runs"), 0)
                self.assertEqual(h0.get("pid"), proc.pid)

                # Capture Studio session cookie from index.html so we can verify it survives execv
                req_idx = urllib.request.Request(f"{base_url}/", method="GET")
                with urllib.request.urlopen(req_idx, timeout=3.0) as idx_resp:
                    set_cookie = idx_resp.headers.get("Set-Cookie") or ""
                self.assertIn(server.STUDIO_SESSION_COOKIE, set_cookie)
                cookie_pair = set_cookie.split(";", 1)[0].strip()

                # Start a slow SSE chat turn in a background thread
                sse_events: list[tuple[str, dict]] = []
                sse_started = threading.Event()
                sse_done = threading.Event()
                sse_err: list[Exception] = []

                def _run_slow_sse() -> None:
                    try:
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
                        payload = json.dumps({
                            "prompt": "慢一点执行第一轮",
                            "thread_id": "chat_main",
                            "stream": True,
                        }).encode("utf-8")
                        conn.request("POST", "/api/agent/chat", body=payload, headers={"Content-Type": "application/json"})
                        resp = conn.getresponse()
                        assert resp.status == 200, f"unexpected status {resp.status}"
                        ev_name = "message"
                        while True:
                            raw_line = resp.readline()
                            if not raw_line:
                                break
                            line = raw_line.decode("utf-8", errors="replace").strip()
                            if not line or line.startswith(":"):
                                continue
                            if line.startswith("event:"):
                                ev_name = line[6:].strip()
                            elif line.startswith("data:"):
                                obj = json.loads(line[5:].strip())
                                sse_events.append((ev_name, obj))
                                if ev_name == "meta":
                                    sse_started.set()
                        conn.close()
                    except Exception as exc:
                        sse_err.append(exc)
                    finally:
                        sse_started.set()
                        sse_done.set()

                t_sse = threading.Thread(target=_run_slow_sse, daemon=True)
                t_sse.start()
                self.assertTrue(sse_started.wait(timeout=6.0), "slow SSE turn never started")
                self.assertEqual(sse_err, [])

                # 1. Queue message A mid-run and confirm disk persistence in chats--<host>/pending_queue.json
                st_q1, q1, _ = _http_json(
                    f"{base_url}/api/agent/queue",
                    method="POST",
                    body={"prompt": "排队消息A", "thread_id": "chat_main", "client_request_id": "req_q_a"},
                )
                self.assertEqual(st_q1, 200)
                self.assertTrue(q1.get("queued"))
                q_file = data_dir / f"chats--{aggregate.safe_hostname()}" / "pending_queue.json"
                self.assertTrue(q_file.exists(), "pending_queue.json must be persisted atomically on enqueue")
                q_disk = json.loads(q_file.read_text(encoding="utf-8"))
                self.assertEqual([x["prompt"] for x in q_disk["queues"]["chat_main"]], ["排队消息A"])

                # 2. Trigger hot reload while turn 1 is still running
                st_rel, rel_res, _ = _http_json(
                    f"{base_url}/api/system/reload",
                    method="POST",
                    body={"timeout_sec": 30, "reason": "unittest"},
                )
                self.assertEqual(st_rel, 200)
                self.assertTrue(rel_res.get("ok"))
                self.assertTrue(rel_res.get("draining"))
                self.assertEqual(rel_res.get("boot_id"), h0["boot_id"])
                self.assertGreaterEqual(rel_res.get("active_runs", 0), 1)

                # 3. Verify /api/health reports draining == True while active run is in flight
                st_hd, h_drain, _ = _http_json(f"{base_url}/api/health")
                self.assertEqual(st_hd, 200)
                self.assertTrue(h_drain.get("draining"))
                self.assertGreaterEqual(h_drain.get("active_runs", 0), 1)

                # 4. Submitting a new chat message DURING draining must enqueue cleanly (HTTP 200 queued+draining)
                st_q2, q2, _ = _http_json(
                    f"{base_url}/api/agent/chat",
                    method="POST",
                    body={"prompt": "排水窗口新消息B", "thread_id": "chat_main", "stream": True, "client_request_id": "req_q_b"},
                )
                self.assertEqual(st_q2, 200)
                self.assertTrue(q2.get("queued"))
                self.assertTrue(q2.get("draining"))
                self.assertEqual(len(q2.get("queued_messages") or []), 2)

                # 5. Mutating non-queue ops during draining return 503 with Retry-After
                st_cmp, cmp_res, cmp_hdrs = _http_json(
                    f"{base_url}/api/agent/compact",
                    method="POST",
                    body={"thread_id": "chat_main"},
                )
                self.assertEqual(st_cmp, 503)
                self.assertTrue(cmp_res.get("draining"))
                self.assertEqual(cmp_hdrs.get("Retry-After"), "1")

                # 6. Wait for slow SSE turn 1 to finish naturally (NOT killed!) and verify server_reloading + done events
                self.assertTrue(sse_done.wait(timeout=10.0), "slow SSE turn did not finish cleanly")
                self.assertEqual(sse_err, [])
                ev_names = [n for n, _ in sse_events]
                self.assertIn("server_reloading", ev_names, f"missing server_reloading event in {ev_names}")
                self.assertIn("done", ev_names, f"active run should complete naturally before execv: {ev_names}")
                done_payload = next(d for n, d in sse_events if n == "done")
                self.assertIn("OK_REPLY:慢一点执行第一轮", done_payload.get("content") or "")

                # 7. Poll /api/health until new process image is live with changed boot_id, same PID, draining == False
                h1 = _wait_health(
                    base_url,
                    lambda d: d.get("ok") and not d.get("draining") and d.get("boot_id") != h0["boot_id"],
                    timeout_sec=12.0,
                )
                self.assertEqual(h1.get("pid"), h0["pid"], "in-place os.execv must keep the exact same PID")
                self.assertNotEqual(h1.get("boot_id"), h0["boot_id"])
                self.assertFalse(h1.get("draining"))

                # 8. Verify Studio session cookie survived execv (does not trigger a new Set-Cookie rotation)
                req_idx2 = urllib.request.Request(f"{base_url}/", method="GET", headers={"Cookie": cookie_pair})
                with urllib.request.urlopen(req_idx2, timeout=3.0) as idx_resp2:
                    self.assertIsNone(idx_resp2.headers.get("Set-Cookie"), "Studio session token should persist across hot reload")

                # 9. Wait for both persisted queued messages (A then B) to finish automatically on the new Hub
                deadline = time.monotonic() + 12.0
                final_thread: dict = {}
                while time.monotonic() < deadline:
                    st_m, final_thread, _ = _http_json(f"{base_url}/api/agent/main")
                    self.assertEqual(st_m, 200)
                    asst_replies = [m.get("content") or "" for m in (final_thread.get("messages") or []) if m.get("role") == "assistant"]
                    if (
                        not final_thread.get("is_running")
                        and not (final_thread.get("queued_messages") or [])
                        and any("OK_REPLY:排队消息A" in r for r in asst_replies)
                        and any("OK_REPLY:排水窗口新消息B" in r for r in asst_replies)
                    ):
                        break
                    time.sleep(0.15)

                asst_replies = [m.get("content") or "" for m in (final_thread.get("messages") or []) if m.get("role") == "assistant"]
                self.assertEqual(len(asst_replies), 3, f"expected 3 completed turns, got: {asst_replies}")
                self.assertIn("OK_REPLY:慢一点执行第一轮", asst_replies[0])
                self.assertIn("OK_REPLY:排队消息A", asst_replies[1])
                self.assertIn("OK_REPLY:排水窗口新消息B", asst_replies[2])
                self.assertFalse(final_thread.get("is_running"))
                self.assertIsNone(final_thread.get("active_run_id"))
                self.assertFalse(q_file.exists(), "pending_queue.json should be cleaned up once all entries are consumed")
            finally:
                self._stop_proc(proc)

    def test_reload_hub_script_sighup_and_graceful_sigterm(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personos-hot-reload-sig-") as tmp:
            tmp_root = Path(tmp)
            port = _pick_free_port()
            base_url = f"http://127.0.0.1:{port}"
            proc, _ = self._spawn_isolated_hub(tmp_root, port)
            try:
                h0 = _wait_health(base_url, lambda d: d.get("ok") and not d.get("draining"))

                # 1. Verify scripts/reload_hub.sh triggers reload & confirms boot_id switch
                res = subprocess.run(
                    ["zsh", str(ROOT / "scripts" / "reload_hub.sh"), "--port", str(port), "--timeout", "15", "--wait", "20"],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    timeout=25,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, f"reload_hub.sh failed: stdout={res.stdout} stderr={res.stderr}")
                self.assertIn("热升级完成", res.stdout)
                h1 = _wait_health(base_url, lambda d: d.get("ok") and not d.get("draining"))
                self.assertEqual(h1["pid"], h0["pid"])
                self.assertNotEqual(h1["boot_id"], h0["boot_id"])

                # 2. Verify SIGHUP also triggers in-place reload with same PID
                os.kill(proc.pid, signal.SIGHUP)
                h2 = _wait_health(
                    base_url,
                    lambda d: d.get("ok") and not d.get("draining") and d.get("boot_id") != h1["boot_id"],
                    timeout_sec=12.0,
                )
                self.assertEqual(h2["pid"], h0["pid"])
                self.assertNotEqual(h2["boot_id"], h1["boot_id"])

                # 3. Verify SIGTERM triggers graceful exit with code 0
                os.kill(proc.pid, signal.SIGTERM)
                rc = proc.wait(timeout=8)
                self.assertEqual(rc, 0, f"SIGTERM should exit cleanly with 0, got {rc}")
            finally:
                self._stop_proc(proc)


class TestStartupReconciliationAndGuards(unittest.TestCase):
    def test_harness_and_subagent_reconcile_clean_zombies_and_backfill_receipt(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personos-reconcile-") as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(aggregate, "DATA_DIR", data_dir):
                # Seed a main thread with stale transient keys on disk & a running subagent card
                cdir = harness.chats_dir()
                cdir.mkdir(parents=True, exist_ok=True)
                main_path = cdir / f"{harness.MAIN_THREAD_ID}.json"
                main_path.write_text(
                    json.dumps({
                        "id": harness.MAIN_THREAD_ID,
                        "title": harness.MAIN_THREAD_TITLE,
                        "harness": "agy",
                        "is_running": True,
                        "active_run_id": "run_zombie_123",
                        "messages": [
                            {
                                "id": "msg_1",
                                "role": "assistant",
                                "content": "已派发子任务",
                                "cards": [
                                    {"id": "card_z1", "type": "subagent", "subagent_id": "sub_zombie_01", "title": "僵尸子任务", "status": "running"}
                                ],
                            }
                        ],
                    }, ensure_ascii=False),
                    encoding="utf-8",
                )
                (cdir / "index.json").write_text(
                    json.dumps([{"id": harness.MAIN_THREAD_ID, "title": harness.MAIN_THREAD_TITLE, "is_running": True, "active_run_id": "run_zombie_123"}]),
                    encoding="utf-8",
                )

                # Seed one orphaned running subprocess subagent AND one completed subagent missing receipt
                sdir = subagents.subagents_dir()
                sdir.mkdir(parents=True, exist_ok=True)
                now_iso = harness._now_iso()
                zombie_sub = {
                    "id": "sub_zombie_01",
                    "parent_thread_id": harness.MAIN_THREAD_ID,
                    "backend": "subprocess",
                    "title": "僵尸子任务",
                    "goal": "test",
                    "role": "助手",
                    "harness": "agy",
                    "model": "",
                    "status": "running",
                    "status_text": "运行中",
                    "created_at": now_iso,
                    "updated_at": now_iso,
                }
                done_no_receipt = {
                    "id": "sub_done_02",
                    "parent_thread_id": harness.MAIN_THREAD_ID,
                    "backend": "subprocess",
                    "title": "漏发回执任务",
                    "goal": "test",
                    "role": "助手",
                    "harness": "agy",
                    "model": "",
                    "status": "completed",
                    "status_text": "已完成",
                    "output": "### Persona 工作报告\n- 状态：done\n- 完成：已核验完毕",
                    "summary": "已核验完毕",
                    "created_at": now_iso,
                    "finished_at": now_iso,
                    "updated_at": now_iso,
                }
                live_herdr = {
                    "id": "sub_herdr_03",
                    "parent_thread_id": harness.MAIN_THREAD_ID,
                    "backend": "herdr",
                    "herdr_pane_id": "pane_live_9",
                    "title": "存活的 Herdr 后台任务",
                    "goal": "test",
                    "role": "后台研发助手",
                    "harness": "agy",
                    "model": "",
                    "status": "running",
                    "status_text": "已在 Herdr 面板 pane_live_9 运行中…",
                    "created_at": now_iso,
                    "updated_at": now_iso,
                }
                (sdir / "sub_zombie_01.json").write_text(json.dumps(zombie_sub, ensure_ascii=False), encoding="utf-8")
                (sdir / "sub_done_02.json").write_text(json.dumps(done_no_receipt, ensure_ascii=False), encoding="utf-8")
                (sdir / "sub_herdr_03.json").write_text(json.dumps(live_herdr, ensure_ascii=False), encoding="utf-8")
                (sdir / "index.json").write_text(
                    json.dumps([subagents._summary_of(zombie_sub), subagents._summary_of(done_no_receipt), subagents._summary_of(live_herdr)], ensure_ascii=False),
                    encoding="utf-8",
                )

                try:
                    h_stats = harness.reconcile_on_startup()
                    s_stats = subagents.reconcile_on_startup()

                    self.assertEqual(h_stats["cleaned_threads"], 1)
                    self.assertEqual(s_stats["interrupted"], 1)
                    self.assertEqual(s_stats["receipts_backfilled"], 1)
                    self.assertEqual(s_stats["rehydrated_herdr"], 1)
                    self.assertIsNotNone(subagents.get_subagent_run("sub_herdr_03"))
                    self.assertEqual(subagents.active_subprocess_run_count(), 0)
                finally:
                    with subagents._SUBAGENT_RUNS_LOCK:
                        subagents._SUBAGENT_RUNS.pop("sub_herdr_03", None)
                        subagents._SUBAGENT_BACKENDS.pop("sub_herdr_03", None)

                # Verify disk thread has no transient keys, card updated to failed, and both receipts emitted
                disk_main = json.loads(main_path.read_text(encoding="utf-8"))
                self.assertNotIn("is_running", disk_main)
                self.assertNotIn("active_run_id", disk_main)
                loaded = harness.load_main_thread()
                self.assertFalse(loaded["is_running"])
                self.assertIsNone(loaded["active_run_id"])
                card = loaded["messages"][0]["cards"][0]
                self.assertEqual(card["status"], "failed")
                receipt_sub_ids = {
                    m["receipt"]["subagent_id"]
                    for m in loaded["messages"]
                    if isinstance(m.get("receipt"), dict)
                }
                self.assertIn("sub_zombie_01", receipt_sub_ids)
                self.assertIn("sub_done_02", receipt_sub_ids)

    def test_reload_endpoint_rejects_mobile_route_and_non_loopback_host(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personos-reload-guard-") as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(aggregate, "DATA_DIR", data_dir):
                srv = server.PersonOSHTTPServer(("127.0.0.1", 0), server.PersonOSHandler)
                port = srv.server_port
                tok = server.get_or_create_mobile_token()
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    # /api/v1/system/reload is NOT exposed even with valid mobile Bearer token
                    st_mob, _, _ = _http_json(
                        f"http://127.0.0.1:{port}/api/v1/system/reload",
                        method="POST",
                        body={},
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                    self.assertEqual(st_mob, 404)

                    # Proxy header / spoofed host on /api/system/reload is rejected with 403
                    st_proxy, _, _ = _http_json(
                        f"http://127.0.0.1:{port}/api/system/reload",
                        method="POST",
                        body={},
                        headers={"X-Forwarded-For": "192.168.1.99"},
                    )
                    self.assertEqual(st_proxy, 403)
                finally:
                    srv.shutdown()
                    srv.server_close()


if __name__ == "__main__":
    unittest.main()
