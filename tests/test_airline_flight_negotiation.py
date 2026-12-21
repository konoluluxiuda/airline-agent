"""Traveler-scoped permission for diagnosing an empty exact flight search."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from airline_flight_preferences import parse_preferences


class NegotiationIntentTest(unittest.TestCase):
    strict = {"target_date": "2024-05-16", "party_size": 2, "cabin": "economy",
              "earliest_departure": "06:00", "latest_departure": "11:59", "max_extra_cents": 3000}

    def check_policy(self, text, expected, *, previous=None, locked=(), **policy):
        old = self.strict if previous is None else previous
        before = deepcopy(old)
        criteria, missing, _ = parse_preferences(text, old, party_size=2)
        self.assertEqual(old, before)
        self.assertEqual(missing, [])
        rules = criteria.pop("negotiation", {"allowed": [], "locked": []})
        self.assertEqual(rules, {"allowed": expected, "locked": list(locked), **policy})
        self.assertEqual(criteria, self.strict)
        return {**criteria, "negotiation": rules}

    def test_permission_is_separate_from_exact_inputs_and_actions(self):
        self.check_policy("先算钱，别改订单。", [])
        self.check_policy("没有合适的也没关系，先不办。", [])
        self.check_policy("两个条件冲突的话，先给我列一下方案。别动订单。", ["budget", "time"])
        self.check_policy("如果不能兼顾，守住时间要多付多少？守住预算最早几点能走？", ["budget", "time"])
        self.check_policy("预算不能动，但起飞时间可以推迟一点。", ["time"], locked=["budget"])
        self.check_policy("下午绝对不行，钱可以再商量。", ["budget"], locked=["time"])

    def test_later_revocation_veto_and_filter_revision(self):
        both = self.check_policy("如果时间和预算不能同时满足，就告诉我差在哪。", ["budget", "time"])
        fixed_time = self.check_policy("下午绝对不行，钱可以再商量。", ["budget"], locked=["time"], previous=both)
        self.check_policy("我没说钱可以商量。", [], locked=["budget", "time"], previous=fixed_time)
        self.check_policy("钱绝对不能多花。", ["time"], locked=["budget"], previous=both)
        self.check_policy("不允许调整时间。", ["budget"], locked=["time"], previous=both)
        self.check_policy("我不接受晚上出发。", ["budget"], locked=["time"], previous=both)
        self.check_policy("不要比较。", [], locked=["budget", "time"], previous=both)
        self.check_policy("按原条件查，不再试算。", [], locked=["budget","time"], previous=both)
        revised, missing, _ = parse_preferences("把整单补差上限改为42.00元，按新条件重查。", both, party_size=2)
        self.assertEqual(missing, [])
        self.assertEqual(revised, {**self.strict, "max_extra_cents": 4200})

    def test_excluded_period_outside_prior_window_vs_overlapping(self):
        self.check_policy("下午绝不行，预算可以放宽。", ["budget"], locked=["time"])
        prior = {**self.strict, "latest_departure": "15:00"}
        terms, missing, _ = parse_preferences("下午绝不行，预算可以放宽。", prior)
        self.assertEqual(missing, ["departure_time"])
        self.assertNotEqual(terms.get("earliest_departure"), "12:00")
        self.assertIn("time", terms["negotiation"]["locked"])

    def test_numeric_hypothetical_never_broadens_or_authorizes_unlimited_probe(self):
        both = self.check_policy("预算和时间都可以分别放宽。", ["budget", "time"])
        for text in ("预算可以放宽到40元，先看看。", "如果把预算调到40元会怎样？", "最多再加十块", "如果最多愿意再多花10元"):
            with self.subTest(text=text):
                unchanged, missing, _ = parse_preferences(text, both)
                self.assertEqual(missing, ["negotiation_bound"])
                self.assertEqual(unchanged["negotiation"]["allowed"], [])
                self.assertEqual(unchanged["max_extra_cents"], 3000)
                still_pending, missing, _ = parse_preferences("继续看吧", unchanged)
                self.assertEqual(missing, ["negotiation_bound"])
                confirmed, missing, _ = parse_preferences("按整单最多补40元重查。", still_pending)
                self.assertEqual((confirmed["max_extra_cents"], missing), (4000, []))

    def test_missing_bounds_do_not_grant_open_ended_probe(self):
        terms, missing, _ = parse_preferences("钱可以商量，时间可以放宽。", {"target_date":"2024-05-16"})
        self.assertEqual(missing, [])
        self.assertNotIn("negotiation", terms)
        _, missing, _ = parse_preferences("2024年5月16日，两人上午走，预算30元，如果两个条件冲突请列出选项。", {})
        self.assertEqual(missing, ["budget"])

    def test_first_feasible_requires_explicit_goal(self):
        prior = self.check_policy("两个条件都可以试着放宽，先查放宽预算，找到一个可行的就停。",
                                  ["budget", "time"], goal="first_feasible", preferred="budget")
        self.check_policy("现在两种都要，都列出来。", ["budget", "time"], preferred="budget", previous=prior)
        self.check_policy("先给我一个就好。", [])
