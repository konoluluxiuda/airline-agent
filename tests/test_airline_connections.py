"""One-stop schedule uses the chronology, seats and fare on each leg's actual date."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

import test_airline_business as fixtures
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from airline_aftersales import ChineseAftersalesService
from airline_flight_preferences import parse_preferences
from support_workbench.airline.contracts import Actor, AirlineError
from support_workbench.airline.repository import SQLiteRepository


class ConnectionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.AirlineBusinessAcceptance.setUpClass()
        cases = fixtures.AirlineBusinessAcceptance
        cls.seed = deepcopy(cases.source_subset)
        catalog = json.loads((fixtures.SOURCE / "db.json").read_bytes())["flights"]
        cls.seed["flights"].update({key: catalog[key] for key in
                                    ("HAT200", "HAT090", "HAT103", "HAT102", "HAT284")})
        cls.policy, cls.actors = cases.policy, cases.actors

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.service = ChineseAftersalesService(SQLiteRepository(Path(temp.name) / "db"), "test", "2024-05-30")
        self.service.seed_snapshot(self.seed, self.policy, self.actors)

    def search(self, **overrides):
        fields = dict(origin="MIA", destination="ORD", cabin="economy", party_size=2,
                      target_date="2024-05-16", max_total_cents=45000, connection_mode="one_stop")
        return self.service.search_schedule_options(Actor("wrong"), **(fields | overrides))

    def test_overnight_uses_second_days_inventory_and_prices(self):
        result = self.search()
        self.assertIsNone(result["reservation_id"])
        self.assertEqual(result["price_basis"], "sum_of_two_simulated_legs")
        self.assertEqual(result["matched_count"], 1)
        item, = result["items"]
        self.assertEqual((item["flight_number"], item["transfer_airport"]), ("HAT200 → HAT090", "LAX"))
        self.assertEqual((item["layover_minutes"], item["elapsed_minutes"]), (180, 720))
        self.assertEqual([(leg["date"], leg["total_fare_cents"]) for leg in item["segments"]],
                         [("2024-05-16", 22200), ("2024-05-17", 22600)])
        self.assertEqual((item["arrival_date"], item["total_fare_cents"]), ("2024-05-17", 44800))
        self.assertIsNone(item["delta_cents"])
        for field in ({"max_total_cents":44799}, {"max_layover_minutes":179}, {"min_layover_minutes":181},
                      {"via_airport":"SEA"}, {"same_day_arrival":True},
                      {"party_size":3, "max_total_cents":None}):
            with self.subTest(field=field):
                self.assertEqual(self.search(**field)["items"], [])

    def test_cancelled_or_sold_out_second_leg_removes_option(self):
        repo = self.service.repository
        with repo.transaction("test", write=True) as tx:
            row = tx.get("flight", "HAT090@2024-05-17")
            flight = deepcopy(row["data"])
            flight["status"] = "cancelled"
            tx.update("flight", row["id"], flight, row["version"])
        self.assertEqual(self.search()["items"], [])
        with repo.transaction("test", write=True) as tx:
            row = tx.get("flight", "HAT090@2024-05-17")
            flight = deepcopy(row["data"])
            flight["status"] = "available"
            flight["available_seats"]["economy"] = 1
            tx.update("flight", row["id"], flight, row["version"])
        self.assertEqual(self.search()["items"], [])
        with repo.transaction("test") as tx:
            for kind in ("request", "quote", "receipt", "ledger"):
                self.assertEqual(tx.list(kind), [])

    def test_leg_one_arrives_next_day(self):
        result = self.search(origin="ATL", destination="PHX", via_airport="LAS", max_total_cents=50000)
        item = next(item for item in result["items"] if item["flight_number"] == "HAT102 → HAT284")
        self.assertEqual(item["segments"][0]["arrival_date"], "2024-05-17")
        self.assertEqual((item["layover_minutes"], item["arrival_date"]), (120, "2024-05-17"))

    def test_bounds_and_order_gate(self):
        for fields in ({"max_layover_minutes":58}, {"min_layover_minutes":300,"max_layover_minutes":100},
                       {"max_layover_minutes":800}, {"via_airport":"MIA"}, {"connection_mode":"direct","via_airport":"LAX"}):
            with self.subTest(fields=fields), self.assertRaises(AirlineError):
                self.search(**fields)
        self.assertEqual(self.search(min_layover_minutes=180, max_layover_minutes=180)["matched_count"], 1)

    def test_spoken_via_aliases_wait_bounds_and_revert_to_direct(self):
        text = "5月16日从迈阿密到芝加哥，两人经济舱，总票价最多450元，在洛杉矶转机，中转至少90分钟，最多等3小时。"
        window = {"min":"2024-05-15","max":"2024-05-30"}
        parse = lambda text, previous, **opts: parse_preferences(text, previous, date_window=window, **opts)
        criteria,missing,_ = parse(text, {}, schedule=True)
        self.assertEqual(missing, [])
        self.assertEqual((criteria["origin"], criteria["destination"], criteria["via_airport"]), ("MIA","ORD","LAX"))
        self.assertEqual((criteria["min_layover_minutes"], criteria["max_layover_minutes"]), (90,180))
        self.assertEqual(self.search(**criteria)["matched_count"],1)
        direct,missing,_ = parse("不要转机，只看直达", criteria, schedule=True)
        self.assertNotIn("via_airport",direct)
        self.assertNotIn("connection_mode",direct)
        self.assertEqual(missing, [])
        self.assertEqual(parse(text, {}, schedule=False)[1], ["connection_mode"])
        self.assertEqual(parse("LAX", {}, schedule=True)[1], ["route"])
        self.assertTrue(parse("我想看两次中转", criteria, schedule=True)[1])
        self.assertTrue(parse("经由东京中转", criteria, schedule=True)[1])
        negative, missing, _ = parse("不要在 LAX 转机", criteria, schedule=True)
        self.assertNotIn("via_airport", negative)
        self.assertTrue(missing)
        self.assertTrue(parse("这次必须行李直挂", criteria, schedule=True)[1])
        overnight, missing, _ = parse("不过夜，要求当天到达", criteria, schedule=True)
        self.assertEqual(missing, [])
        self.assertTrue(overnight["same_day_arrival"])
