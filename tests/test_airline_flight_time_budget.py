"""Traveler budget and time bounds in an order-bound rebooking conversation."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from airline_flight_preferences import parse_preferences


def turn(message, prior=None):
    return parse_preferences(message, {"target_date": "2024-05-16", **(prior or {})})


class FlightTimeBudgetTest(unittest.TestCase):
    def test_clocks_ranges_periods_and_endpoint_inclusivity(self):
        for phrase, low, high in (
            ("下午三点或更早起飞", None, "15:00"),
            ("15:00或更晚", "15:00", None),
            ("下午三点前起飞", None, "14:59"),
            ("不要早于15:00", "15:00", None),
            ("下午1到3点", "13:00", "15:00"),
            ("下午一点半至三点", "13:30", "15:00"),
            ("13:20–15:00", "13:20", "15:00"),
            ("不早于13:00，不晚于15:00", "13:00", "15:00"),
            ("下午出发", "12:00", "17:59"),
            ("要早上的", "06:00", "11:59"),
        ):
            with self.subTest(phrase=phrase):
                criteria, missing, _ = turn(phrase)
                self.assertEqual(missing, [])
                self.assertEqual((criteria.get("earliest_departure"), criteria.get("latest_departure")), (low, high))

    def test_ambiguous_date_does_not_reuse_previous_day_after_budget_followup(self):
        prior = {"target_date": "2024-05-16"}
        pending, missing, _ = parse_preferences("改到2024-05-17或2024-05-18", prior)
        self.assertEqual(missing, ["target_date"])
        updated, missing, _ = parse_preferences("整单最多补30元", pending)
        self.assertEqual(missing, ["target_date"])
        self.assertNotIn("target_date", updated)
        resolved, missing, _ = parse_preferences("2024-05-18", updated)
        self.assertEqual(missing, [])
        self.assertEqual((resolved["target_date"], resolved["max_extra_cents"]), ("2024-05-18", 3000))

    def test_ambiguous_time_survives_unrelated_followup_and_can_be_replaced(self):
        first, missing, _ = turn("三点钟起飞")
        self.assertEqual(missing, ["departure_time"])
        next_turn, missing, _ = turn("整单最多补30元", first)
        self.assertEqual(missing, ["departure_time"])
        final, missing, _ = turn("最晚15:00", next_turn)
        self.assertEqual(missing, [])
        self.assertEqual((final["max_extra_cents"], final["latest_departure"]), (3000, "15:00"))
        self.assertNotIn("departure_pending", final)

    def test_excluded_period_is_never_used_as_positive_window(self):
        for phrase in ("先不要下午的班", "下午的航班不考虑", "不想下午起飞", "避开下午"):
            with self.subTest(phrase=phrase):
                pending, missing, _ = turn(phrase, {"earliest_departure": "12:00", "latest_departure": "17:59"})
                self.assertEqual(missing, ["departure_time"])
                self.assertNotIn("earliest_departure", pending)
                self.assertNotIn("latest_departure", pending)
                self.assertEqual(turn("总价300元", pending)[1], ["departure_time"])
                resolved, missing, _ = turn("只看上午", pending)
                self.assertEqual((missing, resolved["latest_departure"]), ([], "11:59"))
        criteria, missing, _ = turn("不要下午的班，只看上午")
        self.assertEqual((missing, criteria["latest_departure"]), ([], "11:59"))
        self.assertEqual(turn("不要下午，只看中午")[1], ["departure_time"])

    def test_strict_budget_and_explicit_correction(self):
        for phrase, key, cents in (
            ("整单最多补30元", "max_extra_cents", 3000),
            ("补差低于30", "max_extra_cents", 2999),
            ("新票总价小于300.01元", "max_total_cents", 30000),
            ("不想再补差", "max_extra_cents", 0),
            ("票价低于200元，改为不高于300元", "max_total_cents", 30000),
        ):
            with self.subTest(phrase=phrase):
                criteria, missing, _ = turn(phrase)
                self.assertEqual(missing, [])
                self.assertEqual(criteria[key], cents)

    def test_incomplete_budget_persists_and_accepts_amount_only_or_basis_only(self):
        first, missing, _ = turn("整单新票价预算")
        self.assertEqual(missing, ["budget"])
        second, missing, _ = turn("商务舱", first)
        self.assertEqual(missing, ["budget"])
        final, missing, _ = turn("350", second)
        self.assertEqual(missing, [])
        self.assertEqual(final["max_total_cents"], 35000)
        first, missing, _ = turn("预算30元")
        self.assertEqual(missing, ["budget"])
        second, missing, _ = turn("挑便宜的", first)
        self.assertEqual(missing, ["budget"])
        final, missing, _ = turn("整单最多补差", second)
        self.assertEqual(missing, [])
        self.assertEqual(final["max_extra_cents"], 3000)

    def test_invalid_amount_and_budget_basis_do_not_leak_into_search(self):
        for phrase in ("补差不超过-20元", "总票价低于30.1234元", "补差2e3元", "票价至少30元",
                       "票价30到50元", "最多补30美元", "每人最多补40元", "预算20元或30元"):
            with self.subTest(phrase=phrase):
                first, missing, _ = turn(phrase)
                self.assertEqual(missing, ["budget"])
                _, missing, _ = turn("按最早起飞排序", first)
                self.assertEqual(missing, ["budget"])
                fixed, missing, _ = turn("整单最多补30元", first)
                self.assertEqual(missing, [])
                self.assertEqual(fixed["max_extra_cents"], 3000)
                self.assertNotIn("budget_pending", fixed)

    def test_per_passenger_limits_use_verified_party_and_can_be_revised_to_whole_order(self):
        date_only = {"target_date": "2024-05-16"}
        for phrase, key, expected in (
            ("两个人每人票价最多150元", "max_total_cents", 30000),
            ("每人最多补15元", "max_extra_cents", 3000),
            ("每人补差严格低于15元", "max_extra_cents", 2998),
        ):
            with self.subTest(phrase=phrase):
                criteria, missing, _ = parse_preferences(phrase, date_only, party_size=2)
                self.assertEqual(missing, [])
                self.assertEqual(criteria[key], expected)
                self.assertNotIn("budget_unit", criteria)
                updated, missing, _ = parse_preferences("改成整单最多补20元", criteria, party_size=2)
                self.assertEqual(updated["max_extra_cents"], 2000)
                self.assertEqual(missing, [])
        pending, missing, _ = parse_preferences("人均150元", date_only, party_size=2)
        self.assertEqual(missing, ["budget"])
        self.assertEqual((pending["budget_amount_cents"], pending["budget_unit"]), (15000, "per_person"))
        resolved, missing, _ = parse_preferences("指新票总价", pending, party_size=2)
        self.assertEqual(missing, [])
        self.assertEqual(resolved["max_total_cents"], 30000)
        unresolved, missing, _ = parse_preferences("每人补差上限15元", date_only)
        self.assertEqual(missing, ["budget"])
        resolved, missing, _ = parse_preferences("整单最多补25元", unresolved)
        self.assertEqual(resolved["max_extra_cents"], 2500)
        self.assertEqual(missing, [])

    def test_change_party_size_recalculates_per_person_budget_for_schedule(self):
        context = {"origin": "PHL", "destination": "LGA", "target_date": "2024-05-16", "cabin": "economy"}
        two, missing, _ = parse_preferences("两个人，每人预算150元", context, schedule=True)
        self.assertEqual((missing, two["max_total_cents"]), ([], 30000))
        three, missing, _ = parse_preferences("改成三个人", two, schedule=True)
        self.assertEqual((missing, three["max_total_cents"], three["party_size"]), ([], 45000, 3))
        whole, missing, _ = parse_preferences("现在整单预算400元", three, schedule=True)
        self.assertEqual((missing, whole["max_total_cents"]), ([], 40000))
        one, missing, _ = parse_preferences("一人", whole, schedule=True)
        self.assertEqual((missing, one["max_total_cents"], one["party_size"]), ([], 40000, 1))
