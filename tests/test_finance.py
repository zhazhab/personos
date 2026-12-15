#!/usr/bin/env python3
"""Unit & HTTP API tests for unified Finance Phase 1 (aggregate, finance.py, server APIs, personos-tool)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "hub") not in sys.path:
    sys.path.insert(0, str(ROOT / "hub"))

import a2a  # noqa: E402
import aggregate  # noqa: E402
import finance  # noqa: E402
import portfolio_bridge  # noqa: E402
import server  # noqa: E402


class TestFinancePhase1(unittest.TestCase):
    def test_aggregate_selects_latest_device_cashflow_and_redacts_brief(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cf_data = root / "domains" / "cashflow" / "data"
            # Legacy snapshot (older)
            cf_data.mkdir(parents=True)
            (cf_data / "snapshot.json").write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "generated_at": "2026-11-01T00:00:00+00:00",
                        "as_of_date": "2026-11-01",
                        "sources": {"cmb_statements": 1},
                        "summary": {"estimated_monthly_subs_cny": 777.77, "current_month": "2026-11", "budget_used_pct": 10.0, "total_transactions": 1},
                        "alerts": [],
                    }
                ),
                encoding="utf-8",
            )
            # Two device snapshots: mac-b is newer
            for host, ts, subs_cny, bal in (
                ("mac-a", "2026-12-01T08:00:00+00:00", 888.88, 111111.0),
                ("mac-b", "2026-12-05T08:00:00+00:00", 999.99, 234567.89),
            ):
                p = cf_data / "devices" / host / "snapshot.json"
                p.parent.mkdir(parents=True)
                p.write_text(
                    json.dumps(
                        {
                            "schema_version": 3,
                            "producer_host": host,
                            "generated_at": ts,
                            "as_of_date": ts[:10],
                            "sources": {"cmb_statements": 3},
                            "summary": {
                                "active_subscriptions_count": 4,
                                "at_risk_subscriptions_count": 1,
                                "estimated_monthly_subs_cny": subs_cny,
                                "current_month": "2026-12",
                                "current_month_spend_cny": 54321.0,
                                "budget_used_pct": 66.5,
                                "total_transactions": 42,
                                "accounts_count": 2,
                            },
                            "accounts_overview": {
                                "accounts_count": 2,
                                "liquid_cash_cny": bal,
                                "has_cash_anchor": True,
                                "stale_accounts": [],
                            },
                            "alerts": [
                                {"id": "a1", "severity": "high", "kind": "budget_overrun", "title": "2026-12 超支 ¥54,321.00"},
                            ],
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )

            now = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
            with mock.patch.object(aggregate, "ROOT", root):
                chosen, data, err, _ = aggregate.select_latest_cashflow_snapshot(root / "domains" / "cashflow")
                self.assertIsNone(err)
                self.assertEqual(chosen.parent.name, "mac-b")
                self.assertEqual(data["producer_host"], "mac-b")

                res = aggregate.extract_cashflow(root / "domains" / "cashflow", "data/devices/*/snapshot.json", now, 168)
                brief_json = json.dumps(res, ensure_ascii=False)
                # Strict privacy: no exact currency numbers or account balances may appear in brief!
                for forbidden in ("999.99", "234567", "54321", "54,321", "888.88", "777.77"):
                    self.assertNotIn(forbidden, brief_json)
                self.assertEqual(res["summary"]["accounts_count"], 2)
                self.assertTrue(res["summary"]["has_cash_anchor"])
                self.assertEqual(res["summary"]["budget_used_pct"], 66.5)

    def test_finance_overview_math_runway_and_attention_triggers(self) -> None:
        now = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
        port_dash = {
            "generatedAt": "2026-12-05T08:00:00+00:00",
            "portfolio": {
                "totalValueCny": 500000.0,
                "holdingPnl": {"amountCny": 65000.0, "coveredHoldings": 5, "totalHoldings": 5},
                "holdings": [],
            },
            "performance": {"sinceInception": 22.5, "year": 14.2, "month": 3.1, "annualized": 16.0, "annualizedStatus": "available"},
            "history": [
                {"valuationDate": "2026-11-01", "totalValueCny": 470000.0},
                {"valuationDate": "2026-12-05", "totalValueCny": 500000.0},
            ],
            "sync": {"ledger": {"conflicts": [], "possibleDuplicates": []}, "market": {"conflicts": []}, "stale": False, "staleReasons": []},
        }

        # Case A: Missing cash anchor -> runway_months MUST be None with clear hint, never fabricated!
        cf_no_cash = {
            "generated_at": "2026-12-05T08:00:00+00:00",
            "sources": {"latest_cmb_due_date": "2026-12-20"},
            "summary": {"current_month": "2026-12", "focus_month": "2026-11", "focus_month_spend_cny": 10000.0},
            "analytics": {"focus_month": "2026-11", "focus_month_total_cny": 10000.0, "monthly_avg_cny": 10000.0},
            "months_series": [
                {"month": "2026-06", "total_cny": 8000.0},
                {"month": "2026-07", "total_cny": 9000.0},
                {"month": "2026-08", "total_cny": 10000.0},
                {"month": "2026-09", "total_cny": 11000.0},
                {"month": "2026-10", "total_cny": 12000.0},
                {"month": "2026-11", "total_cny": 10000.0},
            ],
            "subscriptions": [{"service": "iCloud", "status": "active", "days_until": 15, "next_date": "2026-12-20"}],
            "alerts": [{"id": "b1", "kind": "budget_warning", "severity": "medium", "title": "预算提醒"}],
            "accounts_overview": {
                "accounts_count": 0,
                "liquid_cash_cny": 0.0,
                "illiquid_assets_cny": 0.0,
                "credit_due_cny": 0.0,
                "loans_cny": 0.0,
                "total_liabilities_cny": 0.0,
                "has_cash_anchor": False,
                "has_liabilities_anchor": False,
                "has_illiquid_anchor": False,
                "has_any_account": False,
                "stale_accounts": [],
                "accounts": [],
            },
        }
        ov_no_cash = finance.build_finance_overview(now=now, portfolio_dashboard=port_dash, cashflow_snap=cf_no_cash)
        self.assertIsNone(ov_no_cash["liquid_cash_cny"])
        self.assertIsNone(ov_no_cash["runway_months"])
        self.assertIsNone(ov_no_cash["runway_missing_reason"])
        self.assertFalse(ov_no_cash["net_worth_complete"])
        self.assertEqual(ov_no_cash["total_assets_cny"], 500000.0)
        self.assertEqual(ov_no_cash["net_worth_cny"], 500000.0)
        # None of the actionable triggers fired -> attention_items must be empty!
        self.assertEqual(ov_no_cash["attention_items"], [])

        # Auto-resolved market quote disagreement must NOT raise portfolio_conflict!
        port_market_only = {
            **port_dash,
            "sync": {
                "ledger": {"conflicts": [], "possibleDuplicates": []},
                "market": {"conflicts": [{"date": "2026-10-20", "subject": "hkex--0883", "winningValue": 24.4}]},
                "stale": False,
                "staleReasons": [],
            },
        }
        ov_mkt = finance.build_finance_overview(now=now, portfolio_dashboard=port_market_only, cashflow_snap=cf_no_cash)
        self.assertEqual(ov_mkt["attention_items"], [])

        # Case B: Full cash + illiquid + liabilities + actionable triggers (with billing_problem dedup & no stale_cash nagging)
        port_conflict = {
            **port_dash,
            "sync": {"ledger": {"conflicts": [{"eventId": "ev1"}], "possibleDuplicates": []}, "market": {"conflicts": []}, "stale": False, "staleReasons": []},
        }
        cf_full = {
            **cf_no_cash,
            "sources": {"latest_cmb_due_date": "2026-12-08"},  # 3 days -> triggers
            "alerts": [
                {"id": "bp-apple-dup", "kind": "billing_problem", "severity": "high", "title": "Apple 土区 One 扣款失败", "detail": "2026-12-04 扣款异常"},
                {"id": "bp-ancient", "kind": "billing_problem", "severity": "high", "title": "旧扣款失败", "detail": "2026-10-01 扣款异常"},
            ],
            "subscriptions": [
                {"id": "sub-apple-one", "service": "Apple One（土区）", "status": "billing_problem", "days_until": 2, "next_date": "2026-12-07", "note": "2026-12-04 扣款失败"},
                {"service": "Zwift", "status": "active", "days_until": 4, "next_date": "2026-12-09"},
                {"service": "Strava", "status": "active", "days_until": 20, "next_date": "2026-12-25"},  # >5d -> ignored
            ],
            "accounts_overview": {
                "accounts_count": 4,
                "liquid_cash_cny": 120000.0,
                "illiquid_assets_cny": 80000.0,
                "credit_due_cny": 15000.0,
                "loans_cny": 100000.0,
                "total_liabilities_cny": 115000.0,
                "has_cash_anchor": True,
                "has_liabilities_anchor": True,
                "has_illiquid_anchor": True,
                "has_any_account": True,
                "stale_accounts": [
                    {"account_id": "cmb_debit", "name": "招行储蓄卡", "type": "debit", "stale_days": 50, "last_as_of": "2026-10-16", "is_core_cash": True},
                    {"account_id": "sz_hf", "name": "公积金", "type": "housing_fund", "stale_days": 60, "last_as_of": "2026-10-06", "is_core_cash": False},
                ],
                "accounts": [],
            },
        }
        ov = finance.build_finance_overview(now=now, portfolio_dashboard=port_conflict, cashflow_snap=cf_full)
        self.assertTrue(ov["net_worth_complete"])
        self.assertEqual(ov["total_assets_cny"], 700000.0)
        self.assertEqual(ov["total_liabilities_cny"], 115000.0)
        self.assertEqual(ov["net_worth_cny"], 585000.0)
        # Avg 6m spend = (8000+9000+10000+11000+12000+10000)/6 = 10000 -> runway = 120000 / 10000 = 12.0 months
        self.assertEqual(ov["runway_months"], 12.0)
        self.assertIsNone(ov["runway_missing_reason"])
        self.assertAlmostEqual(ov["allocation"]["securities_pct"], 71.4, places=1)
        self.assertAlmostEqual(ov["allocation"]["liquid_cash_pct"], 17.1, places=1)
        self.assertAlmostEqual(ov["allocation"]["illiquid_assets_pct"], 11.5, places=1)

        kinds = {a["kind"] for a in ov["attention_items"]}
        self.assertEqual(kinds, {"billing_problem", "cmb_due_date", "upcoming_renewal", "portfolio_conflict"})
        # Duplicate Apple billing_problem must collapse to 1, ancient 2026-10-01 alert excluded, no stale_cash nagging
        bp_items = [a for a in ov["attention_items"] if a["kind"] == "billing_problem"]
        self.assertEqual(len(bp_items), 1)
        titles = " ".join(a["title"] for a in ov["attention_items"])
        self.assertNotIn("公积金", titles)
        self.assertNotIn("Strava", titles)
        self.assertNotIn("旧扣款失败", titles)

    def test_finance_http_endpoints_auth_and_isolated_writes_and_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            data_dir = tmp_root / "hub_data"
            cf_data_dir = tmp_root / "cf_data"
            data_dir.mkdir(parents=True)
            cf_data_dir.mkdir(parents=True)
            tok = "fin_test_token_1234567890abcdef12345"
            (data_dir / ".mobile_token").write_text(tok + "\n", encoding="utf-8")

            fake_port = {
                "generatedAt": "2026-12-05T08:00:00+00:00",
                "portfolio": {"totalValueCny": 300000.0, "holdingPnl": {"amountCny": 20000.0, "coveredHoldings": 2, "totalHoldings": 2}, "holdings": []},
                "performance": {"sinceInception": 15.0, "year": 10.0, "month": 2.0, "annualized": 12.0, "annualizedStatus": "available"},
                "history": [{"valuationDate": "2026-12-05", "totalValueCny": 300000.0}],
                "sync": {"ledger": {"conflicts": [], "possibleDuplicates": []}, "market": {"conflicts": []}, "stale": False, "staleReasons": []},
            }

            with (
                mock.patch.object(aggregate, "DATA_DIR", data_dir),
                mock.patch.object(server, "CASHFLOW_DATA_DIR", cf_data_dir),
                mock.patch.object(portfolio_bridge, "get_dashboard", return_value=(200, fake_port)),
            ):
                server.invalidate_state_cache()
                srv = ThreadingHTTPServer(("127.0.0.1", 0), server.PersonOSHandler)
                port = srv.server_address[1]
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                try:
                    base = f"http://127.0.0.1:{port}"
                    auth_hdr = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}

                    # 1. Unauthenticated GET /api/finance/overview must be rejected (401)
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(f"{base}/api/finance/overview", timeout=5)
                    self.assertEqual(ctx.exception.code, 401)

                    # 2. Unauthenticated POST /api/finance/accounts must be rejected (401)
                    req_unauth = urllib.request.Request(
                        f"{base}/api/finance/accounts",
                        data=json.dumps({"name": "测试卡", "type": "debit"}).encode("utf-8"),
                        method="POST",
                        headers={"Content-Type": "application/json"},
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx2:
                        urllib.request.urlopen(req_unauth, timeout=5)
                    self.assertEqual(ctx2.exception.code, 401)

                    # 3. Authenticated POST /api/v1/finance/accounts creates account + initial anchor in isolated cf_data_dir
                    req_create = urllib.request.Request(
                        f"{base}/api/v1/finance/accounts",
                        data=json.dumps({"account_id": "test_debit", "name": "招行储蓄卡", "type": "debit", "balance_cny": 50000, "as_of": "2026-12-05"}).encode("utf-8"),
                        method="POST",
                        headers=auth_hdr,
                    )
                    with urllib.request.urlopen(req_create, timeout=10) as resp:
                        body_create = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(body_create["ok"])
                    self.assertEqual(body_create["finance"]["liquid_cash_cny"], 50000.0)
                    self.assertEqual(body_create["finance"]["net_worth_cny"], 350000.0)
                    self.assertIn("snapshot", body_create)
                    self.assertEqual(body_create["snapshot"]["finance"]["net_worth_cny"], 350000.0)

                    # 4. Authenticated POST /api/v1/finance/balance appends immutable balance update
                    req_bal = urllib.request.Request(
                        f"{base}/api/v1/finance/balance",
                        data=json.dumps({"account_id": "test_debit", "balance_cny": 62000, "as_of": "2026-12-05", "note": "校准"}).encode("utf-8"),
                        method="POST",
                        headers=auth_hdr,
                    )
                    with urllib.request.urlopen(req_bal, timeout=10) as resp:
                        body_bal = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(body_bal["ok"])
                    self.assertEqual(body_bal["finance"]["liquid_cash_cny"], 62000.0)
                    self.assertEqual(body_bal["finance"]["net_worth_cny"], 362000.0)

                    # 5. GET /api/v1/snapshot mounts structured finance overview
                    req_snap = urllib.request.Request(f"{base}/api/v1/snapshot", headers={"Authorization": f"Bearer {tok}"})
                    with urllib.request.urlopen(req_snap, timeout=10) as resp:
                        snap = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(snap["finance"]["net_worth_cny"], 362000.0)
                    self.assertEqual(snap["finance"]["liquid_cash_cny"], 62000.0)

                    # 6. GET /api/finance/overview with Studio cookie works
                    with urllib.request.urlopen(f"{base}/", timeout=5) as root_resp:
                        cookie = root_resp.headers.get("Set-Cookie", "").split(";", 1)[0]
                    req_ov = urllib.request.Request(f"{base}/api/finance/overview", headers={"Cookie": cookie})
                    with urllib.request.urlopen(req_ov, timeout=5) as resp:
                        ov_body = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(ov_body["net_worth_cny"], 362000.0)

                    # 7. a2a.dispatch_tool & scripts/personos-tool support finance_overview and finance_balance_upsert
                    ro_blocked = a2a.dispatch_tool("finance_balance_upsert", {"account_id": "test_debit", "balance_cny": 70000}, caller_permission_mode="read_only")
                    self.assertFalse(ro_blocked["ok"])
                    self.assertIn("forbidden_read_only_tool", ro_blocked["error"])

                    env_tool = {
                        **os.environ,
                        "PERSONOS_HUB_URL": base,
                        "PERSONOS_TOOL_TOKEN": tok,
                        "PERSONOS_A2A_PERMISSION_MODE": "workspace_write",
                    }
                    t_ov = subprocess.run(
                        [sys.executable, str(ROOT / "scripts" / "personos-tool"), "finance_overview", "{}"],
                        capture_output=True, text=True, env=env_tool, check=True,
                    )
                    ov_tool = json.loads(t_ov.stdout)
                    self.assertTrue(ov_tool["ok"])
                    self.assertEqual(ov_tool["net_worth_cny"], 362000.0)

                    t_up = subprocess.run(
                        [sys.executable, str(ROOT / "scripts" / "personos-tool"), "finance_balance_upsert", json.dumps({"account_id": "test_debit", "balance_cny": 80000, "as_of": "2026-12-05"})],
                        capture_output=True, text=True, env=env_tool, check=True,
                    )
                    up_tool = json.loads(t_up.stdout)
                    self.assertTrue(up_tool["ok"])
                    self.assertEqual(up_tool["finance"]["net_worth_cny"], 380000.0)

                    # 8. POST /api/v1/finance/attention/action persistently dismisses & restores alerts
                    req_dis = urllib.request.Request(
                        f"{base}/api/v1/finance/attention/action",
                        data=json.dumps({"id": "fin-alert-demo-1", "extra_ids": ["demo-1"], "action": "dismiss"}).encode("utf-8"),
                        headers=auth_hdr,
                        method="POST",
                    )
                    with urllib.request.urlopen(req_dis, timeout=5) as resp_dis:
                        res_dis = json.loads(resp_dis.read().decode("utf-8"))
                    self.assertTrue(res_dis["ok"])
                    self.assertIn("fin-alert-demo-1", finance.load_dismissed_alert_ids(data_dir))
                    self.assertIn("demo-1", finance.load_dismissed_alert_ids(data_dir))

                    req_rst = urllib.request.Request(
                        f"{base}/api/v1/finance/attention/action",
                        data=json.dumps({"id": "", "action": "restore_all"}).encode("utf-8"),
                        headers=auth_hdr,
                        method="POST",
                    )
                    with urllib.request.urlopen(req_rst, timeout=5) as resp_rst:
                        res_rst = json.loads(resp_rst.read().decode("utf-8"))
                    self.assertTrue(res_rst["ok"])
                    self.assertEqual(finance.load_dismissed_alert_ids(data_dir), set())
                finally:
                    srv.shutdown()
                    srv.server_close()


if __name__ == "__main__":
    unittest.main()
