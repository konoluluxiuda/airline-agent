"""Text-to-route contract shared by order identification and candidate lookup."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from airline_flight_preferences import extract_route, parse_preferences


class FlightRouteWording(unittest.TestCase):
    def test_roles_are_independent_of_mention_order(self):
        for text in (
            "目的地是洛杉矶，出发地是迈阿密",
            "目的地：LAX，从MIA出发",
            "Los Angeles是目的地，Miami是出发地",
            "5月16日，迈阿密飞洛杉矶，两人预算300元",
            "从MIA到LAX",
            "MIA → LAX",
            "Flying to Los Angeles from Miami",
        ):
            with self.subTest(text=text):
                self.assertEqual(extract_route(text), ({"origin": "MIA", "destination": "LAX"}, None))

    def test_ambiguous_or_unrecognized_endpoints_request_clarification(self):
        for text in (
            "目的地是迈阿密，目的地是洛杉矶",
            "目的地是迈阿密或洛杉矶",
            "迈阿密、洛杉矶",
            "从迈阿密到火星",
            "出发地是火星，目的地是洛杉矶",
            "从MIA到LAX，从LAX到SEA",
        ):
            with self.subTest(text=text):
                criteria, missing, _ = parse_preferences(text, {}, schedule=True)
                self.assertIn("route", missing)
                self.assertNotIn("origin", criteria)
                self.assertNotIn("destination", criteria)

    def test_prompted_bare_city_and_airport_fill_the_requested_endpoint(self):
        criteria, missing, _ = parse_preferences("查新行程，2024年5月16日两位旅客总预算250元", {}, schedule=True)
        self.assertEqual(missing, ["origin"])
        criteria, missing, _ = parse_preferences("费城", criteria, schedule=True)
        self.assertEqual((criteria["origin"], missing), ("PHL", ["destination"]))
        for reply in ("拉瓜迪亚", "LGA"):
            with self.subTest(reply=reply):
                result, missing, _ = parse_preferences(reply, criteria, schedule=True)
                self.assertEqual((result["destination"], result["max_total_cents"], missing), ("LGA", 25000, []))
                self.assertNotIn("pending_airport", result)

    def test_schedule_can_collect_origin_and_destination_separately(self):
        criteria, _, _ = parse_preferences("目的地是洛杉矶", {}, schedule=True)
        criteria, _, _ = parse_preferences("MIA", criteria, schedule=True)
        self.assertEqual((criteria["origin"], criteria["destination"]), ("MIA", "LAX"))
