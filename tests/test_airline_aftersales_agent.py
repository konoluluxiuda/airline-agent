"""Check feedback-driven aftersales consultation at the authenticated HTTP boundary."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
from pathlib import Path
import sys
import tempfile
from threading import Event
import unittest
from uuid import uuid4

from fastapi.testclient import TestClient

import test_airline_business as fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from airline_aftersales import ChineseAftersalesService
from airline_aftersales_agent import AftersalesAgent, initialize_aftersales_runs
from airline_chinese_web import ChineseAgentStore, ChineseBusinessController, chinese_app
from support_workbench.airline.aftersales_model import AftersalesFixture
from support_workbench.airline.candidate_policy import CandidatePolicyIndex
from support_workbench.airline.manual_review_store import initialize_review_tasks
from support_workbench.airline.repository import SQLiteRepository


ORDER = "00GMVN"
RUNS = f"/reservations/{ORDER}/aftersales-runs"
TARGET = {"target_date": "2024-05-16", "flight_number": "HAT204", "cabin": "business"}
VOLUNTARY = {**TARGET, "reason": "change_of_plan"}
TOOLS = {"preview_change", "check_cancellation", "find_alternatives", "read_cancellation_policy"}


class AirlineAftersalesAgentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.AirlineBusinessAcceptance.setUpClass()
        cls.source = fixture.AirlineBusinessAcceptance
        cls.index = CandidatePolicyIndex.load(profile="bilingual_glossary_v0")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.workspace = "aftersales-agent-test"
        self.repository = SQLiteRepository(self.root / "booking.sqlite3")
        service = self.make_service(self.repository)
        service.seed_snapshot(deepcopy(self.source.source_subset), self.source.policy, self.source.actors)
        initialize_review_tasks(self.repository, self.workspace)
        initialize_aftersales_runs(self.repository, self.workspace)
        self.tokens = {hashlib.sha256(actor.encode()).hexdigest(): actor for actor in self.source.actors}

    def make_service(self, repository):
        return ChineseAftersalesService(repository, self.workspace, "2024-05-30")

    def client(self, repository=None, *, enabled=True, model_factory=AftersalesFixture):
        service = self.make_service(repository or self.repository)
        controller = ChineseBusinessController(service, ChineseAgentStore(self.root / "agent.sqlite3"), self.index)
        self.addCleanup(controller.close, wait=True)
        return TestClient(chinese_app(
            service, self.tokens, controller, cancellation=True, manual_review=True,
            aftersales_agent=AftersalesAgent(service, model_factory=model_factory) if enabled else None,
        ))

    @staticmethod
    def auth(actor="refund"):
        return {"Authorization": f"Bearer {actor}"}

    def checked(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def start_run(self, client, fields, *, turn_key=None):
        return self.checked(client.post(RUNS, headers=self.auth(),
                                        json={"turn_key": turn_key or str(uuid4()), **fields}))

    def booking_state(self):
        kinds = ("reservation", "flight", "profile", "request", "quote", "confirmation", "ledger", "receipt")
        with self.repository.transaction(self.workspace) as tx:
            return {kind: tx.list(kind) for kind in kinds}

    def assert_followed_feedback(self, run, *, required=()):
        steps = run["trace"]
        called = [entry["tool"] for entry in steps]
        self.assertEqual(set(called) - TOOLS, set())
        self.assertTrue(set(required).issubset(called), called)
        self.assertEqual(run["counters"]["tool_calls"], len(called))
        self.assertEqual(run["counters"]["model_calls"], len(called) + 1)
        self.assertEqual([step["model_step"] for step in steps], list(range(1, len(steps) + 1)))
        return called

    def test_two_prices_and_competing_review_branch_are_read_only(self):
        before = self.booking_state()
        with self.client() as client:
            available = self.start_run(client, VOLUNTARY)
            routes = self.assert_followed_feedback(available, required={"preview_change", "check_cancellation"})
            self.assertNotIn("find_alternatives", routes)
            self.assertNotIn("read_cancellation_policy", routes)
            compare = available["comparison"]
            self.assertEqual(compare["change"]["delta_cents"], -64300)
            self.assertEqual(compare["cancellation"]["refund_cents"], 90000)
            self.assertEqual(compare["cancellation"]["payment_id"], "gift_card_7654035")
            self.assertEqual(available["action"]["type"], "answer")

            review = self.start_run(client, {**VOLUNTARY, "reason": "airline_cancelled"})
            self.assertEqual(review["comparison"]["cancellation"]["status"], "needs_review")
            self.assertIn("- The flight is cancelled by airline", {
                reference["text"] for reference in review["comparison"]["cancellation"]["evidence"]
            })
            routes = self.assert_followed_feedback(
                review, required={"preview_change", "check_cancellation", "read_cancellation_policy"},
            )
            self.assertGreater(routes.index("read_cancellation_policy"), routes.index("check_cancellation"))
            self.assertEqual(self.checked(client.get("/review-tasks", headers=self.auth()))["items"], [])
        self.assertEqual(self.booking_state(), before)

    def test_missing_fields_and_unavailable_target_take_different_paths(self):
        seen_by_adapter = []

        class ObservedFixture(AftersalesFixture):
            def __call__(self, messages, definitions):
                action = super().__call__(messages, definitions)
                seen_by_adapter.append((deepcopy(messages[-1]), deepcopy(action)))
                return action

        with self.client(model_factory=ObservedFixture) as client:
            missing = self.start_run(client, {"flight_number": TARGET["flight_number"], "cabin": "business"})
            self.assert_followed_feedback(missing)
            self.assertEqual(missing["action"]["type"], "needs_info")
            self.assertIn("target_date", missing["comparison"]["change"]["missing"])
            self.assertIn("reason", missing["comparison"]["cancellation"]["missing"])

            absent = self.start_run(client, {**VOLUNTARY, "flight_number": "HAT999"})
            self.assertEqual(absent["comparison"]["change"]["code"], "flight_unavailable")
            routes = self.assert_followed_feedback(absent, required={"preview_change", "find_alternatives"})
            self.assertGreater(routes.index("find_alternatives"), routes.index("preview_change"))
            self.assertTrue(any(item["flight_number"] == "HAT204" for item in absent["alternatives"]))
            feedback, action = next((feedback, action) for feedback, action in seen_by_adapter
                                    if action.get("name") == "find_alternatives")
            self.assertEqual((feedback["role"], feedback["name"]), ("tool", "preview_change"))
            self.assertEqual(feedback["content"]["code"], "flight_unavailable")
            self.assertEqual(action["arguments"]["target_date"], TARGET["target_date"])

    def test_combined_exception_uses_full_budget_and_fences_stale_alternatives(self):
        turn_key = str(uuid4())
        fields = {**VOLUNTARY, "flight_number": "HAT999", "reason": "airline_cancelled"}
        with self.client() as client:
            normal_key = str(uuid4())
            normal = self.start_run(client, VOLUNTARY, turn_key=normal_key)
            self.assertEqual(normal["comparison"]["change"]["status"], "available")
            self.assertNotIn("find_alternatives", self.assert_followed_feedback(normal))
            result = self.start_run(client, fields, turn_key=turn_key)
            self.assertEqual(self.assert_followed_feedback(result, required=TOOLS), [
                "check_cancellation", "read_cancellation_policy", "preview_change", "find_alternatives",
            ])
            self.assertEqual(result["counters"], {"model_calls": 5, "tool_calls": 4})
            self.assertEqual(len(result["alternatives"]), 1)
            self.assertEqual(result["alternatives"][0]["flight_number"], TARGET["flight_number"])
            flight_id = f"{TARGET['flight_number']}@{TARGET['target_date']}"
            with self.repository.transaction(self.workspace, write=True) as tx:
                flight = tx.get("flight", flight_id)
                changed = deepcopy(flight["data"])
                changed["available_seats"]["business"] = 0
                tx.update("flight", flight_id, changed, flight["version"])
            path = f"/aftersales-runs/{turn_key}"
            stale_read = self.checked(client.get(path, headers=self.auth()), 409)
            stale_replay = self.checked(client.post(RUNS, headers=self.auth(),
                                                   json={"turn_key": turn_key, **fields}), 409)
            self.assertEqual(stale_read["detail"], "stale_state")
            self.assertEqual(stale_replay["detail"], "stale_state")
            self.assertEqual(self.checked(client.get(f"/aftersales-runs/{normal_key}",
                                                     headers=self.auth()), 409)["detail"], "stale_state")
            changed_target = self.start_run(client, VOLUNTARY)
            self.assertEqual(changed_target["comparison"]["change"]["code"], "insufficient_seats")
            self.assertIn("find_alternatives", self.assert_followed_feedback(changed_target))
            self.assertEqual(changed_target["alternatives"], [])
            fresh = self.start_run(client, fields)
            self.assertEqual(fresh["alternatives"], [])
            self.assertEqual(fresh["trace"][-1]["status"], "empty")

    def test_retry_recovers_same_run_and_other_roles_cannot_read_it(self):
        entered = Event()
        release = Event()

        class BlockingFixture(AftersalesFixture):
            def __call__(self, messages, definitions):
                entered.set()
                if not release.wait(10):
                    raise TimeoutError("test held the comparison too long")
                return super().__call__(messages, definitions)

        turn_key = str(uuid4())
        payload = {"turn_key": turn_key, **VOLUNTARY}
        with self.client(model_factory=BlockingFixture) as client:
            self.checked(client.post(RUNS, json=payload), 401)
            for actor in ("charge", "operator", "viewer"):
                self.checked(client.post(RUNS, headers=self.auth(actor), json=payload), 403)
            self.checked(client.post(RUNS, headers=self.auth(), json={**payload, "tool": "submit"}), 422)

            def submit():
                return client.post(RUNS, headers=self.auth(), json=payload)

            path = f"/aftersales-runs/{turn_key}"
            with ThreadPoolExecutor(max_workers=1) as pool:
                active = pool.submit(submit)
                try:
                    self.assertTrue(entered.wait(5))
                    duplicate = self.checked(submit(), 409)
                    self.assertEqual(duplicate["detail"], "aftersales_run_in_progress")
                    reading = self.checked(client.get(path, headers=self.auth()), 409)
                    self.assertEqual(reading["detail"], "aftersales_run_in_progress")
                finally:
                    release.set()
                first = self.checked(active.result())

            self.assertEqual(first["run_id"], turn_key)
            self.assertEqual(self.checked(submit()), first)
            for actor in ("charge", "operator", "viewer"):
                self.checked(client.get(path, headers=self.auth(actor)), 403)
            conflict = self.checked(client.post(RUNS, headers=self.auth(),
                                               json={**payload, "reason": "other"}), 409)
            self.assertEqual(conflict["detail"], "idempotency_conflict")

        repository = SQLiteRepository(self.root / "booking.sqlite3")
        repository.initialize()
        with self.client(repository) as restarted:
            self.assertEqual(self.checked(restarted.get(path, headers=self.auth())), first)
            self.assertEqual(self.start_run(restarted, VOLUNTARY, turn_key=turn_key), first)
            with repository.transaction(self.workspace, write=True) as tx:
                current = tx.get("reservation", ORDER)
                tx.update("reservation", ORDER, current["data"], current["version"])
            stale = self.checked(restarted.get(path, headers=self.auth()), 409)
            self.assertEqual(stale["detail"], "stale_state")

    def test_host_stops_mutating_tool_requested_by_model(self):
        class MutatingFixture:
            def __call__(self, messages, definitions):
                return {"type": "tool", "name": "submit", "arguments": {}}

        before = self.booking_state()
        with self.client(model_factory=MutatingFixture) as client:
            result = self.start_run(client, VOLUNTARY)
            self.assertEqual(result["state"], "stopped")
            self.assertEqual(result["stop_reason"], "illegal_tool")
            self.assertIsNone(result["comparison"])
            self.assertEqual(result["counters"]["tool_calls"], 0)
            self.assertNotIn("submit", [step["tool"] for step in result["trace"]])
        self.assertEqual(self.booking_state(), before)

    def test_host_rejects_model_inventing_structured_travel_inputs(self):
        class InventedTargetFixture(AftersalesFixture):
            def __call__(self, messages, definitions):
                action = super().__call__(messages, definitions)
                if action.get("name") == "preview_change":
                    action["arguments"]["flight_number"] = "HAT999"
                return action

        with self.client(model_factory=InventedTargetFixture) as client:
            result = self.start_run(client, VOLUNTARY)
            self.assertEqual(result["state"], "stopped")
            self.assertEqual(result["stop_reason"], "aftersales_invalid_tool_arguments")
            self.assertIsNone(result["comparison"])
            self.assertEqual([step["tool"] for step in result["trace"]], ["check_cancellation"])

    def test_routes_are_opt_in(self):
        with self.client(enabled=False) as client:
            self.checked(client.post(RUNS, headers=self.auth(), json={"turn_key": str(uuid4()), **VOLUNTARY}), 404)
