"""Exercise the local review queue through the authenticated HTTP boundary."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
from pathlib import Path
import sys
import tempfile
from threading import Barrier
import unittest

from fastapi.testclient import TestClient

import test_airline_business as fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from airline_aftersales import ChineseAftersalesService
from airline_chinese_web import ChineseAgentStore, ChineseBusinessController, chinese_app
from support_workbench.airline.candidate_policy import CandidatePolicyIndex
from support_workbench.airline.manual_review_store import initialize_review_tasks
from support_workbench.airline.repository import SQLiteRepository


ORDER = "00GMVN"
OTHER_ORDER = "0BMOWC"
QUEUE = "/review-tasks"
REVIEW = {"reservation_version": 1, "reason": "airline_cancelled"}
TARGET = {"target_date": "2024-05-16", "flight_number": "HAT204", "cabin": "business"}
FINDING = "需要旅客提供航司取消通知，以便核对。"


class AirlineManualReviewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.AirlineBusinessAcceptance.setUpClass()
        cls.source = fixture.AirlineBusinessAcceptance
        cls.index = CandidatePolicyIndex.load(profile="bilingual_glossary_v0")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repository = SQLiteRepository(self.root / "booking.sqlite3")
        self.workspace = "airline-review-test"
        actors = {**self.source.actors, "second-operator": {"role": "operator", "owner_id": None}}
        self.tokens = {hashlib.sha256(name.encode()).hexdigest(): name for name in actors}
        self.service = self.make_service(self.repository)
        self.service.seed_snapshot(deepcopy(self.source.source_subset), self.source.policy, actors)
        initialize_review_tasks(self.repository, self.workspace)

    def make_service(self, repository):
        return ChineseAftersalesService(repository, self.workspace, "2024-05-30")

    def client(self, service=None, *, enabled=True):
        service = service or self.service
        controller = ChineseBusinessController(service, ChineseAgentStore(self.root / "agent.sqlite3"), self.index)
        self.addCleanup(controller.close, wait=True)
        return TestClient(chinese_app(
            service, self.tokens, controller, cancellation=True, manual_review=enabled,
        ))

    @staticmethod
    def auth(name):
        return {"Authorization": "Bearer " + name}

    def get(self, client, path, actor="refund", **kwargs):
        return client.get(path, headers=self.auth(actor), **kwargs)

    def post(self, client, path, body, actor="refund"):
        return client.post(path, headers=self.auth(actor), json=body)

    def case_path(self, order=ORDER):
        return f"/reservations/{order}/review-tasks"

    def checked(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def business_state(self):
        kinds = ("reservation", "flight", "profile", "request", "quote", "confirmation", "ledger", "receipt")
        with self.repository.transaction(self.workspace) as tx:
            return {kind: tx.list(kind) for kind in kinds}

    def test_notice_roundtrip_is_owned_versioned_and_cannot_authorize_refund(self):
        before = self.business_state()
        with self.client() as client:
            task = self.checked(self.post(client, self.case_path(), REVIEW))
            path = f"{QUEUE}/{task['task_id']}"
            claimed = self.checked(self.post(client, path + "/claim", {"version": task["version"]}, "operator"))
            ask = {"version": claimed["version"]}
            self.checked(self.post(client, path + "/request-notice", ask, "second-operator"), 403)
            pending = self.checked(self.post(client, path + "/request-notice", ask, "operator"))
            self.assertEqual(pending["status"], "awaiting_traveler")
            self.assertEqual(self.checked(self.post(client, path + "/request-notice", ask, "operator")), pending)
            reply = {"version": pending["version"], "notice_code": "SIM-AS123"}
            self.checked(self.post(client, path + "/supply-notice", reply, "charge"), 403)
            finding = {"version": pending["version"], "outcome": "needs_airline_confirmation", "summary": FINDING}
            self.checked(self.post(client, path + "/resolve", finding, "operator"), 409)
            returned = self.checked(self.post(client, path + "/supply-notice", reply))
            self.assertEqual(returned["status"], "claimed")
            self.assertEqual(returned["traveler_notices"][0]["notice_code"], reply["notice_code"])
            self.assertEqual(self.checked(self.post(client, path + "/supply-notice", reply)), returned)
            self.checked(self.post(client, path + "/supply-notice", {**reply, "notice_code": None}), 409)
            closed = self.checked(self.post(client, path + "/resolve", {**finding, "version": returned["version"]}, "operator"))
            self.assertEqual(self.checked(self.get(client, path))["status"], "resolved")
            self.assertEqual(closed["traveler_notices"], returned["traveler_notices"])
        self.assertEqual(before, self.business_state())

    def test_comparison_requires_explicit_handoff_and_scope_cannot_be_forged(self):
        before = self.business_state()
        with self.client() as client:
            self.assertIs(self.checked(client.get("/agent-capabilities"))["manual_review"], True)
            comparison = self.checked(self.get(client, f"/reservations/{ORDER}/aftersales-comparison",
                                               params={**TARGET, "reason": "airline_cancelled"}))
            self.assertEqual(comparison["cancellation"]["status"], "needs_review")
            self.assertEqual(self.checked(self.get(client, QUEUE, "operator"))["items"], [])
            self.checked(client.get(QUEUE), 401)
            self.checked(self.post(client, self.case_path(), REVIEW, "charge"), 403)
            self.checked(self.post(client, self.case_path(), REVIEW, "viewer"), 403)
            self.checked(self.post(client, self.case_path(), REVIEW, "operator"), 403)
            self.assertEqual(self.checked(
                self.post(client, self.case_path(), {**REVIEW, "reason": "change_of_plan"}), 409,
            )["detail"], "review_not_required")
            self.assertEqual(self.checked(self.get(client, QUEUE, "operator"))["items"], [])

            task = self.checked(self.post(client, self.case_path(), REVIEW))
            self.assertEqual(task["reservation_id"], ORDER)
            self.assertEqual(task["reservation_version"], comparison["reservation_version"])
            self.assertEqual(task["status"], "open")
            self.assertEqual(task["source"], "cancellation_review")
            self.assertEqual(task["review_code"], comparison["cancellation"]["code"])
            self.assertEqual(task["reason"], "airline_cancelled")
            self.assertEqual(task["evidence"]["cabin"], "business")
            self.assertEqual(task["evidence"]["segment_count"], 1)
            self.assertEqual(task["evidence"]["policy_sha256"], hashlib.sha256(self.source.policy.encode()).hexdigest())
            self.assertEqual(self.checked(self.post(client, self.case_path(), REVIEW)), task)
            path = f"{QUEUE}/{task['task_id']}"
            self.assertEqual(self.checked(self.get(client, path)), task)
            self.checked(self.get(client, path, "charge"), 403)
            self.checked(self.get(client, path, "viewer"), 403)
            self.checked(self.get(client, QUEUE, "viewer"), 403)

            other = self.checked(self.post(client, self.case_path(OTHER_ORDER), {"reservation_version": 1}, "charge"))
            self.assertEqual(other["source"], "traveler_requested")
            self.assertEqual(self.checked(self.get(client, QUEUE))["items"], [task])
            self.assertEqual(self.checked(self.get(client, QUEUE, "charge"))["items"], [other])
            operator_queue = self.checked(self.get(client, QUEUE, "operator"))
            self.assertEqual({entry["task_id"] for entry in operator_queue["items"]},
                             {task["task_id"], other["task_id"]})
            self.assertNotIn("gift_card_7654035", str(operator_queue))
            for entry in operator_queue["items"]:
                self.assertTrue({"owner_id", "owner_actor_id", "claimed_by", "payment_id"}.isdisjoint(entry))
        self.assertEqual(self.business_state(), before)

    def test_competing_claims_and_resolution_survive_reopening_storage(self):
        before = self.business_state()
        with self.client() as client:
            opened = self.checked(self.post(client, self.case_path(), REVIEW))
            path = f"{QUEUE}/{opened['task_id']}"
            claim = {"version": opened["version"]}
            self.checked(self.post(client, path + "/claim", claim), 403)
            resolve = {"version": opened["version"], "outcome": "needs_airline_confirmation", "summary": FINDING}
            self.checked(self.post(client, path + "/resolve", resolve), 403)
            self.assertEqual(self.checked(
                self.post(client, path + "/resolve", resolve, "operator"), 409,
            )["detail"], "review_not_claimed")

            simultaneous = Barrier(2, timeout=5)

            def claim_as(actor):
                simultaneous.wait()
                return actor, self.post(client, path + "/claim", claim, actor)

            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(claim_as, ("operator", "second-operator")))
            self.assertEqual(sorted(reply.status_code for _, reply in outcomes), [200, 409])
            winner, successful = next((actor, reply) for actor, reply in outcomes if reply.status_code == 200)
            loser, conflicting = next((actor, reply) for actor, reply in outcomes if reply.status_code == 409)
            self.assertEqual(conflicting.json()["detail"], "review_claimed_by_other")
            claimed = successful.json()
            self.assertEqual(claimed["status"], "claimed")
            self.assertEqual(claimed["version"], opened["version"] + 1)
            self.assertTrue(claimed["claimed_by_me"])
            self.assertEqual(self.checked(self.post(client, path + "/claim", claim, winner)), claimed)
            self.assertFalse(self.checked(self.get(client, path, loser))["claimed_by_me"])
            self.assertEqual(self.checked(self.post(client, path + "/resolve", resolve, winner), 409)["detail"],
                             "stale_state")
            resolve["version"] = claimed["version"]
            self.assertEqual(self.checked(self.post(client, path + "/resolve", resolve, loser), 409)["detail"],
                             "review_claimed_by_other")
            self.checked(self.post(client, path + "/resolve", {**resolve, "summary": " "}, winner), 422)
            self.checked(self.post(client, path + "/resolve", {**resolve, "outcome": "refunded"}, winner), 422)
            resolved = self.checked(self.post(client, path + "/resolve", resolve, winner))
            self.assertEqual((resolved["status"], resolved["version"]), ("resolved", claimed["version"] + 1))
            self.assertEqual((resolved["outcome"], resolved["summary"]), (resolve["outcome"], FINDING))
            self.assertEqual(self.checked(self.post(client, path + "/resolve", resolve, winner)), resolved)
            self.assertEqual(self.checked(self.post(
                client, path + "/resolve", {**resolve, "summary": "需要另外核对旅客提供的资料。"}, winner,
            ), 409)["detail"], "review_already_resolved")
            traveler_view = self.checked(self.get(client, path))
            self.assertEqual((traveler_view["status"], traveler_view["summary"]), ("resolved", FINDING))
            self.assertFalse(traveler_view["claimed_by_me"])
            self.assertEqual(self.checked(self.post(client, self.case_path(), REVIEW)), traveler_view)

        repository = SQLiteRepository(self.root / "booking.sqlite3")
        repository.initialize()
        reopened = self.make_service(repository)
        with self.client(reopened) as client:
            self.assertEqual(self.checked(self.get(client, path)), traveler_view)
            self.assertEqual(self.checked(self.get(client, QUEUE))["items"], [traveler_view])
            self.assertEqual(self.checked(self.post(client, self.case_path(), REVIEW)), traveler_view)
        with repository.transaction(self.workspace) as tx:
            events = [event for event in tx.events() if event["event"].startswith("review_task_")]
            self.assertCountEqual([event["event"] for event in events],
                                  ["review_task_created", "review_task_claimed", "review_task_resolved"])
            for event in events:
                self.assertEqual(event["data"]["task_id"], opened["task_id"])
                self.assertNotIn(FINDING, str(event))
        self.assertEqual(self.business_state(), before)

    def test_stale_order_version_rejects_new_case_with_no_implicit_write(self):
        with self.repository.transaction(self.workspace, write=True) as tx:
            current = tx.get("reservation", ORDER)
            tx.update("reservation", ORDER, current["data"], current["version"])
        before = self.business_state()
        with self.client() as client:
            stale = self.checked(self.post(client, self.case_path(), REVIEW), 409)
            self.assertEqual(stale["detail"], "stale_state")
            self.assertEqual(self.checked(self.get(client, QUEUE))["items"], [])
            first = self.checked(self.post(client, self.case_path(), {**REVIEW, "reservation_version": 2}))
            self.assertEqual(first["reservation_version"], 2)
        self.assertEqual(self.business_state(), before)

    def test_pagination_keeps_owner_scope_across_pages(self):
        expected = set()
        with self.client() as client:
            self.checked(self.post(client, self.case_path(OTHER_ORDER), {"reservation_version": 1}, "charge"))
            for version in range(1, 22):
                if version > 1:
                    with self.repository.transaction(self.workspace, write=True) as tx:
                        current = tx.get("reservation", ORDER)
                        tx.update("reservation", ORDER, current["data"], current["version"])
                task = self.checked(self.post(client, self.case_path(), {"reservation_version": version}))
                expected.add(task["task_id"])

            first = self.checked(self.get(client, QUEUE))
            self.assertTrue(first["next_after_id"])
            second = self.checked(self.get(client, QUEUE, params={"after_id": first["next_after_id"]}))
            self.assertIsNone(second["next_after_id"])
            ids = [entry["task_id"] for entry in first["items"] + second["items"]]
            self.assertEqual(len(ids), len(expected))
            self.assertEqual(set(ids), expected)

    def test_quote_receipt_review_is_authorized_idempotent_and_rechecks_after_commit(self):
        with self.client() as client:
            selection = {"reason": "change_of_plan", "reservation_version": 1, "selection_key": "receipt-review"}
            quote = self.checked(self.post(client, f"/reservations/{ORDER}/cancellation-selection", selection))["quote"]
            quote_path = f"/quotes/{quote['quote_id']}"
            path = quote_path + "/receipt-review"
            self.checked(client.post(path, json={}), 401)
            for unauthorized in ("charge", "viewer"):
                self.checked(self.post(client, path, {}, unauthorized), 403)
            self.checked(self.post(client, path, {"reservation_id": OTHER_ORDER}), 422)
            self.assertEqual(self.checked(self.post(client, path, {}, "operator"), 409)["detail"],
                             "confirmation_required")
            self.assertEqual(self.checked(self.get(client, QUEUE, "operator"))["items"], [])
            self.checked(self.post(client, quote_path + "/confirm", {"digest": quote["digest"]}))
            before = self.business_state()

            simultaneous = Barrier(2, timeout=5)

            def open_as(actor):
                simultaneous.wait()
                return self.post(client, path, {}, actor)

            with ThreadPoolExecutor(max_workers=2) as pool:
                traveler, operator = [self.checked(response) for response in pool.map(open_as, ("refund", "operator"))]
            self.assertEqual(traveler, operator)
            task = traveler["task"]
            self.assertEqual(traveler, {"status": "pending_review", "receipt": None, "task": task})
            self.assertEqual((task["quote_id"], task["quote_status"], task["source"], task["reservation_id"]),
                             (quote["quote_id"], "consented", "receipt_review", ORDER))
            self.assertEqual((task["quote_reservation_version"], task["reservation_version"]), (1, 1))
            self.assertEqual(self.checked(self.get(client, QUEUE))["items"], [task])
            self.checked(self.get(client, f"{QUEUE}/{task['task_id']}", "charge"), 403)
            self.assertEqual(self.business_state(), before)

            live_clock = self.service.clock
            try:
                self.service.clock = lambda: quote["expires_at"] + 1
                expired = self.checked(self.get(client, quote_path))
                self.assertEqual(expired["status"], "expired")
                self.assertIs(expired["traveler_confirmed"], True)
                self.assertEqual(self.checked(self.post(client, path, {})), traveler)
            finally:
                self.service.clock = live_clock

            submitted = self.checked(self.post(client, quote_path + "/submit",
                                               {"digest": quote["digest"], "idempotency_key": "late"}, "operator"))
            after = self.business_state()
            expected = {"status": "committed", "receipt": submitted, "task": None}
            self.assertEqual(self.checked(self.post(client, path, {}, "operator")), expected)
            self.assertEqual(self.checked(self.post(client, path, {})), expected)
            self.assertEqual(self.checked(self.get(client, QUEUE))["items"], [task])
            self.assertEqual(self.business_state(), after)
        with self.repository.transaction(self.workspace) as tx:
            created = [event["data"] for event in tx.events() if event["event"] == "review_task_created"]
            self.assertEqual(len(created), 1)
            self.assertEqual((created[0]["task_id"], created[0]["quote_id"]), (task["task_id"], quote["quote_id"]))

    def test_review_routes_are_opt_in(self):
        with self.client(enabled=False) as client:
            self.assertFalse(self.checked(client.get("/agent-capabilities")).get("manual_review"))
            self.checked(self.get(client, QUEUE), 404)
            self.checked(self.post(client, self.case_path(), REVIEW), 404)
            self.checked(self.post(client, f"/quotes/{'1' * 32}/receipt-review", {}), 404)
