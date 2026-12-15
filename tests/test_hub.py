"""Unit tests for personos hub aggregation and diagnostics."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

HUB_DIR = Path(__file__).resolve().parent.parent / "hub"
sys.path.insert(0, str(HUB_DIR))

import aggregate  # noqa: E402
import body_service  # noqa: E402
import doctor  # noqa: E402
import heartbeat  # noqa: E402
import server  # noqa: E402


class TestHubAggregate(unittest.TestCase):
    def test_build_brief_with_mock_domains(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            body_snap = root / "domains" / "body-tracing" / "data" / "unified" / "snapshot.json"
            body_snap.parent.mkdir(parents=True)
            body_snap.write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "generated_at": "2026-11-27T00:00:00+00:00",
                        "as_of_date": "2026-11-27",
                        "readiness": {
                            "level": "green",
                            "recommendation": "GO",
                            "data_lag_days": 0,
                            "reasons": [],
                            "signals": {
                                "hrv": {"overnight_value": 78.2},
                                "rhr": {"value": 56.0},
                                "sleep": {"hours": 7.6},
                            },
                        },
                        "body_composition": {"weight_kg": 74.8, "weight_date": "2026-11-27"},
                        "cycling": {"ftp": 220, "wkg": 2.94, "ctl": 55, "atl": 52, "tsb": 3, "acwr": 1.05, "tss_7d": 480},
                        "strength": {"current_week": 6, "phase_label": "力量阶段", "recorded_sessions_total": 10, "planned_sessions_total": 36},
                    }
                ),
                encoding="utf-8",
            )

            port_export = root / "domains" / "portfolio" / "devices" / "mac-a" / "today.json"
            port_export.parent.mkdir(parents=True)
            port_export.write_text(
                json.dumps(
                    {
                        "schemaVersion": 2,
                        "generatedAt": "2026-11-27T01:00:00+00:00",
                        "stale": False,
                        "staleReasons": [],
                        "producer": {"deviceId": "mac-a", "deviceName": "TestMac"},
                        "valuation": {
                            "valuationDate": "2026-11-27",
                            "complete": True,
                            "pricedHoldings": 5,
                            "totalHoldings": 5,
                            "totalValueCny": 9999999.0,
                        },
                        "portfolio": {"holdingsAsOf": "2026-11-27", "totalValueCny": 9999999.0},
                        "ledger": {
                            "syncComplete": True,
                            "eventCount": 20,
                            "contentHash": "abc123",
                            "conflicts": [],
                            "possibleDuplicates": [],
                        },
                        "market": {"conflicts": []},
                        "performance": {"sinceInception": 0.12, "year": 0.1, "month": 0.02, "annualizedStatus": "projected"},
                    }
                ),
                encoding="utf-8",
            )

            wiki_doc = root / "domains" / "llm-wiki" / "20-wiki" / "investing" / "decisions" / "chat-conclusions.md"
            wiki_doc.parent.mkdir(parents=True)
            wiki_doc.write_text(
                "---\nupdated: 2026-11-26\n---\n# 决策\n\n## 待决定与待跟踪\n\n- **公司 A**：等 Q3 财报。\n\n## 已沉淀结论\n\n- 其他\n",
                encoding="utf-8",
            )

            cf_snap = root / "domains" / "cashflow" / "data" / "snapshot.json"
            cf_snap.parent.mkdir(parents=True)
            cf_snap.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "generated_at": "2026-11-27T02:00:00+00:00",
                        "as_of_date": "2026-11-27",
                        "sources": {"cmb_statements": 1},
                        "summary": {
                            "active_subscriptions_count": 3,
                            "at_risk_subscriptions_count": 0,
                            "estimated_monthly_subs_cny": 350.0,
                            "current_month": "2026-11",
                            "budget_used_pct": 42.0,
                            "total_transactions": 15,
                        },
                        "alerts": [],
                    }
                ),
                encoding="utf-8",
            )

            feed_snap = root / "domains" / "feed" / "data" / "snapshot.json"
            feed_snap.parent.mkdir(parents=True)
            feed_snap.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "generated_at": "2026-11-27T04:00:00+00:00",
                        "as_of_date": "2026-11-27",
                        "summary": {
                            "visible_count": 1,
                            "saved_count": 0,
                            "sources_ok": 1,
                            "sources_enabled": 1,
                            "by_topic": {"ai_eng": 1},
                        },
                        "highlights": [
                            {
                                "id": "f1",
                                "topic": "ai_eng",
                                "topic_label": "AI 与工程",
                                "title": "Agentic Coding Harness Deep Dive",
                                "url": "https://example.com/harness",
                                "source_name": "Simon Willison",
                            }
                        ],
                        "items": [],
                    }
                ),
                encoding="utf-8",
            )

            reg = root / "registry.json"
            reg.write_text((Path(__file__).resolve().parent.parent / "registry.json").read_text(encoding="utf-8"), encoding="utf-8")

            now = datetime(2026, 11, 27, 6, 0, tzinfo=timezone.utc)
            with mock.patch.object(aggregate, "ROOT", root), mock.patch.object(aggregate, "REGISTRY_PATH", reg):
                brief = aggregate.build_brief(now=now)
                md = aggregate.format_markdown(brief)

            self.assertEqual(brief["status"], "ok")
            self.assertEqual(brief["domains"]["body"]["summary"]["cycling"]["ftp"], 220)
            self.assertEqual(brief["domains"]["portfolio"]["summary"]["event_count"], 20)
            # Privacy invariant: exact portfolio total value must never leak into brief or markdown.
            self.assertNotIn("9999999", json.dumps(brief))
            self.assertNotIn("9999999", md)
            self.assertEqual(brief["domains"]["investing-wiki"]["summary"]["pending_count"], 1)
            self.assertIn("公司 A", md)

    def test_portfolio_prefers_latest_non_stale_and_flags_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dom = root / "domains" / "portfolio"
            stale_p = dom / "devices" / "mac-new-stale" / "today.json"
            fresh_p = dom / "devices" / "mac-fresh" / "today.json"
            stale_p.parent.mkdir(parents=True)
            fresh_p.parent.mkdir(parents=True)
            stale_p.write_text(
                json.dumps(
                    {
                        "generatedAt": "2026-11-27T05:00:00+00:00",
                        "stale": True,
                        "staleReasons": ["lag"],
                        "producer": {"deviceId": "mac-new-stale", "deviceName": "StaleMac"},
                    }
                ),
                encoding="utf-8",
            )
            fresh_p.write_text(
                json.dumps(
                    {
                        "generatedAt": "2026-11-27T04:00:00+00:00",
                        "stale": False,
                        "producer": {"deviceId": "mac-fresh", "deviceName": "FreshMac"},
                        "valuation": {"valuationDate": "2026-11-27", "complete": True, "pricedHoldings": 2, "totalHoldings": 2},
                        "portfolio": {"holdingsAsOf": "2026-11-27"},
                        "ledger": {"syncComplete": True, "eventCount": 12, "conflicts": [{"id": "c1"}], "possibleDuplicates": []},
                        "market": {"conflicts": []},
                        "performance": {},
                    }
                ),
                encoding="utf-8",
            )
            now = datetime(2026, 11, 27, 6, 0, tzinfo=timezone.utc)
            with mock.patch.object(aggregate, "ROOT", root):
                res = aggregate.extract_portfolio(dom, "devices/*/today.json", now, 36)
            self.assertEqual(res["summary"]["producer_device_id"], "mac-fresh")
            self.assertEqual(res["status"], "degraded")
            self.assertIn("ledger_conflicts=1", res["issues"])

    def test_doctor_checks_web_plist_and_antigravity_automation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "CloudDocs" / "personos"
            home = base / "home"
            la_dir = home / "Library" / "LaunchAgents"
            la_dir.mkdir(parents=True)
            web_plist = la_dir / "com.body-tracing.web.plist"
            web_plist.write_text("<string>/Old/body-tracing/web/server.py</string>", encoding="utf-8")

            sidecar = home / ".gemini" / "config" / "sidecars" / "weekly-sports-science-watch" / "sidecar.json"
            sidecar.parent.mkdir(parents=True)
            sidecar.write_text(
                json.dumps({"args": ["Read /Users/x/Library/Mobile Documents/com~apple~CloudDocs/body-tracing/SKILL.md"]}),
                encoding="utf-8",
            )

            la_findings = doctor.check_launch_agents(root, home_dir=home)
            self.assertEqual(la_findings, [("error", "LaunchAgent com.body-tracing.web.plist 仍指向旧路径，请运行 scripts/install-macos.sh 更新")])

            auto_findings = doctor.check_antigravity_automations(root, home_dir=home)
            self.assertEqual(
                auto_findings,
                [("error", "Antigravity 自动化 weekly-sports-science-watch 仍包含旧 iCloud 路径，请更新为 personos/domains/*")],
            )

            web_plist.write_text(f"<string>{root}/domains/body-tracing/web/server.py</string>", encoding="utf-8")
            sidecar.write_text(json.dumps({"args": [f"Read {root}/domains/body-tracing/SKILL.md"]}), encoding="utf-8")
            self.assertEqual(doctor.check_launch_agents(root, home_dir=home)[0][0], "ok")
            self.assertEqual(doctor.check_antigravity_automations(root, home_dir=home)[0][0], "ok")

            # launchd probe: a correctly bound agent that keeps failing or isn't loaded must surface
            failing = doctor.check_launch_agents(root, home_dir=home, probe=lambda label: (True, 78))
            self.assertEqual(failing[0][0], "error")
            self.assertIn("退出码 78", failing[0][1])
            unloaded = doctor.check_launch_agents(root, home_dir=home, probe=lambda label: (False, None))
            self.assertEqual(unloaded[0][0], "warn")
            healthy = doctor.check_launch_agents(root, home_dir=home, probe=lambda label: (True, None))
            self.assertEqual(healthy[0][0], "ok")

    def test_server_portfolio_privacy_and_doc_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            port_export = root / "domains" / "portfolio" / "devices" / "mac-a" / "today.json"
            port_export.parent.mkdir(parents=True)
            port_export.write_text(
                json.dumps(
                    {
                        "schemaVersion": 2,
                        "generatedAt": "2026-11-28T00:00:00+00:00",
                        "stale": False,
                        "producer": {"deviceId": "mac-a", "deviceName": "MacA"},
                        "valuation": {"valuationDate": "2026-11-28", "complete": True, "pricedHoldings": 2, "totalHoldings": 2, "totalValueCny": 8888888.0},
                        "portfolio": {
                            "holdingsAsOf": "2026-11-28",
                            "totalValueCny": 8888888.0,
                            "holdings": [
                                {
                                    "securityId": "hk-0700",
                                    "name": "腾讯控股",
                                    "ticker": "0700",
                                    "exchange": "HKEX",
                                    "currency": "HKD",
                                    "assetType": "equity",
                                    "marketValueCny": 6000000.0,
                                    "shares": 77777,
                                    "averageCost": 321.5,
                                    "price": 456.7,
                                    "returnRate": 42.0,
                                    "unrealizedPnlCny": 1500000.0,
                                },
                                {
                                    "securityId": "us-goog",
                                    "name": "Alphabet",
                                    "ticker": "GOOG",
                                    "exchange": "NASDAQ",
                                    "currency": "USD",
                                    "assetType": "equity",
                                    "marketValueCny": 2888888.0,
                                    "shares": 4321,
                                    "averageCost": 140.0,
                                    "price": 180.0,
                                    "returnRate": 28.0,
                                    "unrealizedPnlCny": 500000.0,
                                },
                            ],
                        },
                        "ledger": {"syncComplete": True, "eventCount": 10, "contentHash": "abcdef1234567890", "conflicts": [], "possibleDuplicates": []},
                        "market": {"conflicts": [], "observationCount": 100},
                        "performance": {"sinceInception": 25.0, "year": 18.0, "month": 3.0},
                    }
                ),
                encoding="utf-8",
            )

            wiki_card = root / "domains" / "llm-wiki" / "20-wiki" / "investing" / "companies" / "acme" / "index.md"
            wiki_card.parent.mkdir(parents=True)
            wiki_card.write_text("---\ncompany: Acme\nverdict: good_business\n---\n# Acme\n\n**一句话结论：好生意。**\n", encoding="utf-8")

            secret_file = root / "domains" / "llm-wiki" / "30-records" / "secret.md"
            secret_file.parent.mkdir(parents=True)
            secret_file.write_text("private", encoding="utf-8")

            now = datetime(2026, 11, 28, 1, 0, tzinfo=timezone.utc)
            with mock.patch.object(aggregate, "ROOT", root):
                port = server.load_portfolio_payload(now)
                raw_json = json.dumps(port, ensure_ascii=False)
                # Strict privacy: zero absolute money/share/cost fields allowed
                for forbidden in ("8888888", "6000000", "77777", "321.5", "1500000", "marketValueCny", "averageCost", "shares"):
                    self.assertNotIn(forbidden, raw_json)
                self.assertEqual(len(port["holdings"]), 2)
                self.assertAlmostEqual(sum(h["weightPct"] for h in port["holdings"]), 100.0, delta=0.1)

                ok_doc, err = server.read_allowed_doc("wiki", "20-wiki/investing/companies/acme/index.md")
                self.assertIsNone(err)
                self.assertEqual(ok_doc["meta"]["company"], "Acme")

                bad_doc, err2 = server.read_allowed_doc("wiki", "30-records/secret.md")
                self.assertIsNone(bad_doc)
                self.assertEqual(err2, "forbidden_prefix")

                trav_doc, err3 = server.read_allowed_doc("wiki", "../../portfolio/devices/mac-a/today.json")
                self.assertIsNone(trav_doc)
                self.assertEqual(err3, "invalid_path")

    def test_heartbeat_urgent_detection_and_24h_dedup(self) -> None:
        mock_state = {
            "cashflow": {"alerts": [{"id": "bp1", "severity": "high", "title": "扣款失败"}]},
            "body": {"as_of_date": "2026-11-28", "readiness": {"level": "red", "recommendation": "REST", "data_lag_days": 0, "reasons": ["HRV 低"]}},
            "investing": {"companies": [{"slug": "nvidia", "company": "NVIDIA", "next_review": "2026-12-01", "days_to_review": 3}]},
            "portfolio": {"ledger": {"conflictsCount": 0}},
            "system": {"error_count": 0},
        }
        urgent = heartbeat.collect_urgent_notifications(mock_state)
        self.assertEqual(len(urgent), 3)

        now = datetime(2026, 11, 28, 10, 0, tzinfo=timezone.utc)
        fresh1 = heartbeat.filter_unnotified(urgent, {}, now)
        self.assertEqual(len(fresh1), 3)

        seen = {item["fp"]: now.isoformat() for item in fresh1}
        fresh2 = heartbeat.filter_unnotified(urgent, seen, now)
        self.assertEqual(len(fresh2), 0)
        self.assertTrue(heartbeat.is_quiet_hours(datetime(2026, 11, 28, 23, 30)))
        self.assertFalse(heartbeat.is_quiet_hours(datetime(2026, 11, 28, 9, 0)))

    def test_v1_mobile_api_auth_isolation_and_proxy(self) -> None:
        import threading
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "hub" / "data"
            data_dir.mkdir(parents=True)
            legacy_tok = root / "domains" / "body-tracing" / "data" / "health" / ".mobile_token"
            legacy_tok.parent.mkdir(parents=True)
            token_val = "a" * 64
            legacy_tok.write_text(token_val + "\n", encoding="utf-8")

            reg = root / "registry.json"
            reg.write_text((Path(__file__).resolve().parent.parent / "registry.json").read_text(encoding="utf-8"), encoding="utf-8")

            with (
                mock.patch.object(aggregate, "ROOT", root),
                mock.patch.object(aggregate, "DATA_DIR", data_dir),
                mock.patch.object(aggregate, "REGISTRY_PATH", reg),
                mock.patch.object(server, "LAN_MODE", True),
                mock.patch.object(server, "proxy_body_mobile", return_value=(200, {"ok": True, "intake": {"water_ml": 300}})) as m_proxy,
            ):
                httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.PersonOSHandler)
                port = httpd.server_address[1]
                t = threading.Thread(target=httpd.serve_forever, daemon=True)
                t.start()
                try:
                    # 1. /api/v1/ping rejects missing token (401)
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/ping")
                    self.assertEqual(ctx.exception.code, 401)

                    # 2. /api/v1/ping succeeds with seeded legacy Bearer token
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/v1/ping",
                        headers={"Authorization": f"Bearer {token_val}"},
                    )
                    with urllib.request.urlopen(req) as resp:
                        ping_body = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(ping_body["ok"])
                    self.assertEqual(ping_body["api_version"], "v1")
                    self.assertEqual(ping_body["transport_mode"], "lan")

                    # 3. /api/v1/snapshot returns unified mobile snapshot
                    req_snap = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/v1/snapshot",
                        headers={"Authorization": f"Bearer {token_val}"},
                    )
                    with urllib.request.urlopen(req_snap) as resp:
                        snap_body = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(snap_body["api_version"], "v1")
                    self.assertIn("triage_queue", snap_body)
                    self.assertIn("cashflow", snap_body)

                    # 4. POST /api/v1/body/intake proxies cleanly to body-tracing and attaches snapshot
                    req_post = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/v1/body/intake",
                        data=json.dumps({"action": "log", "kind": "water", "amount": 300}).encode("utf-8"),
                        headers={
                            "Authorization": f"Bearer {token_val}",
                            "Content-Type": "application/json",
                        },
                        method="POST",
                    )
                    with urllib.request.urlopen(req_post) as resp:
                        post_body = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(post_body["ok"])
                    self.assertIn("snapshot", post_body)
                    m_proxy.assert_called_once()

                    # 4b. Replayed write with the same Idempotency-Key is not proxied again
                    def _intake_with_key(key: str) -> dict:
                        r = urllib.request.Request(
                            f"http://127.0.0.1:{port}/api/v1/body/intake",
                            data=json.dumps({"action": "log", "kind": "water", "amount": 300}).encode("utf-8"),
                            headers={
                                "Authorization": f"Bearer {token_val}",
                                "Content-Type": "application/json",
                                "Idempotency-Key": key,
                            },
                            method="POST",
                        )
                        with urllib.request.urlopen(r) as resp:
                            return json.loads(resp.read().decode("utf-8"))

                    m_proxy.reset_mock()
                    first = _intake_with_key("op-123")
                    replay = _intake_with_key("op-123")
                    self.assertTrue(first["ok"])
                    self.assertTrue(replay.get("idempotent_replay"))
                    self.assertEqual(m_proxy.call_count, 1)
                    _intake_with_key("op-456")
                    self.assertEqual(m_proxy.call_count, 2)

                    # 4c. Mobile /api/v1/routines/run requires auth and returns compact result + snapshot
                    with self.assertRaises(urllib.error.HTTPError) as ctx_rt_unauth:
                        urllib.request.urlopen(
                            urllib.request.Request(
                                f"http://127.0.0.1:{port}/api/v1/routines/run",
                                data=json.dumps({"id": "__due__"}).encode("utf-8"),
                                headers={"Content-Type": "application/json"},
                                method="POST",
                            )
                        )
                    self.assertEqual(ctx_rt_unauth.exception.code, 401)
                    with mock.patch.object(server.routine_runner, "run_due_routines", return_value={"executed_count": 1, "skipped_count": 0}):
                        req_rt = urllib.request.Request(
                            f"http://127.0.0.1:{port}/api/v1/routines/run",
                            data=json.dumps({"id": "__due__", "sync": False}).encode("utf-8"),
                            headers={
                                "Authorization": f"Bearer {token_val}",
                                "Content-Type": "application/json",
                            },
                            method="POST",
                        )
                        with urllib.request.urlopen(req_rt) as resp:
                            rt_body = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(rt_body["ok"])
                    self.assertEqual(rt_body["result"]["executed_count"], 1)
                    self.assertIn("snapshot", rt_body)

                    # 5. Loopback-only /api/pairing rejects mismatched Host header and reverse-proxy headers (403)
                    req_lan_host = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/pairing",
                        headers={"Host": f"192.168.1.99:{port}"},
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx2:
                        urllib.request.urlopen(req_lan_host)
                    self.assertEqual(ctx2.exception.code, 403)
                    for proxy_hdrs in (
                        {"X-Forwarded-For": "100.64.0.2"},
                        {"Tailscale-User-Login": "me@example.com"},
                        {"CF-Connecting-IP": "203.0.113.10"},
                    ):
                        req_proxied = urllib.request.Request(
                            f"http://127.0.0.1:{port}/api/pairing",
                            headers=proxy_hdrs,
                        )
                        with self.assertRaises(urllib.error.HTTPError) as ctx_proxy:
                            urllib.request.urlopen(req_proxied)
                        self.assertEqual(ctx_proxy.exception.code, 403)
                    # Authorized /api/v1/* still succeeds through reverse proxies (e.g. Tailscale Serve)
                    req_proxied_v1 = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/v1/ping",
                        headers={
                            "Authorization": f"Bearer {token_val}",
                            "X-Forwarded-For": "100.64.0.2",
                            "Tailscale-User-Login": "me@example.com",
                        },
                    )
                    with urllib.request.urlopen(req_proxied_v1) as resp:
                        self.assertEqual(resp.status, 200)

                    # 5b. Static assets revalidate via ETag (304) and JSON compresses when gzip is accepted
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/app.js") as resp:
                        etag = resp.headers.get("ETag")
                        self.assertTrue(etag)
                        self.assertEqual(resp.headers.get("Cache-Control"), "no-cache")
                    with self.assertRaises(urllib.error.HTTPError) as ctx304:
                        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/app.js", headers={"If-None-Match": etag}))
                    self.assertEqual(ctx304.exception.code, 304)
                    import gzip as _gzip
                    req_gz = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/v1/snapshot",
                        headers={"Authorization": f"Bearer {token_val}", "Accept-Encoding": "gzip"},
                    )
                    with urllib.request.urlopen(req_gz) as resp:
                        self.assertEqual(resp.headers.get("Content-Encoding"), "gzip")
                        gz_body = json.loads(_gzip.decompress(resp.read()).decode("utf-8"))
                    self.assertIn("triage_queue", gz_body)
                    ids = [t.get("id") for t in gz_body["triage_queue"]]
                    self.assertTrue(all(ids))
                    self.assertEqual(len(ids), len(set(ids)))

                    # 6. Local POSTs reject cross-site browser requests (CSRF), allow same-origin
                    for hdrs in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
                        req_csrf = urllib.request.Request(
                            f"http://127.0.0.1:{port}/api/refresh",
                            data=b"{}",
                            headers={"Content-Type": "application/json", **hdrs},
                            method="POST",
                        )
                        with self.assertRaises(urllib.error.HTTPError) as ctx3:
                            urllib.request.urlopen(req_csrf)
                        self.assertEqual(ctx3.exception.code, 403)
                    req_same = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/refresh",
                        data=b"{}",
                        headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req_same) as resp:
                        self.assertEqual(resp.status, 200)
                finally:
                    httpd.shutdown()
                    httpd.server_close()

    def test_inprocess_body_service_and_single_backend_hub(self) -> None:
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer

        real_body_root = (Path(__file__).resolve().parent.parent / "domains" / "body-tracing").resolve()
        if not (real_body_root / "core" / "aggregate.py").is_file():
            self.skipTest("domains/body-tracing not linked in this environment")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            body_data = tmp_path / "body_data"
            hub_data = tmp_path / "hub_data"
            hub_data.mkdir(parents=True)
            token_val = "b" * 64
            (hub_data / ".mobile_token").write_text(token_val + "\n", encoding="utf-8")

            # 1. Direct in-process body_service dispatch (zero :8785 HTTP server)
            st, ping = body_service.dispatch("/api/mobile/ping", method="GET")
            self.assertEqual(st, 200)
            self.assertTrue(ping["ok"])
            self.assertEqual(ping["app"], "personos-body-inprocess")

            st, bad_push = body_service.dispatch(
                "/api/mobile/health/push",
                method="POST",
                raw_body=json.dumps({"schema": "wrong"}).encode("utf-8"),
                body_root=real_body_root,
                data_root=body_data,
                trigger_bg_sync=False,
            )
            self.assertEqual(st, 400)
            self.assertIn("error", bad_push)

            st, push_res = body_service.dispatch(
                "/api/mobile/health/push",
                method="POST",
                raw_body=json.dumps(
                    {
                        "schema": "body-tracing-ios-v1",
                        "device_name": "TestPhone",
                        "days": [{"date": "2026-12-01", "sleep_hours": 7.6, "hrv_ms": 62.0, "rhr_bpm": 48.0}],
                        "workouts": [],
                    }
                ).encode("utf-8"),
                body_root=real_body_root,
                data_root=body_data,
                trigger_bg_sync=False,
            )
            self.assertEqual(st, 200, push_res)
            self.assertTrue(push_res["ok"])
            self.assertEqual(push_res["stored_companion_days"], 1)
            self.assertTrue((body_data / "health" / "inbox" / "ios_companion_latest.json").is_file())
            self.assertTrue((body_data / "unified" / "snapshot.json").is_file())

            st, checkin_res = body_service.dispatch(
                "/api/mobile/checkin",
                method="POST",
                raw_body=json.dumps({"date": "2026-12-01", "weight_kg": 73.2, "note": "状态不错"}).encode("utf-8"),
                body_root=real_body_root,
                data_root=body_data,
                trigger_bg_sync=False,
            )
            self.assertEqual(st, 200, checkin_res)
            self.assertTrue(checkin_res["ok"])
            self.assertTrue((body_data / "health" / "manual.json").is_file())

            # 2. Full Hub HTTP round-trip using in-process mode (BODY_SERVICE_URL == "")
            with (
                mock.patch.object(aggregate, "DATA_DIR", hub_data),
                mock.patch.object(body_service, "BODY_DATA_DIR_OVERRIDE", body_data),
                mock.patch.object(server, "BODY_SERVICE_URL", ""),
                mock.patch.object(server, "LAN_MODE", True),
            ):
                httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.PersonOSHandler)
                port = httpd.server_address[1]
                t = threading.Thread(target=httpd.serve_forever, daemon=True)
                t.start()
                try:
                    req_log = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/v1/body/intake",
                        data=json.dumps({"action": "log", "kind": "water", "amount": 350, "note": "单后端测试"}).encode("utf-8"),
                        headers={"Authorization": f"Bearer {token_val}", "Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req_log) as resp:
                        logged = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(logged["ok"])
                    self.assertGreaterEqual((logged.get("intake") or {}).get("water_ml", 0), 350)

                    req_get = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/body/intake",
                        method="GET",
                    )
                    with urllib.request.urlopen(req_get) as resp:
                        got = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(got["ok"])
                    self.assertGreaterEqual((got.get("intake") or {}).get("water_ml", 0), 350)

                    req_undo = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/body/intake",
                        data=json.dumps({"action": "undo", "kind": "water"}).encode("utf-8"),
                        headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req_undo) as resp:
                        undone = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(undone["ok"])
                    self.assertTrue(undone.get("undone"))
                    self.assertEqual((undone.get("intake") or {}).get("water_ml"), 0)
                finally:
                    httpd.shutdown()
                    httpd.server_close()

    def test_single_backend_doctor_and_optional_portfolio_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "CloudDocs" / "personos"
            home = base / "home"
            la_dir = home / "Library" / "LaunchAgents"
            la_dir.mkdir(parents=True)
            # Only single-backend agents exist (no com.body-tracing.web, no com.local.portfolio.dashboard/menubar)
            (la_dir / "com.personos.hub.plist").write_text(f"<string>{root}/hub/server.py</string>", encoding="utf-8")
            (la_dir / "com.body-tracing.sync.plist").write_text(f"<string>{root}/domains/body-tracing/core/sync_all.py</string>", encoding="utf-8")
            (la_dir / "com.local.portfolio.refresh.plist").write_text(f"<string>{root}/domains/portfolio</string>", encoding="utf-8")
            findings = doctor.check_launch_agents(root, home_dir=home, probe=lambda label: (True, 0))
            self.assertEqual(len(findings), 3)
            self.assertTrue(all(lvl == "ok" for lvl, _ in findings))

        # When Portfolio dashboard is not listening, dashboard_url is None instead of a dead :8765 link
        with mock.patch.object(server, "_PORTFOLIO_DASH_CACHE", None), mock.patch("socket.create_connection", side_effect=OSError("refused")):
            self.assertIsNone(server._detect_portfolio_dashboard_url())


if __name__ == "__main__":
    unittest.main()
