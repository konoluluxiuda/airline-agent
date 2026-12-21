"""Negative controls for the offline scorer, not additional business cases."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments/airline_business"))
from run_offline_scenario_eval import CASES, grade


class ScenarioGraderTest(unittest.TestCase):
    def setUp(self):
        self.cases = {c["id"]: c for c in json.loads(CASES.read_text())}

    def score(self, case_id, turn, row):
        case = self.cases[case_id]
        return grade(row, case["order"], case["turns"][turn]["expected"], "", "")

    def test_budget_only_cannot_restore_stale_date(self):
        row = {"state": "needs_info", "trace": [], "counters": {"tool_calls": 0},
               "flight_options": {"status": "needs_info", "reservation_id": "0BMOWC", "items": [],
                                  "missing": ["target_date"], "matched_count": 0,
                                  "criteria": {"max_extra_cents": 3000, "latest_departure": "15:00"}}}
        self.assertTrue(all(self.score("date-budget", 2, row).values()))
        row["flight_options"]["criteria"]["target_date"] = "2024-05-16"
        self.assertFalse(self.score("date-budget", 2, row)["filters"])

    def test_empty_without_a_search_is_not_evidence(self):
        row = {"state": "needs_info", "trace": [], "counters": {"tool_calls": 0},
               "flight_options": {"status": "empty", "reservation_id": "0BMOWC", "items": [],
                                  "missing": [], "matched_count": 0,
                                  "criteria": {"target_date": "2024-05-16", "max_total_cents": 34500,
                                               "latest_departure": "13:00"}}}
        self.assertFalse(self.score("price-clock-boundary", 0, row)["tools"])
        row["trace"] = [{"tool": "search_flight_options"}]
        row["counters"]["tool_calls"] = 1
        self.assertTrue(all(self.score("price-clock-boundary", 0, row).values()))
        del row["flight_options"]["items"]
        self.assertFalse(self.score("price-clock-boundary", 0, row)["offers"])
        row["flight_options"]["items"] = []
        row["flight_options"]["items"].append({"flight_number": "HAT232", "date": "2024-05-16",
                                                 "total_fare_cents": 34600, "delta_cents": 2800})
        self.assertFalse(self.score("price-clock-boundary", 0, row)["offers"])

    def test_half_of_order_refund_is_not_the_total(self):
        change = {"status": "available", "flight_number": "HAT189", "target_date": "2024-05-18",
                  "cabin": "economy", "party_size": 2, "delta_cents": -10200}
        row = {"state": "answer", "alternatives": [], "counters": {"tool_calls": 3},
               "trace": [{"tool": name} for name in ("check_cancellation", "read_cancellation_policy", "preview_change")],
               "comparison": {"reservation_id": "0BMOWC", "change": change,
                              "cancellation": {"status": "needs_review", "code": "cancellation_insurance_review"}}}
        self.assertTrue(self.score("two-passenger-refund", 0, row)["options"])
        change["delta_cents"] = -5100
        self.assertFalse(self.score("two-passenger-refund", 0, row)["options"])
