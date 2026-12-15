"""Unit & integration tests for PersonOS scheduled routines module."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

PERSONOS_ROOT = Path(__file__).resolve().parent.parent
HUB_DIR = PERSONOS_ROOT / "hub"
if str(PERSONOS_ROOT) not in sys.path:
    sys.path.insert(0, str(PERSONOS_ROOT))
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

import aggregate  # noqa: E402
import doctor  # noqa: E402
import server  # noqa: E402
from routines import runner, scheduler, store  # noqa: E402
from routines.tasks import body_common  # noqa: E402


TZ_SH = timezone(timedelta(hours=8))


def _write_json(path: Path, obj: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def _seed_mock_body_workspace(root: Path) -> None:
    """Create a realistic mock domains/body-tracing tree inside a temp root."""
    body = root / "domains" / "body-tracing"
    # Copy real plan.py + calendar ids so 12-week strength schedule works identically
    real_body = PERSONOS_ROOT / "domains" / "body-tracing"
    (body / "strength" / "app").mkdir(parents=True, exist_ok=True)
    (body / "strength" / "docs").mkdir(parents=True, exist_ok=True)
    if (real_body / "strength" / "app" / "plan.py").exists():
        (body / "strength" / "app" / "plan.py").write_text(
            (real_body / "strength" / "app" / "plan.py").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
    _write_json(body / "strength" / "docs" / "原硬拉日历标识.json", {})

    _write_json(
        body / "config" / "policy.json",
        {
            "schema_version": 1,
            "active_scheme": "方案 1 并行排期（W30+）",
            "target_weight_kg": "68.0–70.0",
            "weekly_blueprint": body_common.DEFAULT_WEEKLY_BLUEPRINT,
            "readiness_thresholds": {
                "hrv_red_pct": -20.0,
                "hrv_amber_pct": -12.0,
                "rhr_red_bpm": 5.0,
                "sleep_red_hours": 6.0,
                "wrist_temp_amber_c": 0.4,
            },
            "strength_recovery_thresholds": {
                "heavy_ride_tss": 250,
                "heavy_ride_poor_tss": 320,
                "heavy_ride_hours": 4.0,
                "tsb_poor": -25.0,
                "acwr_poor": 1.5,
            },
            "fueling_policy": {
                "rest_carb_g_per_kg": [3.0, 4.0],
                "moderate_carb_g_per_kg": [5.0, 6.0],
                "heavy_double_carb_g_per_kg": [6.5, 8.0],
                "protein_g_per_kg": [1.8, 2.2],
                "on_bike_carb_g_per_h_z2_long": [60, 80],
                "on_bike_carb_g_per_h_hiit": [60, 90],
            },
        },
    )

    _write_json(
        body / "data" / "unified" / "snapshot.json",
        {
            "schema_version": 2,
            "generated_at": "2026-11-30T01:00:00+00:00",
            "as_of_date": "2026-11-30",
            "readiness": {
                "level": "red",
                "recommendation": "REST / EASY",
                "data_lag_days": 1,
                "reasons": ["夜间 HRV 下降 -25%"],
                "signals": {
                    "hrv": {"overnight_value": 54.9, "baseline_28d": 73.4},
                    "rhr": {"value": 60.0, "baseline_28d": 59.0},
                    "sleep": {"hours": 7.5},
                    "wrist_temp": {"value": 35.4, "baseline_28d": 35.5},
                },
            },
            "strength_recovery_signal": {"status": "poor", "evidence": ["周六大长骑 319 TSS"]},
            "concurrent_trace": {
                "lower_body_interference": [
                    {
                        "date": "2026-11-25",
                        "title": "深蹲",
                        "volume_kg": 2800.0,
                        "max_rpe": 7.5,
                        "next_day_hrv_change_pct": -18.0,
                        "next_48h_rides": [
                            {"date": "2026-11-26", "day_offset": 1, "name": "W30 轻松 Z2", "tss": 57, "decoupling": -0.7}
                        ],
                    }
                ],
                "cut_protection": {"status": "ok", "lean_mass_delta_30d_kg": -0.15},
            },
            "body_composition": {"weight_kg": 75.0, "body_fat_pct": 20.5, "lean_mass_kg": 59.6, "target_weight_kg": "68.0–70.0"},
            "cycling": {
                "ftp": 217,
                "wkg": 2.89,
                "ctl": 60.7,
                "atl": 82.7,
                "tsb": -22.0,
                "ramp_rate": 4.2,
                "acwr": 1.31,
                "acwr_interpretation": "caution",
                "tss_7d": 533,
                "seiler_tid_28d": {"classification": "Polarized", "z1_pct": 74, "z2_pct": 7, "z3_pct": 19, "polarization_index": 2.32},
            },
            "strength": {
                "current_week": 7,
                "phase_label": "力量阶段 · 第 5–8 周",
                "latest_e1rm": {"bench": {"week": 6, "date": "2026-11-24", "weight": 75, "reps": 4, "rpe": 8, "e1rm": 85.0}},
            },
        },
    )

    _write_json(
        body / "data" / "unified" / "daily.json",
        {
            "schema_version": 2,
            "generated_at": "2026-11-30T01:00:00+00:00",
            "days": [
                {"date": "2026-11-23", "health": {"sleep_hours": 0.6, "hrv_sdnn_overnight": 90.0, "resting_hr": 58}, "cycling": {"activities": [], "tss": 0, "duration_hours": 0}, "strength": []},
                {"date": "2026-11-24", "health": {"sleep_hours": 7.1, "hrv_sdnn_overnight": 88.0, "resting_hr": 60, "weight_kg": 75.4}, "cycling": {"activities": [], "tss": 76, "duration_hours": 1.04}, "strength": [{"title": "卧推", "working_sets": 4, "volume_kg": 1200, "max_rpe": 8.0, "lower_body": False}]},
                {"date": "2026-11-25", "health": {"sleep_hours": 7.8, "hrv_sdnn_overnight": 85.0, "resting_hr": 59, "weight_kg": 75.2}, "cycling": {"activities": [], "tss": 81, "duration_hours": 1.08}, "strength": [{"title": "深蹲", "working_sets": 6, "volume_kg": 2800, "max_rpe": 7.5, "lower_body": True}]},
                {"date": "2026-11-26", "health": {"sleep_hours": 7.4, "hrv_sdnn_overnight": 69.7, "resting_hr": 61}, "cycling": {"activities": [], "tss": 57, "duration_hours": 1.51}, "strength": []},
                {"date": "2026-11-27", "health": {"sleep_hours": 7.2, "hrv_sdnn_overnight": 78.0, "resting_hr": 60, "weight_kg": 75.0}, "cycling": {"activities": [], "tss": 0, "duration_hours": 0}, "strength": []},
                {"date": "2026-11-28", "health": {"sleep_hours": 7.6, "hrv_sdnn_overnight": 82.0, "resting_hr": 62}, "cycling": {"activities": [], "tss": 319, "duration_hours": 6.33}, "strength": []},
                {"date": "2026-11-29", "health": {"sleep_hours": 8.2, "hrv_sdnn_overnight": 54.9, "resting_hr": 58}, "cycling": {"activities": [], "tss": 0, "duration_hours": 0}, "strength": []},
            ],
        },
    )

    _write_json(
        body / "data" / "cycling" / "latest.json",
        {
            "recent_activities": [
                {"id": "a1", "date": "2026-11-24T21:50:00", "name": "W30 VO2 30/15", "duration_hours": 1.04, "distance_km": 32.0, "tss": 76, "normalized_power": 185, "avg_power": 163, "avg_hr": 145, "efficiency_factor": 1.28, "decoupling": 4.2, "avg_cadence": 78, "elevation_m": 200},
                {"id": "a2", "date": "2026-11-28T10:30:00", "name": "户外长骑", "duration_hours": 6.33, "distance_km": 140.0, "tss": 319, "normalized_power": 154, "avg_power": 115, "avg_hr": 130, "efficiency_factor": 1.18, "decoupling": 13.0, "avg_cadence": 77, "elevation_m": 1800},
            ],
            "planned_workouts": [
                {"date": "2026-12-01", "name": "W31 VO2 30/15 3×13｜62min", "type": "WORKOUT", "duration_hours": 1.03},
                {"date": "2026-12-05", "name": "W31 长 Z2｜210min", "type": "WORKOUT", "duration_hours": 3.5},
                {"date": "2026-12-12", "name": "W32 CP20 复测｜48min", "type": "WORKOUT", "duration_hours": 0.8},
            ],
        },
    )

    _write_json(
        body / "data" / "cycling" / "intervals.json",
        {"activities": [{"activity_id": "a1", "interval_summary": ["39x 29s 255w"]}]},
    )

    _write_json(
        body / "data" / "cycling" / "generated-2026-11-22" / "plan_manifest.json",
        {
            "block": "w30-w32",
            "from": "2026-11-23",
            "through": "2026-12-13",
            "weekly_minutes": {"30": 412, "31": 427, "32": 213},
            "sessions": [
                {"week": 30, "kind": "vo2", "date": "2026-11-24", "minutes": 62},
                {"week": 31, "kind": "vo2", "date": "2026-12-01", "minutes": 62},
                {"week": 32, "kind": "test", "date": "2026-12-12", "minutes": 48},
            ],
        },
    )

    _write_json(
        body / "data" / "strength" / "training-data.json",
        {
            "schema_version": 1,
            "settings": {"bench_weekday": 1},
            "records": {
                "20261019-w06-bench": {
                    "date": "2026-11-24",
                    "status": "completed",
                    "exercises": [
                        {
                            "key": "main",
                            "variant": "bench",
                            "name": "杠铃卧推",
                            "sets": [{"weight": 75.0, "reps": 4, "rpe": 8.0, "warmup": False}] * 4,
                        }
                    ],
                }
            },
        },
    )


class TestRoutineScheduler(unittest.TestCase):
    def test_weekly_due_catchup_and_expiry(self) -> None:
        routine = {
            "id": "weekly_training_review",
            "enabled": True,
            "schedule": {"kind": "weekly", "weekday": 6, "hour": 20, "minute": 0, "catch_up_hours": 36},
        }
        # Before Sunday 20:00 -> not due (prev_trigger was last Sunday 7d ago, outside 36h)
        res_before = scheduler.evaluate_due(routine, now=datetime(2026, 11, 29, 19, 55, tzinfo=TZ_SH))
        self.assertFalse(res_before["due"])
        self.assertEqual(res_before["reason"], "outside_catch_up_window")

        # Exactly on time: Sunday 20:05
        res_on = scheduler.evaluate_due(routine, now=datetime(2026, 11, 29, 20, 5, tzinfo=TZ_SH))
        self.assertTrue(res_on["due"])
        self.assertEqual(res_on["slot_key"], "2026-11-29")
        self.assertEqual(res_on["reason"], "on_time")

        # Wake catch-up: Monday 10:00 (+14h within 36h)
        res_catch = scheduler.evaluate_due(routine, now=datetime(2026, 11, 30, 10, 0, tzinfo=TZ_SH))
        self.assertTrue(res_catch["due"])
        self.assertEqual(res_catch["slot_key"], "2026-11-29")
        self.assertTrue(res_catch["reason"].startswith("catch_up"))

        # Completed slot deduplicates
        res_done = scheduler.evaluate_due(
            routine,
            now=datetime(2026, 11, 30, 10, 0, tzinfo=TZ_SH),
            completed_slots={"2026-11-29"},
        )
        self.assertFalse(res_done["due"])
        self.assertEqual(res_done["reason"], "slot_already_completed")

        # Past catch-up window: Tuesday 09:00 (+37h > 36h)
        res_expired = scheduler.evaluate_due(routine, now=datetime(2026, 12, 1, 9, 0, tzinfo=TZ_SH))
        self.assertFalse(res_expired["due"])
        self.assertEqual(res_expired["reason"], "outside_catch_up_window")

    def test_host_filter_and_retry_backoff(self) -> None:
        routine = {
            "id": "r1",
            "enabled": True,
            "only_on_hosts": ["PersonalMac"],
            "schedule": {"kind": "weekly", "weekday": 6, "hour": 20, "minute": 0, "catch_up_hours": 36},
        }
        now = datetime(2026, 11, 29, 20, 10, tzinfo=TZ_SH)
        self.assertFalse(scheduler.evaluate_due(routine, now=now, host="WorkMac")["due"])
        self.assertTrue(scheduler.evaluate_due(routine, now=now, host="PersonalMac")["due"])

        err_attempt = {
            "slot_key": "2026-11-29",
            "status": "error",
            "attempts": 1,
            "attempted_at": datetime(2026, 11, 29, 20, 0, tzinfo=TZ_SH).isoformat(),
        }
        self.assertEqual(
            scheduler.evaluate_due(routine, now=now, host="PersonalMac", last_attempt=err_attempt)["reason"],
            "retry_backoff",
        )
        later = datetime(2026, 11, 29, 20, 35, tzinfo=TZ_SH)
        self.assertTrue(scheduler.evaluate_due(routine, now=later, host="PersonalMac", last_attempt=err_attempt)["due"])

    def test_week_resolvers(self) -> None:
        # Sunday evening reviews Mon..Sun finishing tonight; Monday catch-up reviews exact same week
        self.assertEqual(scheduler.resolve_review_week(date(2026, 11, 29)), (date(2026, 11, 23), date(2026, 11, 29)))
        self.assertEqual(scheduler.resolve_review_week(date(2026, 11, 30)), (date(2026, 11, 23), date(2026, 11, 29)))

        # Sunday evening plans upcoming Monday's week; Monday catch-up plans exact same week
        self.assertEqual(scheduler.resolve_plan_week(date(2026, 11, 29), "auto"), (date(2026, 11, 30), date(2026, 12, 6)))
        self.assertEqual(scheduler.resolve_plan_week(date(2026, 11, 30), "auto"), (date(2026, 11, 30), date(2026, 12, 6)))
        # Thursday plans next week
        self.assertEqual(scheduler.resolve_plan_week(date(2026, 12, 3), "auto"), (date(2026, 12, 7), date(2026, 12, 13)))


class TestRoutineExecutionAndIntegration(unittest.TestCase):
    def test_weekly_review_and_plan_with_cross_mac_slot_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_mock_body_workspace(root)
            cfg_path = root / "routines" / "config.json"
            data_dir = root / "routines" / "data"
            runs_dir = data_dir / "runs"
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            cfg_path.write_text((PERSONOS_ROOT / "routines" / "config.json").read_text(encoding="utf-8"), encoding="utf-8")

            # Run due check on Monday morning as PersonalMac (catches up both Sunday 20:00 & 20:30 slots)
            mon_morning = datetime(2026, 11, 30, 9, 0, tzinfo=TZ_SH)
            with mock.patch.object(runner, "send_macos_notification", return_value=True):
                res_personal = runner.run_due_routines(
                    now=mon_morning,
                    offline_only=True,
                    personos_root=root,
                    config_path=cfg_path,
                    data_dir=data_dir,
                    runs_dir=runs_dir,
                    host="PersonalMac",
                )
            self.assertEqual(res_personal["executed_count"], 4)
            by_id = {x["routine_id"]: x for x in res_personal["executed"]}
            self.assertEqual(by_id["daily_morning_brief"]["status"], "ok")
            self.assertEqual(by_id["memory_dream"]["status"], "ok")

            rev = by_id["weekly_training_review"]
            self.assertEqual(rev["status"], "ok")
            self.assertEqual(rev["period"]["start"], "2026-11-23")
            self.assertEqual(rev["period"]["end"], "2026-11-29")
            rev_md = (root / "routines" / rev["doc_path"]).read_text(encoding="utf-8")
            self.assertIn("319", rev_md)
            self.assertIn("39x 29s 255w", rev_md)
            self.assertIn("异常短睡眠", rev_md)

            plan = by_id["weekly_training_plan"]
            self.assertEqual(plan["status"], "ok")
            self.assertTrue(plan["awaiting_confirmation"])
            self.assertEqual(plan["period"]["start"], "2026-11-30")
            self.assertEqual(plan["period"]["cycling_week"], 31)
            self.assertEqual(plan["period"]["strength_week"], 7)
            plan_md = (root / "routines" / plan["doc_path"]).read_text(encoding="utf-8")
            self.assertIn("谨慎开周", plan_md)
            # Friday rest day ("休息（长骑前不练腿）") must NOT trigger on-bike carb guidance
            fri_line = next(ln for ln in plan_md.splitlines() if "12-04（周五）" in ln)
            self.assertNotIn("骑中", fri_line)
            self.assertIn("CHO 375–450g", fri_line)

            # WorkMac wakes up 10 minutes later after iCloud syncs runs/: must skip both slots!
            res_work = runner.run_due_routines(
                now=datetime(2026, 11, 30, 9, 10, tzinfo=TZ_SH),
                offline_only=True,
                personos_root=root,
                config_path=cfg_path,
                data_dir=data_dir,
                runs_dir=runs_dir,
                host="WorkMac",
            )
            self.assertEqual(res_work["executed_count"], 0)
            self.assertEqual({s["reason"] for s in res_work["skipped"]}, {"slot_already_completed"})

            # Test CP20 test week planning (W32 / Strength W8, starting 2026-12-07)
            cfg = store.load_config(cfg_path)
            plan_cfg = next(r for r in cfg["routines"] if r["id"] == "weekly_training_plan")
            w32_res = runner.execute_routine(
                plan_cfg,
                trigger="manual",
                week_start="2026-12-07",
                offline_only=True,
                dry_run=True,
                personos_root=root,
                data_dir=data_dir,
                runs_dir=runs_dir,
            )
            self.assertEqual(w32_res["status"], "ok")
            self.assertIn("CP20 复测", w32_res["grade_label"])
            self.assertIn("取消深蹲", w32_res["markdown"])

    def test_studio_api_routines_update_run_doc_and_doctor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_mock_body_workspace(root)
            cfg_path = root / "routines" / "config.json"
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            cfg_path.write_text((PERSONOS_ROOT / "routines" / "config.json").read_text(encoding="utf-8"), encoding="utf-8")
            (root / "registry.json").write_text((PERSONOS_ROOT / "registry.json").read_text(encoding="utf-8"), encoding="utf-8")
            data_dir = root / "hub" / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            token_val = "b" * 64
            (data_dir / ".mobile_token").write_text(token_val + "\n", encoding="utf-8")

            # Verify doctor.check_routines passes
            doc_findings = doctor.check_routines(root)
            self.assertTrue(any(lvl == "ok" and "routines 模块正常" in msg for lvl, msg in doc_findings))

            with (
                mock.patch.object(aggregate, "ROOT", root),
                mock.patch.object(aggregate, "DATA_DIR", data_dir),
                mock.patch.object(aggregate, "REGISTRY_PATH", root / "registry.json"),
                mock.patch.object(server, "LAN_MODE", False),
            ):
                httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.PersonOSHandler)
                port = httpd.server_address[1]
                t = threading.Thread(target=httpd.serve_forever, daemon=True)
                t.start()
                try:
                    # 1. Update schedule via POST /api/routines/update
                    upd_req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/routines/update",
                        data=json.dumps({"id": "weekly_training_review", "weekday": 0, "hour": 8, "minute": 15, "enabled": True}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(upd_req) as resp:
                        upd_body = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(upd_body["ok"])
                    self.assertEqual(upd_body["routine"]["schedule"]["weekday"], 0)
                    self.assertEqual(upd_body["routine"]["schedule"]["hour"], 8)
                    self.assertEqual(upd_body["routine"]["schedule"]["minute"], 15)

                    # 2. Reject invalid schedule
                    bad_req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/routines/update",
                        data=json.dumps({"id": "weekly_training_review", "weekday": 9}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(bad_req)
                    self.assertEqual(ctx.exception.code, 400)

                    # 3. Trigger manual run via POST /api/routines/run
                    run_req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/routines/run",
                        data=json.dumps({"id": "weekly_training_plan", "sync": False, "offline": True}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(run_req) as resp:
                        run_body = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(run_body["ok"])
                    doc_path = run_body["result"]["doc_path"]
                    self.assertTrue(doc_path.startswith("data/runs/weekly_training_plan/"))

                    # 4. Read generated report via /api/doc allowlist & reject traversal
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/doc?domain=routines&path={doc_path}") as resp:
                        doc_body = json.loads(resp.read().decode("utf-8"))
                    self.assertIn("下周联合训练计划草稿", doc_body["markdown"])

                    with self.assertRaises(urllib.error.HTTPError) as ctx2:
                        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/doc?domain=routines&path=config.json")
                    self.assertEqual(ctx2.exception.code, 404)

                    # 5. Mobile /api/v1/snapshot includes compact routines summary
                    mob_req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/v1/snapshot",
                        headers={"Authorization": f"Bearer {token_val}"},
                    )
                    with urllib.request.urlopen(mob_req) as resp:
                        mob_body = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(mob_body["routines"]["available"])
                    self.assertEqual(len(mob_body["routines"]["routines"]), 4)
                finally:
                    httpd.shutdown()
                    httpd.server_close()



class TestRoutineHardening(unittest.TestCase):
    def _routine(self, **overrides: object) -> dict:
        base = {
            "id": "weekly_training_review",
            "handler": "weekly_training_review",
            "domain": "body",
            "enabled": True,
            "schedule": {"kind": "weekly", "weekday": 6, "hour": 20, "minute": 0, "catch_up_hours": 36},
            "only_on_hosts": [],
            "params": {"sync_cycling": True, "target_week_mode": "auto"},
        }
        base.update(overrides)
        return base

    def test_schedule_rejects_non_finite_and_too_small_windows(self) -> None:
        for bad in ("nan", "inf", "", None, 0, 0.25, 169, True):
            sched = {"kind": "weekly", "weekday": 6, "hour": 20, "minute": 0, "catch_up_hours": bad}
            ok, _ = scheduler.validate_schedule(sched)
            self.assertFalse(ok, f"catch_up_hours={bad!r} should be rejected")
        ok, _ = scheduler.validate_schedule({"kind": "interval_hours", "every_hours": "nan"})
        self.assertFalse(ok)
        ok, _ = scheduler.validate_schedule({"kind": "weekly", "weekday": 6, "hour": 20, "minute": 0, "catch_up_hours": 0.5})
        self.assertTrue(ok)

    def test_host_filter_is_case_insensitive_and_hostname_lowercase(self) -> None:
        self.assertEqual(store.safe_hostname(), aggregate.safe_hostname())
        now = datetime(2026, 11, 29, 20, 5, tzinfo=TZ_SH)
        res = scheduler.evaluate_due(self._routine(only_on_hosts=["PersonalMac"]), now=now, host="personalmac")
        self.assertTrue(res["due"], res["reason"])

    def test_update_config_rejects_unknown_or_mistyped_params(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            _write_json(cfg_path, {"schema_version": 1, "routines": [self._routine()]})
            _, err = store.update_routine_config("weekly_training_review", {"params": {"evil": 1}}, config_path=cfg_path)
            self.assertIsNotNone(err)
            _, err = store.update_routine_config("weekly_training_review", {"params": {"sync_cycling": "yes"}}, config_path=cfg_path)
            self.assertIsNotNone(err)
            updated, err = store.update_routine_config("weekly_training_review", {"params": {"sync_cycling": False}}, config_path=cfg_path)
            self.assertIsNone(err)
            self.assertFalse(updated["params"]["sync_cycling"])

    def test_lock_blocks_concurrent_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            cfg_path = Path(tmp) / "config.json"
            _write_json(cfg_path, {"schema_version": 1, "routines": []})
            with store.host_lock(data_dir, "h1"):
                with self.assertRaises(store.RoutineLockBusy):
                    runner.execute_routine(self._routine(), data_dir=data_dir, host="h1", offline_only=True)
                out = runner.run_due_routines(config_path=cfg_path, data_dir=data_dir, host="h1")
                self.assertTrue(out.get("locked"))
            # Lock released afterwards
            out = runner.run_due_routines(config_path=cfg_path, data_dir=data_dir, host="h1")
            self.assertFalse(out.get("locked"))

    def test_unknown_handler_and_manual_failures_do_not_poison_schedule(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            bad = self._routine(id="ghost", handler="does_not_exist")
            res = runner.execute_routine(bad, trigger="manual", data_dir=data_dir, host="h1", offline_only=True)
            self.assertEqual(res["status"], "error")
            self.assertIn("未注册的任务处理器", res["summary"])
            state = store.load_host_state(data_dir, "h1")
            self.assertNotIn("last_attempt", (state.get("routines") or {}).get("ghost") or {})

            res = runner.execute_routine(bad, trigger="scheduled", slot_key="2026-11-29", data_dir=data_dir, host="h1", offline_only=True)
            self.assertEqual(res["status"], "error")
            state = store.load_host_state(data_dir, "h1")
            self.assertEqual(state["routines"]["ghost"]["last_attempt"]["attempts"], 1)

    def test_body_sync_skipped_on_non_owner_mac(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "domains" / "body-tracing" / "core" / "sync_all.py"
            script.parent.mkdir(parents=True)
            script.write_text("raise SystemExit(0)\n", encoding="utf-8")
            home = root / "home"
            info = body_common.run_body_sync(root, home_dir=home)
            self.assertFalse(info["attempted"])
            agent = home / "Library" / "LaunchAgents" / body_common.BODY_SYNC_AGENT
            agent.parent.mkdir(parents=True)
            agent.write_text("<plist/>", encoding="utf-8")
            info = body_common.run_body_sync(root, home_dir=home)
            self.assertTrue(info["attempted"])
            self.assertTrue(info["ok"])

    def test_plan_never_fabricates_ftp_or_weight(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_mock_body_workspace(root)
            snap_path = root / "domains" / "body-tracing" / "data" / "unified" / "snapshot.json"
            snap = json.loads(snap_path.read_text(encoding="utf-8"))
            snap["cycling"].pop("ftp", None)
            snap["body_composition"].pop("weight_kg", None)
            _write_json(snap_path, snap)
            daily_path = root / "domains" / "body-tracing" / "data" / "unified" / "daily.json"
            daily = json.loads(daily_path.read_text(encoding="utf-8"))
            for row in daily.get("days") or []:
                (row.get("health") or {}).pop("weight_kg", None)
            _write_json(daily_path, daily)

            routine = self._routine(id="weekly_training_plan", handler="weekly_training_plan", params={"run_strength_propose": False, "target_week_mode": "auto"})
            res = runner.execute_routine(
                routine,
                trigger="manual",
                dry_run=True,
                offline_only=True,
                personos_root=root,
                data_dir=root / "routines" / "data",
                host="h1",
                now=datetime(2026, 11, 29, 20, 30, tzinfo=TZ_SH),
            )
            self.assertEqual(res["status"], "ok", res.get("summary"))
            md = res["markdown"]
            self.assertNotIn("217", md)
            self.assertNotIn("75.0 kg", md)
            self.assertIn("快照缺 FTP", md)
            self.assertTrue(any("FTP" in w for w in res["warnings"]))


class TestQuietHourNotifications(unittest.TestCase):
    def test_notifications_are_deferred_then_delivered_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            routine = {
                "id": "weekly_training_review",
                "handler": "weekly_training_review",
                "domain": "body",
                "notify": True,
                "schedule": {"kind": "weekly", "weekday": 6, "hour": 20, "minute": 0, "catch_up_hours": 36},
            }
            quiet = {"start_hour": 23, "end_hour": 7, "end_minute": 30}
            fake_result = {"title": "周复盘", "summary": "ok", "notify_title": "PersonOS · 周复盘", "notify_body": "报告已生成"}
            with (
                mock.patch.object(runner, "get_handler", return_value=lambda ctx: fake_result),
                mock.patch.object(runner, "send_macos_notification", return_value=True) as m_send,
            ):
                night = datetime(2026, 11, 29, 23, 40, tzinfo=TZ_SH)
                res = runner.execute_routine(
                    routine, trigger="scheduled", slot_key="2026-11-29", now=night,
                    data_dir=data_dir, host="h1", offline_only=True, quiet_cfg=quiet,
                )
                self.assertTrue(res["notification_deferred"])
                m_send.assert_not_called()
                self.assertEqual(len(store.load_host_state(data_dir, "h1")["pending_notifications"]), 1)

                # still quiet at 06:00 -> nothing sent
                self.assertEqual(runner.flush_pending_notifications(datetime(2026, 11, 30, 6, 0, tzinfo=TZ_SH), quiet, data_dir, "h1"), 0)
                # first tick after quiet hours delivers exactly once
                self.assertEqual(runner.flush_pending_notifications(datetime(2026, 11, 30, 7, 45, tzinfo=TZ_SH), quiet, data_dir, "h1"), 1)
                self.assertEqual(runner.flush_pending_notifications(datetime(2026, 11, 30, 8, 0, tzinfo=TZ_SH), quiet, data_dir, "h1"), 0)
                self.assertEqual(m_send.call_count, 1)

                # stale (>24h) deferred notifications are dropped, not delivered late
                runner.execute_routine(
                    routine, trigger="scheduled", slot_key="2026-12-06", now=datetime(2026, 12, 6, 23, 50, tzinfo=TZ_SH),
                    data_dir=data_dir, host="h1", offline_only=True, quiet_cfg=quiet,
                )
                self.assertEqual(runner.flush_pending_notifications(datetime(2026, 12, 8, 9, 0, tzinfo=TZ_SH), quiet, data_dir, "h1"), 0)
                self.assertEqual(store.load_host_state(data_dir, "h1")["pending_notifications"], [])


class TestICloudAndLabels(unittest.TestCase):
    def test_hub_requests_download_for_evicted_files_rate_limited(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "snapshot.json"
            f.write_text("{}", encoding="utf-8")
            aggregate._ICLOUD_REQUESTS.clear()
            with (
                mock.patch.object(aggregate, "is_icloud_dataless", return_value=True),
                mock.patch.object(aggregate.subprocess, "Popen") as m_popen,
            ):
                self.assertEqual(aggregate.read_json_safe(f), (None, "icloud_dataless"))
                self.assertEqual(aggregate.read_json_safe(f), (None, "icloud_dataless"))
                m_popen.assert_called_once()
                self.assertEqual(m_popen.call_args[0][0][:2], ["brctl", "download"])
            aggregate._ICLOUD_REQUESTS.clear()

    def test_routines_wait_for_evicted_files_before_reading(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "daily.json"
            f.write_text("{}", encoding="utf-8")
            states = iter([True, True, False])  # evicted, then materialized on the 2nd poll
            with (
                mock.patch.object(store, "is_icloud_dataless", side_effect=lambda p: next(states)),
                mock.patch.object(store.subprocess, "Popen") as m_popen,
                mock.patch.object(store.time, "sleep"),
            ):
                self.assertEqual(store.ensure_local([f], timeout_sec=10), [])
                m_popen.assert_called_once()
            with (
                mock.patch.object(store, "is_icloud_dataless", return_value=True),
                mock.patch.object(store.subprocess, "Popen"),
            ):
                self.assertEqual(store.ensure_local([f], timeout_sec=0), [f])

    def test_report_labels_are_chinese(self) -> None:
        self.assertEqual(body_common.acwr_label("caution"), "偏高需留意")
        self.assertEqual(body_common.acwr_label(None), "—")
        self.assertEqual(body_common.recovery_label("poor"), "偏差")
        self.assertEqual(body_common.intensity_label("Polarized"), "极化（Polarized）")
        self.assertEqual(body_common.intensity_label("Mixed"), "Mixed")


class TestScheduledTasksRedesign(unittest.TestCase):
    def test_weekdays_once_manual_and_skip_slot(self) -> None:
        # Friday 2026-12-04 09:00 -> next weekday 08:30 is Monday 2026-12-07 08:30
        fri = datetime(2026, 12, 4, 9, 0, tzinfo=TZ_SH)
        wd_sched = {"kind": "weekdays", "hour": 8, "minute": 30, "catch_up_hours": 6}
        self.assertEqual(scheduler.format_schedule_cn(wd_sched), "工作日 08:30")
        runs = scheduler.compute_next_runs(wd_sched, now=fri, count=3)
        self.assertEqual([r[:16] for r in runs], ["2026-12-07T08:30", "2026-12-08T08:30", "2026-12-09T08:30"])

        # Skip Monday 2026-12-07 -> next_trigger advances to Tuesday 2026-12-08 and Monday 08:35 is skipped
        routine = {"id": "wd_test", "enabled": True, "schedule": wd_sched, "skip_slot": "2026-12-07"}
        ev_before = scheduler.evaluate_due(routine, now=fri)
        self.assertTrue(ev_before["skipped_next"])
        self.assertEqual(ev_before["skipped_trigger"][:16], "2026-12-07T08:30")
        self.assertEqual(ev_before["next_trigger"][:16], "2026-12-08T08:30")

        ev_mon = scheduler.evaluate_due(routine, now=datetime(2026, 12, 7, 8, 35, tzinfo=TZ_SH))
        self.assertFalse(ev_mon["due"])
        self.assertEqual(ev_mon["reason"], "skipped_by_user")

        ev_tue = scheduler.evaluate_due(routine, now=datetime(2026, 12, 8, 8, 35, tzinfo=TZ_SH))
        self.assertTrue(ev_tue["due"])
        self.assertEqual(ev_tue["slot_key"], "2026-12-08")

        # One-shot schedule
        once_sched = {"kind": "once", "run_at": "2026-12-06T14:00:00+08:00"}
        self.assertTrue(scheduler.validate_schedule(once_sched)[0])
        ev_once_pre = scheduler.evaluate_due({"id": "o1", "enabled": True, "schedule": once_sched}, now=fri)
        self.assertFalse(ev_once_pre["due"])
        self.assertEqual(ev_once_pre["next_trigger"][:16], "2026-12-06T14:00")
        ev_once_due = scheduler.evaluate_due({"id": "o1", "enabled": True, "schedule": once_sched}, now=datetime(2026, 12, 6, 14, 5, tzinfo=TZ_SH))
        self.assertTrue(ev_once_due["due"])

        # Manual schedule
        ev_man = scheduler.evaluate_due({"id": "m1", "enabled": True, "schedule": {"kind": "manual"}}, now=fri)
        self.assertFalse(ev_man["due"])
        self.assertEqual(ev_man["reason"], "manual_only")
        self.assertIsNone(ev_man["next_trigger"])

    def test_launchd_discovery_and_schedule_tools(self) -> None:
        import plistlib
        import capabilities

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "hub" / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            cfg_path = root / "routines" / "config.json"
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            cfg_path.write_text((PERSONOS_ROOT / "routines" / "config.json").read_text(encoding="utf-8"), encoding="utf-8")

            # Fake LaunchAgents dir with StartCalendarInterval + KeepAlive + login-only macapp + unknown labels
            agents = root / "LaunchAgents"
            agents.mkdir()
            (agents / "com.body-tracing.sync.plist").write_bytes(plistlib.dumps({
                "Label": "com.body-tracing.sync",
                "StartCalendarInterval": [{"Hour": 8, "Minute": 0}, {"Hour": 21, "Minute": 0}],
            }))
            (agents / "com.personos.hub.plist").write_bytes(plistlib.dumps({
                "Label": "com.personos.hub", "KeepAlive": True,
            }))
            (agents / "com.personos.macapp.plist").write_bytes(plistlib.dumps({
                "Label": "com.personos.macapp",
                "RunAtLoad": True,
                "ProcessType": "Interactive",
                "ProgramArguments": ["/usr/bin/open", "-g", "-a", "/Applications/PersonOS.app"],
            }))
            (agents / "com.personos.gui-helper.plist").write_bytes(plistlib.dumps({
                "Label": "com.personos.gui-helper",
                "RunAtLoad": True,
                "ProcessType": "Interactive",
            }))
            (agents / "com.personos.feed-sync.plist").write_bytes(plistlib.dumps({
                "Label": "com.personos.feed-sync",
                "StartInterval": 3600,
            }))
            (agents / "com.personos.custom-probe.plist").write_bytes(plistlib.dumps({
                "Label": "com.personos.custom-probe",
                "StartCalendarInterval": {"Hour": 7, "Minute": 30},
            }))
            (agents / "com.personos.disabled-job.plist").write_bytes(plistlib.dumps({
                "Label": "com.personos.disabled-job",
                "Disabled": True,
                "StartInterval": 600,
            }))
            (agents / "com.local.portfolio.refresh.plist").write_bytes(plistlib.dumps({
                "Label": "com.local.portfolio.refresh",
                "KeepAlive": {"SuccessfulExit": False},
                "StartCalendarInterval": {"Hour": 7, "Minute": 30},
            }))
            now = datetime(2026, 12, 5, 10, 0, tzinfo=TZ_SH)
            sys_items = server._load_system_schedules(now, agents_dir=agents)
            self.assertEqual(len(sys_items), 5)
            raw_json = json.dumps(sys_items, ensure_ascii=False)
            self.assertNotIn("com.personos.", raw_json)
            self.assertNotIn("com.body-tracing.", raw_json)
            self.assertNotIn("com.local.", raw_json)
            self.assertNotIn("macapp", raw_json)
            self.assertNotIn("gui_helper", raw_json)
            self.assertNotIn("disabled_job", raw_json)

            sync_it = next(x for x in sys_items if x["label"] == "body_tracing_sync")
            self.assertEqual(sync_it["name"], "身体与训练数据同步")
            self.assertEqual(sync_it["next_trigger"][:16], "2026-12-05T21:00")
            port_it = next(x for x in sys_items if x["label"] == "portfolio_refresh")
            self.assertEqual(port_it["name"], "资产持仓行情刷新")
            self.assertFalse(port_it["keep_alive"])
            self.assertEqual(port_it["schedule_label"], "每天 07:30")
            hub_it = next(x for x in sys_items if x["label"] == "personos_hub")
            self.assertTrue(hub_it["keep_alive"])
            self.assertNotIn(":8790", hub_it["what"])
            feed_it = next(x for x in sys_items if x["label"] == "personos_feed_sync")
            self.assertEqual(feed_it["name"], "精选内容定时拉取")
            custom_it = next(x for x in sys_items if x["label"] == "personos_custom_probe")
            self.assertEqual(custom_it["name"], "PersonOS 定时同步任务")

            # Test chat tools + permission enforcement
            with mock.patch.object(aggregate, "ROOT", root), mock.patch.object(aggregate, "DATA_DIR", data_dir):
                # read_only blocks schedule_upsert & schedule_manage, allows schedule_list
                ro_up = capabilities.dispatch_domain_tool("schedule_upsert", {"name": "测试", "prompt": "查数据", "kind": "daily", "time": "09:00"}, permission_mode="read_only")
                self.assertFalse(ro_up["ok"])
                self.assertIn("forbidden_read_only_tool", ro_up["error"])
                ro_mg = capabilities.dispatch_domain_tool("schedule_manage", {"id": "memory_dream", "action": "skip_next"}, permission_mode="read_only")
                self.assertFalse(ro_mg["ok"])

                # workspace_write creates custom AI task & returns next_trigger
                created = capabilities.dispatch_domain_tool(
                    "schedule_upsert",
                    {"name": "早安速览", "prompt": "核对今日训练与账单异常", "kind": "weekdays", "time": "08:30", "push_mode": "asked"},
                    permission_mode="workspace_write",
                )
                self.assertTrue(created["ok"], created)
                tid = created["task"]["id"]
                self.assertTrue(created["task"]["next_trigger"])

                # schedule_list sees built-ins + custom AI task + upcoming_timeline
                listed = capabilities.dispatch_domain_tool("schedule_list", {}, permission_mode="read_only")
                self.assertTrue(listed["ok"])
                self.assertEqual(len(listed["routines"]), 5)
                self.assertGreaterEqual(len(listed["upcoming_timeline"]), 4)

                # skip_next & clear_skip via schedule_manage on BOTH custom and built-in
                sk = capabilities.dispatch_domain_tool("schedule_manage", {"id": tid, "action": "skip_next"}, permission_mode="workspace_write")
                self.assertTrue(sk["ok"])
                self.assertTrue(sk["skipped"])
                cl = capabilities.dispatch_domain_tool("schedule_manage", {"id": tid, "action": "clear_skip"}, permission_mode="workspace_write")
                self.assertTrue(cl["ok"])
                self.assertFalse(cl["skipped"])

                # pause & delete custom task
                ps = capabilities.dispatch_domain_tool("schedule_manage", {"id": tid, "action": "pause"}, permission_mode="workspace_write")
                self.assertTrue(ps["ok"])
                self.assertFalse(ps["enabled"])
                dl = capabilities.dispatch_domain_tool("schedule_manage", {"id": tid, "action": "delete"}, permission_mode="workspace_write")
                self.assertTrue(dl["ok"])


class TestRoutineDraftConfirmation(unittest.TestCase):
    def test_pack_proposal_only_emits_apply_cmd_when_pending(self) -> None:
        from routines.tasks import weekly_training_plan as wtp

        no_change = wtp._pack_proposal(
            "live_xunji_propose", "ok", 8,
            {"week": 8, "status": "no_change", "lifts": [{"template": "硬拉", "changes": []}], "upserts": []},
        )
        self.assertIsNone(no_change["apply_cmd"])
        self.assertEqual(no_change["changes"], [])

        pending = wtp._pack_proposal(
            "live_xunji_propose", "ok", 8,
            {
                "week": 8, "status": "pending",
                "lifts": [{"template": "硬拉", "changes": ["暂停垫高硬拉：105kg → 90kg"]}],
                "upserts": [{"id": "tpl-1"}],
            },
        )
        self.assertIn("next_week.py apply --week 8 --confirm", pending["apply_cmd"])
        self.assertEqual(pending["changes"], ["硬拉：暂停垫高硬拉：105kg → 90kg"])

    def test_find_run_record_rejects_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            (runs_dir / "weekly_training_plan").mkdir(parents=True, exist_ok=True)
            self.assertEqual(store.find_run_record("../etc", None, runs_dir=runs_dir), (None, None))
            self.assertEqual(store.find_run_record("weekly_training_plan", "../secret", runs_dir=runs_dir), (None, None))
            self.assertEqual(store.find_run_record("a/b", "c", runs_dir=runs_dir), (None, None))

    def test_confirm_no_change_pending_blocked_dismiss_and_triage_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_mock_body_workspace(root)
            body_root = root / "domains" / "body-tracing"
            nw_dir = body_root / "data" / "strength" / "next-week"
            nw_dir.mkdir(parents=True, exist_ok=True)
            script_path = body_root / "skills" / "strength-next-week" / "scripts" / "next_week.py"
            script_path.parent.mkdir(parents=True, exist_ok=True)
            script_path.write_text("#!/usr/bin/env python3\nprint('ok')\n", encoding="utf-8")

            cfg_path = root / "routines" / "config.json"
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            cfg_path.write_text((PERSONOS_ROOT / "routines" / "config.json").read_text(encoding="utf-8"), encoding="utf-8")
            (root / "registry.json").write_text((PERSONOS_ROOT / "registry.json").read_text(encoding="utf-8"), encoding="utf-8")
            data_dir = root / "hub" / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            token_val = "c" * 64
            (data_dir / ".mobile_token").write_text(token_val + "\n", encoding="utf-8")
            runs_dir = root / "routines" / "data" / "runs"

            # Seed week-08.json as no_change + persisted weekly_training_plan draft
            (nw_dir / "week-08.json").write_text(
                json.dumps({"week": 8, "status": "no_change", "lifts": [{"template": "硬拉", "changes": []}], "upserts": [], "blockers": []}),
                encoding="utf-8",
            )
            now_iso = datetime.now(timezone.utc).isoformat()
            rec = store.persist_run(
                "weekly_training_plan",
                {
                    "status": "ok", "trigger": "scheduled", "slot_key": "2026-12-06",
                    "started_at": now_iso, "finished_at": now_iso,
                    "title": "下周联合训练计划（12-07–12-13 · W32/力量W8）",
                    "summary": "目标 W32 / 力量第 8 周 · 减量 + CP20 复测周",
                    "awaiting_confirmation": True,
                    "period": {"start": "2026-12-07", "end": "2026-12-13", "cycling_week": 32, "strength_week": 8},
                },
                "# 下周联合训练计划草稿\n",
                runs_dir=runs_dir,
            )
            # Also seed a memory_dream awaiting_confirmation run to verify triage dedup
            store.persist_run(
                "memory_dream",
                {
                    "status": "ok", "trigger": "scheduled", "slot_key": "2026-12-06",
                    "started_at": now_iso, "finished_at": now_iso,
                    "title": "记忆沉淀与决策复盘（12-06）",
                    "summary": "生成 1 份候选草稿",
                    "awaiting_confirmation": True,
                },
                "# 记忆沉淀\n",
                runs_dir=runs_dir,
            )

            with (
                mock.patch.object(aggregate, "ROOT", root),
                mock.patch.object(aggregate, "DATA_DIR", data_dir),
                mock.patch.object(aggregate, "REGISTRY_PATH", root / "registry.json"),
                mock.patch.object(server, "LAN_MODE", False),
            ):
                server.invalidate_state_cache()
                st = server.build_state_payload()
                # Triage must include weekly_training_plan draft with confirmation meta, and NEVER memory_dream as routine_draft
                draft_triage = [x for x in st["triage_queue"] if x.get("kind") == "routine_draft"]
                self.assertEqual(len(draft_triage), 1)
                self.assertEqual(draft_triage[0]["routine_id"], "weekly_training_plan")
                self.assertEqual(draft_triage[0]["confirmation"]["proposal_status"], "no_change")
                self.assertFalse(draft_triage[0]["confirmation"]["has_xunji_changes"])
                self.assertEqual(draft_triage[0]["confirmation"]["action_label"], "确认计划")

                # 1. Confirm no_change via HTTP POST /api/routines/confirm (must NOT call subprocess.run)
                httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.PersonOSHandler)
                port = httpd.server_address[1]
                t = threading.Thread(target=httpd.serve_forever, daemon=True)
                t.start()
                try:
                    with mock.patch.object(server.subprocess, "run") as mock_sub:
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{port}/api/routines/confirm",
                            data=json.dumps({"id": "weekly_training_plan", "run_id": rec["run_id"], "action": "confirm"}).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        with urllib.request.urlopen(req) as resp:
                            body = json.loads(resp.read().decode("utf-8"))
                        mock_sub.assert_not_called()
                    self.assertTrue(body["ok"])
                    self.assertEqual(body["confirmation_status"], "confirmed_no_change")
                    self.assertFalse(body["applied_xunji"])
                    self.assertIn("无需写回", body["message"])
                    self.assertFalse(any(x.get("kind") == "routine_draft" for x in body["state"]["triage_queue"]))

                    # Idempotent repeat confirm succeeds cleanly
                    ok_rep, res_rep = server.confirm_routine_draft("weekly_training_plan", rec["run_id"], runs_dir=runs_dir, body_root=body_root)
                    self.assertTrue(ok_rep)
                    self.assertTrue(res_rep.get("already_confirmed"))

                    # 2. Seed a fresh pending draft + week-08 pending proposal -> test failure rollback & success apply via /api/v1/routines/confirm
                    later_iso = (datetime.now(timezone.utc) + timedelta(seconds=10)).isoformat()
                    rec2 = store.persist_run(
                        "weekly_training_plan",
                        {
                            "status": "ok", "trigger": "manual", "slot_key": "2026-12-07",
                            "started_at": later_iso, "finished_at": later_iso,
                            "title": "下周联合训练计划（第8周待写回）",
                            "summary": "含训记模版改动",
                            "awaiting_confirmation": True,
                            "period": {"start": "2026-12-07", "end": "2026-12-13", "cycling_week": 32, "strength_week": 8},
                        },
                        "# 待写回草稿\n",
                        runs_dir=runs_dir,
                    )
                    (nw_dir / "week-08.json").write_text(
                        json.dumps({
                            "week": 8, "status": "pending",
                            "lifts": [{"template": "硬拉", "changes": ["暂停垫高硬拉：105kg → 90kg"]}],
                            "upserts": [{"id": "tpl-deadlift"}], "blockers": [],
                        }),
                        encoding="utf-8",
                    )

                    # Mock failure: awaiting_confirmation must stay True!
                    fail_proc = mock.Mock(returncode=1, stdout="", stderr="token expired\n")
                    with mock.patch.object(server.subprocess, "run", return_value=fail_proc):
                        ok_fail, res_fail = server.confirm_routine_draft("weekly_training_plan", rec2["run_id"], runs_dir=runs_dir, body_root=body_root)
                    self.assertFalse(ok_fail)
                    self.assertIn("token expired", res_fail["error"])
                    _, still_pending = store.find_run_record("weekly_training_plan", rec2["run_id"], runs_dir=runs_dir)
                    self.assertTrue(still_pending["awaiting_confirmation"])

                    # Mock success via mobile /api/v1/routines/confirm
                    ok_proc = mock.Mock(returncode=0, stdout="已更新训记第 8 周 1 个模版\n", stderr="")
                    with mock.patch.object(server.subprocess, "run", return_value=ok_proc) as mock_sub:
                        mob_req = urllib.request.Request(
                            f"http://127.0.0.1:{port}/api/v1/routines/confirm",
                            data=json.dumps({"id": "weekly_training_plan", "run_id": rec2["run_id"], "action": "confirm"}).encode("utf-8"),
                            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token_val}"},
                            method="POST",
                        )
                        with urllib.request.urlopen(mob_req) as resp:
                            mob_body = json.loads(resp.read().decode("utf-8"))
                        argv = mock_sub.call_args.args[0]
                        self.assertEqual(argv[1:], [str(script_path.resolve()), "apply", "--week", "8", "--confirm"])
                        self.assertFalse(mock_sub.call_args.kwargs.get("shell", False))
                    self.assertTrue(mob_body["ok"])
                    self.assertTrue(mob_body["applied_xunji"])
                    self.assertEqual(mob_body["confirmation_status"], "applied")
                    wplan = next(r for r in mob_body["snapshot"]["routines"]["routines"] if r["id"] == "weekly_training_plan")
                    self.assertFalse(wplan["latest_run"]["awaiting_confirmation"])
                    self.assertEqual(wplan["latest_run"]["confirmation_status"], "applied")

                    # 3. Blocked proposal returns error; dismiss clears without calling subprocess
                    rec3_iso = (datetime.now(timezone.utc) + timedelta(seconds=20)).isoformat()
                    rec3 = store.persist_run(
                        "weekly_training_plan",
                        {
                            "status": "ok", "trigger": "manual", "slot_key": "2026-12-08",
                            "started_at": rec3_iso, "finished_at": rec3_iso,
                            "title": "阻塞草稿", "summary": "有阻塞项", "awaiting_confirmation": True,
                            "period": {"strength_week": 8},
                        },
                        "# 阻塞\n",
                        runs_dir=runs_dir,
                    )
                    (nw_dir / "week-08.json").write_text(
                        json.dumps({"week": 8, "status": "blocked", "lifts": [], "upserts": [], "blockers": ["缺少动作映射"]}),
                        encoding="utf-8",
                    )
                    ok_blk, res_blk = server.confirm_routine_draft("weekly_training_plan", rec3["run_id"], runs_dir=runs_dir, body_root=body_root)
                    self.assertFalse(ok_blk)
                    self.assertIn("缺少动作映射", res_blk["error"])

                    with mock.patch.object(server.subprocess, "run") as mock_sub:
                        ok_dis, res_dis = server.confirm_routine_draft("weekly_training_plan", rec3["run_id"], action="dismiss", runs_dir=runs_dir, body_root=body_root)
                        mock_sub.assert_not_called()
                    self.assertTrue(ok_dis)
                    self.assertEqual(res_dis["confirmation_status"], "dismissed")
                finally:
                    httpd.shutdown()
                    httpd.server_close()


class TestDailyMorningBrief(unittest.TestCase):
    def test_config_registration_and_daily_schedule_window(self) -> None:
        cfg = store.load_config(PERSONOS_ROOT / "routines" / "config.json")
        r = next((x for x in cfg.get("routines") or [] if x.get("id") == "daily_morning_brief"), None)
        self.assertIsNotNone(r)
        assert r is not None
        self.assertEqual(r["name"], "每日晨报与饮食目标")
        self.assertEqual(r["executor"], "script")
        self.assertEqual(r["push_mode"], "always")
        self.assertTrue(r["enabled"])
        self.assertEqual(r["domain"], "general")
        self.assertFalse(r["sync_before_run"])
        self.assertTrue(r["notify"])
        self.assertEqual(r["schedule"], {"kind": "daily", "hour": 8, "minute": 5, "catch_up_hours": 6})
        ok, err = scheduler.validate_schedule(r["schedule"])
        self.assertTrue(ok, err)
        self.assertEqual(scheduler.format_schedule_cn(r["schedule"]), "每天 08:05")

        # Before 08:05 today -> previous slot was yesterday 08:05 (outside 6h catch-up)
        early = datetime(2026, 12, 8, 7, 50, tzinfo=TZ_SH)
        ev_early = scheduler.evaluate_due(r, now=early)
        self.assertFalse(ev_early["due"])
        self.assertEqual(ev_early["reason"], "outside_catch_up_window")

        # 08:10 -> on_time
        on_time = datetime(2026, 12, 8, 8, 10, tzinfo=TZ_SH)
        ev_on = scheduler.evaluate_due(r, now=on_time)
        self.assertTrue(ev_on["due"])
        self.assertEqual(ev_on["slot_key"], "2026-12-08")
        self.assertEqual(ev_on["reason"], "on_time")

        # 13:00 -> within 6h catch-up window
        catch_up = datetime(2026, 12, 8, 13, 0, tzinfo=TZ_SH)
        ev_cu = scheduler.evaluate_due(r, now=catch_up)
        self.assertTrue(ev_cu["due"])
        self.assertIn("catch_up", ev_cu["reason"])

        # 15:00 -> outside 6h catch-up window
        late = datetime(2026, 12, 8, 15, 0, tzinfo=TZ_SH)
        ev_late = scheduler.evaluate_due(r, now=late)
        self.assertFalse(ev_late["due"])
        self.assertEqual(ev_late["reason"], "outside_catch_up_window")

    def test_daily_morning_brief_normal_render_privacy_and_no_water(self) -> None:
        from routines.tasks import daily_morning_brief as dmb
        import notify

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hub_data = root / "hub" / "data"
            body_root = root / "domains" / "body-tracing"
            cf_root = root / "domains" / "cashflow"
            (body_root / "data" / "unified").mkdir(parents=True, exist_ok=True)
            (body_root / "config").mkdir(parents=True, exist_ok=True)
            (cf_root / "data").mkdir(parents=True, exist_ok=True)
            hub_data.mkdir(parents=True, exist_ok=True)

            _write_json(body_root / "config" / "policy.json", {
                "target_weight_kg": "68.0–70.0",
                "fueling_policy": {
                    "rest_carb_g_per_kg": [3.0, 4.0],
                    "moderate_carb_g_per_kg": [5.0, 6.0],
                    "heavy_double_carb_g_per_kg": [6.5, 8.0],
                    "protein_g_per_kg": [1.8, 2.2],
                    "on_bike_carb_g_per_h_hiit": [60, 90],
                    "on_bike_carb_g_per_h_z2_long": [60, 80],
                },
            })
            _write_json(body_root / "data" / "unified" / "snapshot.json", {
                "as_of_date": "2026-12-07",
                "readiness": {
                    "level": "amber",
                    "recommendation": "MODERATE",
                    "data_lag_days": 1,
                    "reasons": ["近 36h 有下肢力量训练（硬拉）"],
                    "signals": {
                        "hrv": {"overnight_value": 61.5, "as_of": "2026-12-07"},
                        "rhr": {"value": 58.0, "as_of": "2026-12-07"},
                        "sleep": {"hours": 6.6, "as_of": "2026-12-07"},
                        "acwr": {"value": 1.05},
                    },
                },
                "body_composition": {"weight_kg": 76.0, "weight_date": "2026-12-08"},
                "health": {
                    "tdee_7d_avg": 2650.0,
                    "recent_30d": [
                        {"date": "2026-12-07", "basal_kcal": 1750.0, "active_kcal": 950.0},
                    ],
                },
                "intake": {
                    "as_of_date": "2026-12-08",
                    "water_ml": 900.0,
                    "water_goal_ml": 2600,
                    "protein_g": 42.0,
                    "protein_goal_g": 152,
                    "carbs_g": 75.0,
                    "calories_kcal": 610.0,
                },
                "strength": {
                    "this_week_plan": [
                        {
                            "date": "2026-12-08",
                            "title": "卧推",
                            "deload": True,
                            "exercises": [
                                {"key": "main", "name": "杠铃卧推", "weight": 65, "sets": 2, "reps": 4, "rpe": "≤6"},
                            ],
                        }
                    ]
                },
                "this_week": [
                    {
                        "date": "2026-12-08",
                        "day_cn": "周二",
                        "is_today": True,
                        "blueprint_cycling": "VO₂max 30/15（晚间）",
                        "blueprint_strength": "卧推 / 推日（午间）",
                        "planned_cycling": [{"name": "W32 减量 Seiler 2×8min｜50min", "duration_hours": 0.83}],
                        "actual_cycling": [],
                        "actual_strength": [],
                    }
                ],
            })
            _write_json(hub_data / "calendar_today.json", {
                "synced_at": "2026-12-08T07:55:00+08:00",
                "events": [
                    {"title": "产品评审", "start": "2026-12-08T10:00:00+08:00", "end": "2026-12-08T11:00:00+08:00", "all_day": False},
                    {"title": "居家办公", "start": "2026-12-08T00:00:00+08:00", "end": "2026-12-08T23:59:00+08:00", "all_day": True},
                    {"title": "明日会议（不应出现）", "start": "2026-12-09T10:00:00+08:00", "end": "2026-12-09T11:00:00+08:00", "all_day": False},
                ],
                "reminders": [
                    {"title": "提醒一", "due": "2026-12-07T18:00:00+08:00", "priority": 1},
                    {"title": "提醒二", "due": "2026-12-08T12:00:00+08:00", "priority": 5},
                    {"title": "提醒三", "priority": 0},
                    {"title": "提醒四", "priority": 0},
                    {"title": "提醒五", "priority": 0},
                    {"title": "提醒六（超出前五）", "priority": 0},
                    {"title": "提醒七（超出前五）", "priority": 0},
                ],
            })
            # Cashflow alert containing sensitive financial amount & card number -> must be scrubbed!
            _write_json(cf_root / "data" / "snapshot.json", {
                "generated_at": "2026-12-08T07:30:00+08:00",
                "alerts": [
                    {
                        "id": "cf_due_1",
                        "kind": "cmb_due_date",
                        "severity": "high",
                        "title": "招商银行信用卡还款日临近：应还 ¥18,888.50，尾号卡 6225880112345678",
                        "detail": "余额 20000 元",
                    }
                ],
            })

            res = dmb.run({
                "personos_root": root,
                "hub_data_dir": hub_data,
                "now": datetime(2026, 12, 8, 8, 5, tzinfo=TZ_SH),
                "ref_date": date(2026, 12, 8),
                "params": {"feishu": True},
            })

            chat_md = res["chat_markdown"]
            notify_line = res["notify_body"]
            report_md = res["markdown"]

            # All 3 sections present and accurate
            self.assertIn("全天 居家办公", chat_md)
            self.assertIn("10:00 产品评审", chat_md)
            self.assertNotIn("明日会议", chat_md)
            self.assertIn("共 7 条，前 5 条", chat_md)
            self.assertIn("提醒一（已逾期）", chat_md)
            self.assertIn("提醒二（今天）", chat_md)
            self.assertNotIn("提醒六", chat_md)

            # Readiness lag & training details
            self.assertIn("降强度", chat_md)
            self.assertIn("健康数据滞后 1 天", chat_md)
            self.assertIn("W32 减量 Seiler 2×8min｜50min", chat_md)
            self.assertIn("杠铃卧推 65 kg 2×4", chat_md)

            # Nutrition targets + logged progress + remaining budget
            self.assertIn("目标 152 g", chat_md)
            self.assertIn("今日已摄入 42 g", chat_md)
            self.assertIn("目标 551 g", chat_md)
            self.assertIn("今日已摄入 75 g", chat_md)
            self.assertIn("参考目标约 2350 kcal", chat_md)
            self.assertIn("还可摄入约 1740 kcal", chat_md)

            # Mac notification compact one-liner
            self.assertIn("蛋白 152 g / 碳水 551 g", notify_line)
            self.assertIn("待办 8 项", notify_line)
            self.assertLessEqual(len(notify_line), 120)

            # Strictly NO water tracking and NO sensitive financial amounts/card numbers
            for text in (chat_md, notify_line, report_md, json.dumps(res["kpis"], ensure_ascii=False)):
                for water_word in ("饮水", "喝水", "water", "Water", "ml", "水分"):
                    self.assertNotIn(water_word, text)
                for secret_tok in ("18,888", "¥", "6225880112345678", "20000 元", "500 股"):
                    self.assertNotIn(secret_tok, text)
                self.assertFalse(notify.has_sensitive_content(text), f"Sensitive leak detected: {text}")

    def test_daily_morning_brief_missing_data_is_honest(self) -> None:
        from routines.tasks import daily_morning_brief as dmb

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            res = dmb.run({
                "personos_root": root,
                "hub_data_dir": root / "hub" / "data",
                "now": datetime(2026, 12, 8, 8, 5, tzinfo=TZ_SH),
                "ref_date": date(2026, 12, 8),
                "params": {"feishu": True},
            })
            chat_md = res["chat_markdown"]
            self.assertIn("缺日历同步数据", chat_md)
            self.assertIn("缺少身体与训练快照数据", chat_md)
            self.assertIn("暂无法计算蛋白质目标", chat_md)
            self.assertIn("暂无法计算碳水目标", chat_md)
            self.assertIn("暂无法估算参考热量目标", chat_md)
            for water_word in ("饮水", "喝水", "water", "ml"):
                self.assertNotIn(water_word, chat_md)

    def test_daily_morning_brief_execution_delivery_and_feishu_failure_isolation(self) -> None:
        import harness
        import notify

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_mock_body_workspace(root)
            hub_data = root / "hub" / "data"
            hub_data.mkdir(parents=True, exist_ok=True)
            routines_data = root / "routines" / "data"
            runs_dir = routines_data / "runs"

            cfg = store.load_config(PERSONOS_ROOT / "routines" / "config.json")
            brief_cfg = next(r for r in cfg["routines"] if r["id"] == "daily_morning_brief")

            notify.get_event_bus().reset()
            try:
                with (
                    mock.patch.object(aggregate, "ROOT", root),
                    mock.patch.object(aggregate, "DATA_DIR", hub_data),
                    mock.patch.object(notify, "is_test_or_suppressed_env", return_value=False),
                    mock.patch.object(notify, "is_quiet_hours", return_value=False),
                ):
                    # 1. dry_run writes nothing and sends nothing
                    with mock.patch.object(notify, "send_feishu") as m_feishu_dry:
                        dry_res = runner.execute_routine(
                            brief_cfg,
                            trigger="manual",
                            now=datetime(2026, 12, 8, 8, 5, tzinfo=TZ_SH),
                            dry_run=True,
                            personos_root=root,
                            data_dir=routines_data,
                            runs_dir=runs_dir,
                        )
                    self.assertTrue(dry_res["dry_run"])
                    m_feishu_dry.assert_not_called()
                    self.assertEqual(len(notify.get_event_bus().recent_events()), 0)
                    self.assertIsNone(harness.load_thread(harness.MAIN_THREAD_ID))

                    # 2. Scheduled run where Feishu lacks im:message:send_as_bot -> MUST NOT block report, chat_main, or Mac notify
                    feishu_err = {
                        "ok": False,
                        "channel": "feishu",
                        "error": "飞书机器人缺少发消息权限（im:message:send_as_bot），请前往飞书开发者后台开通机器人权限并发布新版本",
                        "missing_scopes": ["im:message:send_as_bot"],
                        "console_url": "https://open.feishu.cn/app/cli_mock/auth",
                    }
                    with mock.patch.object(notify, "send_feishu", return_value=feishu_err) as m_feishu:
                        run1 = runner.execute_routine(
                            brief_cfg,
                            trigger="scheduled",
                            slot_key="2026-12-08",
                            counts_for_slot=True,
                            now=datetime(2026, 12, 8, 8, 5, tzinfo=TZ_SH),
                            personos_root=root,
                            data_dir=routines_data,
                            runs_dir=runs_dir,
                        )
                    self.assertEqual(run1["status"], "ok")
                    self.assertTrue((runs_dir / "daily_morning_brief" / f"{run1['run_id']}.md").exists())
                    self.assertEqual(m_feishu.call_count, 1)
                    # Main thread received proactive message
                    main_t = harness.load_thread(harness.MAIN_THREAD_ID)
                    self.assertIsNotNone(main_t)
                    assert main_t is not None
                    self.assertEqual(len(main_t["messages"]), 1)
                    self.assertEqual(main_t["messages"][0]["dedup_key"], "daily_morning_brief:2026-12-08")
                    # Mac notification published with personos://chat deeplink
                    evs = notify.get_event_bus().recent_events()
                    self.assertEqual(len(evs), 1)
                    self.assertEqual(evs[0]["deeplink"], "personos://chat")
                    # Feishu error cleanly recorded on persisted run record without leaking open_id
                    self.assertTrue(any("im:message:send_as_bot" in w for w in run1.get("warnings") or []))
                    self.assertEqual(run1["delivery"]["notify"]["feishu"]["missing_scopes"], ["im:message:send_as_bot"])
                    persisted_disk = json.loads((runs_dir / "daily_morning_brief" / f"{run1['run_id']}.json").read_text(encoding="utf-8"))
                    self.assertIn("feishu", persisted_disk["delivery"]["notify"])
                    self.assertNotIn("ou_", json.dumps(persisted_disk, ensure_ascii=False))

                    # 3. Manual re-run same day -> main thread stays idempotent (still 1 message), Feishu succeeds now
                    with mock.patch.object(notify, "send_feishu", return_value={"ok": True, "channel": "feishu", "message_id": "om_test_1"}) as m_feishu2:
                        run2 = runner.execute_routine(
                            brief_cfg,
                            trigger="manual",
                            now=datetime(2026, 12, 8, 8, 20, tzinfo=TZ_SH),
                            personos_root=root,
                            data_dir=routines_data,
                            runs_dir=runs_dir,
                        )
                    self.assertEqual(run2["status"], "ok")
                    self.assertEqual(m_feishu2.call_count, 1)
                    self.assertTrue(run2["delivery"]["main_thread"]["duplicate"])
                    self.assertFalse(run2["delivery"]["main_thread"]["written"])
                    self.assertIn("feishu", run2["delivery"]["notify"]["channels"])
                    self.assertIn("macos", run2["delivery"]["notify"]["channels"])
                    main_t2 = harness.load_thread(harness.MAIN_THREAD_ID)
                    self.assertIsNotNone(main_t2)
                    assert main_t2 is not None
                    self.assertEqual(len(main_t2["messages"]), 1)
            finally:
                notify.get_event_bus().reset()


if __name__ == "__main__":
    unittest.main()
