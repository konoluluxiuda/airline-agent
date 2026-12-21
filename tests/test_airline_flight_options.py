"""Order-scoped flight discovery with real benchmark fares and schedule times."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

from fastapi.testclient import TestClient

import test_airline_business as fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from airline_aftersales import ChineseAftersalesService
from airline_chinese_web import ChineseBusinessController, ChineseAgentStore, chinese_app
from support_workbench.airline.candidate_policy import CandidatePolicyIndex
from support_workbench.airline.contracts import Actor
from support_workbench.airline.repository import SQLiteRepository


ORDER = "0BMOWC"
DAY = "2024-05-16"


class FlightOptionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cases = fixture.AirlineBusinessAcceptance
        cases.setUpClass()
        cls.source = deepcopy(cases.source_subset)
        catalog = json.loads((fixture.SOURCE / "db.json").read_bytes())["flights"]
        cls.source["flights"].update({key: flight for key, flight in catalog.items()
                                     if (flight["origin"], flight["destination"]) == ("MIA", "LAX")})
        cls.actors = cases.actors
        cls.policy = cases.policy

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.repo = SQLiteRepository(root / "business.db")
        self.service = ChineseAftersalesService(self.repo, "option-test", "2024-05-30")
        self.service.seed_snapshot(self.source, self.policy, self.actors)
        controller = ChineseBusinessController(self.service, ChineseAgentStore(root / "agent.db"),
                                              CandidatePolicyIndex.load(profile="bilingual_glossary_v0"))
        self.addCleanup(controller.close, wait=True)
        tokens = {hashlib.sha256(name.encode()).hexdigest(): name for name in self.actors}
        self.client = TestClient(chinese_app(self.service, tokens, controller, cancellation=True))
        self.addCleanup(self.client.close)

    def search(self, *, actor="charge", order=ORDER, **filters):
        headers = {"Authorization": f"Bearer {actor}"} if actor else {}
        return self.client.get(f"/reservations/{order}/flight-options", headers=headers,
                               params={"target_date": DAY, **filters})

    def test_rank_after_filters_and_break_ties_deterministically(self):
        all_day = self.search().json()
        self.assertGreater(all_day["matched_count"], len(all_day["items"]))
        self.assertEqual(all_day["items"][0]["flight_number"], "HAT200")
        daytime = self.search(latest_departure="15:00", origin="MIA", destination="LAX", party_size=2).json()
        self.assertEqual((daytime["status"], daytime["party_size"], daytime["matched_count"]),
                         ("available", 2, 3))
        self.assertEqual([(r["flight_number"], r["departure_time"], r["total_fare_cents"], r["delta_cents"])
                          for r in daytime["items"]],
                         [("HAT019", "15:00", 29400, -2400), ("HAT232", "13:00", 34600, 2800),
                          ("HAT008", "11:00", 36000, 4200)])
        early = self.search(earliest_departure="09:00", latest_departure="15:00", sort_by="earliest").json()
        self.assertEqual([r["flight_number"] for r in early["items"]], ["HAT008", "HAT232", "HAT019"])
        one = self.search(earliest_departure="15:00", latest_departure="15:00").json()
        self.assertEqual([r["flight_number"] for r in one["items"]], ["HAT019"])

    def test_distinguishes_party_total_and_extra_and_reprices_live_availability(self):
        filters = {"latest_departure": "15:00"}
        self.assertEqual(self.search(**filters, max_extra_cents=0).json()["matched_count"], 1)
        self.assertEqual(self.search(**filters, max_extra_cents=2800).json()["matched_count"], 2)
        self.assertEqual(self.search(**filters, max_total_cents=29400).json()["matched_count"], 1)
        self.assertEqual(self.search(**filters, max_total_cents=29399).json()["status"], "empty")
        with self.repo.transaction(self.service.workspace, write=True) as tx:
            row = tx.get("flight", f"HAT019@{DAY}")
            row["data"]["available_seats"]["economy"] = 1
            tx.update("flight", row["id"], row["data"], row["version"])
        revised = self.search(**filters, max_extra_cents=2800).json()
        self.assertEqual([r["flight_number"] for r in revised["items"]], ["HAT232"])

    def test_order_ownership_policy_and_mismatching_user_constraints(self):
        for identity in (None, "wrong", "operator", "viewer"):
            with self.subTest(identity=identity):
                self.assertEqual(self.search(actor=identity).status_code, 401 if identity is None else 403)
        self.assertEqual(self.search(actor="basic", order="1KUOX2").json()["detail"], "policy_denied")
        for params, error in [({"origin": "SFO"}, "route_mismatch"),
                              ({"party_size": 1}, "party_size_mismatch"),
                              ({"earliest_departure": "17:00", "latest_departure": "15:00"}, "invalid_departure_window"),
                              ({"target_date": "2024-05-31"}, "outside_booking_window")]:
            with self.subTest(params=params):
                self.assertEqual(self.search(**params).json()["detail"], error)
        for params in [{"sort_by": "random"}, {"budget": 500}, {"latest_departure": "24:00"},
                       {"max_extra_cents": -1}, {"max_total_cents": 1.5}]:
            with self.subTest(params=params):
                self.assertEqual(self.search(**params).status_code, 422)

    def test_versions_cover_rejected_flights_and_read_does_not_create_records(self):
        with self.repo.transaction(self.service.workspace) as tx:
            member = self.service._member(tx, Actor("charge"), {"traveler"})
            reservation = self.service._reservation(tx, member, ORDER)
            result, deps = self.service._search_flight_options(tx, member, reservation, target_date=DAY,
                                                              latest_departure="15:00", max_extra_cents=0)
            dependencies = {(kind, key) for kind, key, _ in deps}
            self.assertEqual(result["items"][0]["flight_number"], "HAT019")
            self.assertTrue({("flight", f"{key}@{DAY}") for key in ("HAT019", "HAT189", "HAT200", "HAT008")} <= dependencies)
            self.assertIn(("reservation", ORDER), dependencies)
            self.assertIn(("policy", "active"), dependencies)
            self.assertNotIn(("flight", f"HAT204@{DAY}"), dependencies)
            self.assertTrue(all(tx.list(kind) == [] for kind in ("request", "quote", "confirmation", "receipt", "ledger")))
        overnight = self.search(earliest_departure="21:00").json()
        self.assertTrue(all(r["arrival_time"].endswith("+1") for r in overnight["items"]))
        for r in overnight["items"]:
            preview = self.service.preview_change(Actor("charge"), ORDER, DAY, r["flight_number"], r["cabin"])
            self.assertEqual(r["delta_cents"], preview["delta_cents"])

    def test_schedule_shopping_without_any_owned_order_includes_total_only(self):
        preferences = {"origin": "MIA", "destination": "LAX", "target_date": DAY, "party_size": 2,
                       "cabin": "economy", "latest_departure": "15:00", "max_total_cents": 35000}
        def search(actor="wrong", **overrides):
            return self.client.get("/flight-options", headers={"Authorization": f"Bearer {actor}"},
                                   params={**preferences, **overrides})
        result = search().json()
        self.assertEqual(result["mode"], "schedule")
        self.assertIsNone(result["reservation_id"])
        self.assertIsNone(result["reservation_version"])
        self.assertEqual([(r["flight_number"], r["total_fare_cents"], r["delta_cents"]) for r in result["items"]],
                         [("HAT019", 29400, None), ("HAT232", 34600, None)])
        self.assertEqual(search(max_total_cents=1).json()["status"], "empty")
        self.assertEqual(search(cabin="basic_economy").json()["status"], "available")
        self.assertEqual(search(max_extra_cents=3000).json()["detail"], "schedule_extra_budget_unsupported")
        self.assertEqual(search(destination="MIA").json()["detail"], "invalid_flight_route")
        self.assertEqual(search(actor="operator").status_code, 403)
        for key in ("origin", "destination", "target_date", "party_size", "cabin"):
            with self.subTest(missing=key):
                params = {name: value for name, value in preferences.items() if name != key}
                resp = self.client.get("/flight-options", params=params, headers={"Authorization": "Bearer wrong"})
                self.assertEqual(resp.status_code, 422)
        with self.repo.transaction(self.service.workspace) as tx:
            member = self.service._member(tx, Actor("wrong"), {"traveler"})
            projection, versions = self.service._search_schedule_options(tx, member, **preferences)
            self.assertEqual(projection, result)
            self.assertEqual({record[0] for record in versions}, {"flight"})
            self.assertTrue(all(tx.list(kind) == [] for kind in ("request", "quote", "confirmation", "receipt", "ledger")))
