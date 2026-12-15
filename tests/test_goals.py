"""Unit tests for hub/goals.py (goal progress engine) with synthetic data only."""
from __future__ import annotations

import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HUB_DIR = Path(__file__).resolve().parent.parent / "hub"
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

import goals  # noqa: E402

TODAY = date(2026, 6, 15)
NOW = datetime(2026, 6, 15, 9, 0, tzinfo=timezone(timedelta(hours=8)))
GOALS = {
    "cycling": {"wkg_target": 4.0},
    "sleep": {"target_hours": 7.5, "window_nights": 14},
    "weight": {"trend_window_days": 42, "min_weigh_ins_per_week": 3, "max_loss_pct_per_week": 1.0},
}
POLICY = {"target_weight_kg": "60.0–61.0"}


def _snapshot(**overrides: object) -> dict:
    snap = {
        "cycling": {"ftp": 200, "eftp": 210, "wkg": 3.08, "planned_workouts": []},
        "body_composition": {"weight_kg": 65.0, "weight_date": TODAY.isoformat()},
        "intake": {},
    }
    snap.update(overrides)
    return snap


def _days(weights: dict[int, float] | None = None, sleep: dict[int, float] | None = None) -> list[dict]:
    """Build daily rows keyed by 'days ago'."""
    rows: dict[int, dict] = {}
    for ago, w in (weights or {}).items():
        rows.setdefault(ago, {"date": (TODAY - timedelta(days=ago)).isoformat(), "health": {}})["health"]["weight_kg"] = w
    for ago, h in (sleep or {}).items():
        rows.setdefault(ago, {"date": (TODAY - timedelta(days=ago)).isoformat(), "health": {}})["health"]["sleep_hours"] = h
    return [rows[k] for k in sorted(rows, reverse=True)]


def _item(result: dict, key: str) -> dict:
    return next(it for it in result["items"] if it["key"] == key)


class TestGoalHelpers(unittest.TestCase):
    def test_parse_range_and_slope(self) -> None:
        self.assertEqual(goals.parse_range("68.5–69.0"), (68.5, 69.0))
        self.assertEqual(goals.parse_range("69-68"), (68.0, 69.0))
        self.assertEqual(goals.parse_range(70), (70.0, 70.0))
        self.assertIsNone(goals.parse_range("目标待定"))
        self.assertAlmostEqual(goals.linear_slope([(0, 1.0), (1, 3.0), (2, 5.0)]), 2.0)
        self.assertIsNone(goals.linear_slope([(1, 1.0), (1, 2.0)]))


class TestGoalEngine(unittest.TestCase):
    def test_missing_snapshot_is_unavailable(self) -> None:
        res = goals.build_goals(snapshot={}, policy=POLICY, days=[], now=NOW, goals=GOALS)
        self.assertFalse(res["available"])

    def test_wkg_gap_math_and_next_test(self) -> None:
        snap = _snapshot()
        snap["cycling"]["planned_workouts"] = [
            {"date": (TODAY + timedelta(days=9)).isoformat(), "name": "CP20 复测"},
            {"date": (TODAY - timedelta(days=1)).isoformat(), "name": "CP20 复测（已过）"},
        ]
        res = goals.build_goals(snapshot=snap, policy=POLICY, days=[], now=NOW, goals=GOALS)
        wkg = res["wkg"]
        self.assertEqual(wkg["ftp_needed_now"], 260)  # ceil(4.0 * 65)
        self.assertEqual(wkg["gap_w_now"], 60)
        self.assertEqual(wkg["ftp_needed_at_goal_weight"], 242)  # ceil(4.0 * 60.5)
        self.assertEqual(wkg["next_test"]["days_left"], 9)
        it = _item(res, "wkg")
        self.assertEqual(it["target_text"], "4.0 W/kg")
        self.assertIn("60 W", it["summary"])
        self.assertIn("eFTP", it["nudge"])  # 210 >= 200 * 1.03

    def test_weight_trend_on_track_gives_eta(self) -> None:
        weights = {35: 66.4, 28: 66.0, 21: 65.6, 14: 65.2, 7: 64.8, 0: 64.4}  # -0.4 kg/week
        snap = _snapshot(body_composition={"weight_kg": 64.4, "weight_date": TODAY.isoformat()})
        res = goals.build_goals(snapshot=snap, policy=POLICY, days=_days(weights=weights), now=NOW, goals=GOALS)
        w = res["weight"]
        self.assertAlmostEqual(w["rate_kg_per_week"], -0.4, places=2)
        self.assertEqual(w["eta_weeks"], 9)  # ceil((64.4 - 61.0) / 0.4)
        self.assertEqual(_item(res, "weight")["status"], "good")

    def test_weight_sparse_or_clustered_samples_do_not_fabricate_trend(self) -> None:
        clustered = {9: 66.0, 6: 65.8, 3: 65.5, 0: 65.0}
        res = goals.build_goals(snapshot=_snapshot(), policy=POLICY, days=_days(weights=clustered), now=NOW, goals=GOALS)
        w = res["weight"]
        self.assertNotIn("rate_kg_per_week", w)
        self.assertIn("跨 2 周", w["trend_reason"])
        it = _item(res, "weight")
        self.assertEqual(it["status"], "info")
        self.assertIn("建议每周至少 3 次", it["nudge"])

    def test_weight_losing_too_fast_is_flagged(self) -> None:
        weights = {28: 70.0, 21: 69.0, 14: 68.0, 7: 67.0, 0: 66.0}  # ~ -1.5%/week
        snap = _snapshot(body_composition={"weight_kg": 66.0, "weight_date": TODAY.isoformat()})
        res = goals.build_goals(snapshot=snap, policy=POLICY, days=_days(weights=weights), now=NOW, goals=GOALS)
        it = _item(res, "weight")
        self.assertEqual(it["status"], "caution")
        self.assertIn("偏快", it["summary"])

    def test_sleep_adherence_streak_and_invalid_nights(self) -> None:
        sleep = {0: 7.8, 1: 7.6, 2: 6.0, 3: 8.0, 4: 1.0}  # 1.0h is an unworn watch -> ignored
        res = goals.build_goals(snapshot=_snapshot(), policy=POLICY, days=_days(sleep=sleep), now=NOW, goals=GOALS)
        s = res["sleep"]
        self.assertEqual((s["nights"], s["nights_met"], s["streak"]), (4, 3, 2))
        self.assertEqual(_item(res, "sleep")["status"], "good")

    def test_intake_separates_unlogged_days_from_misses(self) -> None:
        rows = [{"date": (TODAY - timedelta(days=i)).isoformat(), "protein": p, "water": w, "carbs": 0} for i, (p, w) in enumerate([(50, 500), (140, 2600), (0, 0), (90, 1200), (0, 0), (130, 2700)])]
        snap = _snapshot(intake={"protein_goal_g": 120, "water_goal_ml": 2500, "trailing_7d": rows})
        res = goals.build_goals(snapshot=snap, policy=POLICY, days=[], now=NOW, goals=GOALS)
        it_sec = res["intake"]
        # today's row (i=0) is excluded as incomplete; 5 complete days, 2 unlogged, protein met on 2 of 3 logged
        self.assertEqual((it_sec["days"], it_sec["logged_days"], it_sec["protein_met_days"]), (5, 3, 2))
        self.assertNotIn("water_met_days", it_sec)
        self.assertIn("没有记录", _item(res, "intake")["nudge"])
        self.assertIn("蛋白达标 2/3 天", res["headline"])

        # A day with only carbs logged still counts as a logged day, without diluting protein adherence denominator
        rows_with_carbs = [dict(r) for r in rows]
        rows_with_carbs[2]["carbs"] = 180
        snap_c = _snapshot(intake={"protein_goal_g": 120, "water_goal_ml": 2500, "trailing_7d": rows_with_carbs})
        res_c = goals.build_goals(snapshot=snap_c, policy=POLICY, days=[], now=NOW, goals=GOALS)
        self.assertEqual(res_c["intake"]["logged_days"], 4)
        self.assertEqual(res_c["intake"]["protein_logged_days"], 3)
        self.assertEqual(res_c["intake"]["protein_met_days"], 2)
        self.assertEqual(_item(res_c, "intake")["value_text"], "2/3")
        self.assertIn("蛋白达标 2/3 天", res_c["headline"])


if __name__ == "__main__":
    unittest.main()
