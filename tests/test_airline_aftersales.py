"""Exercise the opt-in cancellation paths over the real local API and host."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
from pathlib import Path
import re
import sys
import tempfile
from threading import Barrier
import unittest
from uuid import uuid4

from fastapi.testclient import TestClient

import test_airline_business as fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from airline_aftersales import ChineseAftersalesService
from airline_chinese_web import ChineseAgentStore, ChineseBusinessController, chinese_app
from support_workbench.airline.candidate_policy import CandidatePolicyIndex
from support_workbench.airline.contracts import Actor, AirlineError
from support_workbench.airline.repository import SQLiteRepository


ORDER = "00GMVN"
ORIGINAL_FLIGHT = "HAT204@2024-05-21"
TARGET_FLIGHT = "HAT204@2024-05-16"
ORIGINAL_CARD = "gift_card_7654035"
REQUEST = {"target_date": "2024-05-16", "flight_number": "HAT204", "cabin": "business"}
DEMO_PORT = 18246
DEMO_ORIGIN = f"http://127.0.0.1:{DEMO_PORT}"


class AftersalesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.AirlineBusinessAcceptance.setUpClass()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.repo = SQLiteRepository(root / "booking.sqlite3")
        self.service = ChineseAftersalesService(self.repo, "aftersales-test", "2024-05-30")
        self.source = fixture.AirlineBusinessAcceptance
        self.service.seed_snapshot(deepcopy(self.source.source_subset), self.source.policy, self.source.actors)
        self.controller = ChineseBusinessController(
            self.service, ChineseAgentStore(root / "agent.sqlite3"),
            CandidatePolicyIndex.load(profile="bilingual_glossary_v0"),
        )
        self.addCleanup(self.controller.close, wait=True)
        self.tokens = {hashlib.sha256(name.encode()).hexdigest(): name for name in self.source.actors}
        self.refund = Actor("refund")
        self.operator = Actor("operator")
        self.owner_id = self.source.actors["refund"]["owner_id"]

    def client(self):
        return TestClient(chinese_app(self.service, self.tokens, self.controller, cancellation=True))

    def demo_client(self, peer="127.0.0.1"):
        accounts = {
            "traveler": {"actor_id": "refund"},
            "operator": {"actor_id": "operator"},
        }
        app = chinese_app(self.service, self.tokens, self.controller, cancellation=True,
                          demo_identity=(DEMO_PORT, accounts))
        return TestClient(app, base_url=DEMO_ORIGIN, client=(peer, 50000))

    @staticmethod
    def auth(name):
        return {"Authorization": "Bearer " + name}

    def protected_state(self):
        with self.repo.transaction(self.service.workspace) as tx:
            return {
                "reservation": tx.get("reservation", ORDER),
                "old": tx.get("flight", ORIGINAL_FLIGHT),
                "new": tx.get("flight", TARGET_FLIGHT),
                "payment": tx.get("profile", self.owner_id),
                "receipt": tx.list("receipt"),
                "ledger": tx.list("ledger"),
            }

    def test_demo_identity_uses_the_selected_actor_and_existing_permissions(self):
        with self.demo_client() as client:
            page = client.get("/").text
            self.assertNotIn('id="token"', page)
            picker = page.split('id="demoAccount"', 1)[1].split("</select>", 1)[0]
            choices = re.findall(r'<option value="([^"]+)"[^>]*>([^<]+)</option>', picker)
            self.assertEqual(choices, [("traveler", "旅客"), ("operator", "管理人员")])
            self.assertEqual(client.get("/session").status_code, 401)
            self.assertEqual(client.get("/session", headers=self.auth("charge")).json()["user_id"], "charge")
            issued = {}
            for alias, actor, role in (
                ("traveler", "refund", "traveler"),
                ("operator", "operator", "operator"),
            ):
                with self.subTest(account=alias):
                    result = client.post("/demo-session", headers={"Origin": DEMO_ORIGIN}, json={"account": alias})
                    self.assertEqual(result.status_code, 200)
                    self.assertEqual(result.headers["Cache-Control"], "no-store")
                    auth = self.auth(result.json()["token"])
                    issued[alias] = auth
                    session = client.get("/session", headers=auth)
                    self.assertEqual((session.json()["user_id"], session.json()["role"]), (actor, role))

            traveler = issued["traveler"]
            operator = issued["operator"]
            reservation_path = f"/reservations/{ORDER}"
            comparison_path = reservation_path + "/aftersales-comparison"
            self.assertEqual(client.get(reservation_path, headers=traveler).status_code, 200)
            self.assertEqual(client.get("/reservations/0BMOWC", headers=traveler).status_code, 403)
            self.assertEqual(client.get(comparison_path, headers=traveler).status_code, 200)
            self.assertEqual(client.get(reservation_path, headers=operator).status_code, 200)
            self.assertEqual(client.get(comparison_path, headers=operator).status_code, 403)

    def test_demo_identity_requires_loopback_same_origin_and_valid_account(self):
        payload = {"account": "operator"}
        with self.demo_client() as client:
            for headers in (
                {},
                {"Origin": "http://other.example"},
                {"Host": "127.0.0.1:18249", "Origin": "http://127.0.0.1:18249"},
            ):
                with self.subTest(headers=headers):
                    response = client.post("/demo-session", json=payload, headers=headers)
                    self.assertEqual(response.status_code, 403)
                    self.assertNotIn("token", response.json())
            unsupported = ("traveler-charge", "traveler-refund", "traveler-basic", "viewer", "unknown")
            for invalid in (*({"account": alias} for alias in unsupported), {**payload, "role": "traveler"}, {}):
                with self.subTest(payload=invalid):
                    response = client.post("/demo-session", json=invalid, headers={"Origin": DEMO_ORIGIN})
                    self.assertEqual(response.status_code, 422)
                    self.assertNotIn("token", response.json())
        with self.demo_client(peer="192.0.2.1") as client:
            response = client.post("/demo-session", json=payload, headers={"Origin": DEMO_ORIGIN})
            self.assertEqual(response.status_code, 403)
        with self.client() as client:
            self.assertIn('id="token"', client.get("/").text)
            self.assertEqual(client.post("/demo-session", json=payload).status_code, 404)

    def test_comparison_and_replay_are_scoped_to_the_intended_order_version(self):
        base = f"/reservations/{ORDER}"
        before = self.protected_state()
        with self.client() as client:
            self.assertTrue(client.get("/agent-capabilities").json()["cancellation_comparison"])
            missing = client.get(base + "/aftersales-comparison", headers=self.auth("refund")).json()
            self.assertEqual(missing["cancellation"]["missing"], ["reason"])
            response = client.get(base + "/aftersales-comparison", headers=self.auth("refund"),
                                  params={**REQUEST, "reason": "change_of_plan"})
            self.assertEqual(response.status_code, 200, response.json())
            data = response.json()
            self.assertEqual(data["change"]["delta_cents"], -64300)
            self.assertEqual(data["cancellation"]["refund_cents"], 90000)
            self.assertEqual(data["cancellation"]["payment_id"], ORIGINAL_CARD)
            self.assertEqual(self.protected_state(), before)
            with self.repo.transaction(self.service.workspace) as tx:
                self.assertEqual(tx.list("request"), [])
                self.assertEqual(tx.list("quote"), [])
            self.assertEqual(client.get(base + "/aftersales-comparison",
                                        headers=self.auth("charge")).status_code, 403)
            needs_review = client.get(base + "/aftersales-comparison", headers=self.auth("refund"),
                                      params={**REQUEST, "reason": "airline_cancelled"}).json()
            self.assertEqual(needs_review["cancellation"]["status"], "needs_review")
            payload = {"reason": "change_of_plan", "reservation_version": data["reservation_version"],
                       "selection_key": str(uuid4())}
            path = base + "/cancellation-selection"
            prepared = client.post(path, json=payload, headers=self.auth("refund"))
            self.assertEqual(prepared.status_code, 200, prepared.json())
            self.assertEqual(client.post(path, json=payload, headers=self.auth("refund")).json(), prepared.json())
            self.assertEqual(client.post(path, json={**payload, "reason": "other"},
                                         headers=self.auth("refund")).status_code, 409)
            self.assertEqual(client.post(path, json=payload, headers=self.auth("charge")).status_code, 403)
            quote = prepared.json()["quote"]
            request_path = f"/requests/{quote['request_id']}"
            for endpoint, body in (
                ("supplements", {"revision": 1, "text": "改为经济舱"}),
                ("quotes", {"revision": 1, "target_flight_number": REQUEST["flight_number"],
                            "target_date": REQUEST["target_date"], "cabin": REQUEST["cabin"],
                            "payment_id": ORIGINAL_CARD}),
                ("agent-runs", {"revision": 1, "start_key": "wrong-operation"}),
            ):
                result = client.post(f"{request_path}/{endpoint}", json=body, headers=self.auth("refund"))
                self.assertEqual(result.status_code, 409, result.json())
                self.assertEqual(result.json()["detail"], "cancellation_request_not_changeable")
            self.assertEqual(client.post(path, json=payload, headers=self.auth("refund")).json(), prepared.json())

            route = f"/quotes/{quote['quote_id']}"
            body = {"digest": quote["digest"], "idempotency_key": str(uuid4())}
            self.assertEqual(client.post(route + "/submit", json=body,
                                         headers=self.auth("operator")).json()["detail"], "confirmation_required")
            self.assertEqual(client.post(route + "/confirm", json={"digest": quote["digest"]},
                                         headers=self.auth("operator")).status_code, 403)
            self.assertEqual(self.protected_state(), before)
            self.assertEqual(client.post(route + "/confirm", json={"digest": quote["digest"]},
                                         headers=self.auth("refund")).status_code, 200)
            self.assertEqual(client.post(route + "/submit", json=body,
                                         headers=self.auth("refund")).status_code, 403)
            self.assertEqual(self.protected_state(), before)

    def change_quote(self):
        request = self.service.create_request(self.refund, ORDER)
        return self.service.quote_change(
            self.refund, request["request_id"], 1,
            REQUEST["flight_number"], REQUEST["target_date"], REQUEST["cabin"], "credit_card_3029145",
        )

    def test_aftersales_cases_follow_current_request_confirmation_and_receipt(self):
        version = self.protected_state()["reservation"]["version"]
        prepared = self.service.prepare_cancellation(self.refund, ORDER, "change_of_plan", version, "choose")
        quote = prepared["quote"]
        path = "/aftersales-cases"
        with self.client() as client:
            self.assertTrue(client.get("/agent-capabilities").json()["aftersales_cases"])
            self.assertEqual(client.get(path).status_code, 401)
            self.assertEqual(client.get(path, headers=self.auth("viewer")).status_code, 403)
            self.assertEqual(client.get(path, headers=self.auth("charge")).json()["items"], [])
            self.assertEqual(client.get(path, headers=self.auth("operator")).json()["items"], [])
            pending, = client.get(path, headers=self.auth("refund")).json()["items"]
            self.assertEqual(pending, {
                "request_id": quote["request_id"], "reservation_id": ORDER,
                "quote_id": quote["quote_id"], "operation": "cancellation", "status": "awaiting_confirmation",
                "origin": quote["proposal"]["old_flight"]["origin"],
                "destination": quote["proposal"]["old_flight"]["destination"],
            })

            self.service.confirm(self.refund, quote["quote_id"], quote["digest"])
            confirmed = {**pending, "status": "consented"}
            self.assertEqual(client.get(path, headers=self.auth("operator")).json()["items"], [confirmed])
            self.assertEqual(client.get(path, headers=self.auth("refund")).json()["items"], [confirmed])

            receipt = self.service.submit(self.operator, quote["quote_id"], quote["digest"], "submit-case")
            self.assertEqual(client.get(path, headers=self.auth("operator")).json()["items"], [])
            self.assertEqual(client.get(path, headers=self.auth("refund")).json()["items"],
                             [{**pending, "status": "committed"}])
            receipt_path = f"/quotes/{quote['quote_id']}/receipt"
            self.assertEqual(client.get(receipt_path, headers=self.auth("refund")).json()["receipt"], receipt)

    def test_aftersales_operator_list_excludes_replaced_and_revoked_confirmations(self):
        quote = self.change_quote()
        self.service.confirm(self.refund, quote["quote_id"], quote["digest"])
        with self.client() as client:
            path = "/aftersales-cases"
            self.assertEqual(len(client.get(path, headers=self.auth("operator")).json()["items"]), 1)
            with self.repo.transaction(self.service.workspace, write=True) as tx:
                tx.put_member(self.refund.user_id, "traveler", self.owner_id, active=False)
            self.assertEqual(client.get(path, headers=self.auth("operator")).json()["items"], [])
            with self.repo.transaction(self.service.workspace, write=True) as tx:
                tx.put_member(self.refund.user_id, "traveler", self.owner_id)
            self.service.supplement(self.refund, quote["request_id"], 1, "重新考虑日期")
            self.assertEqual(client.get(path, headers=self.auth("operator")).json()["items"], [])
            reopened, = client.get(path, headers=self.auth("refund")).json()["items"]
            self.assertEqual((reopened["status"], reopened["quote_id"]), ("open", None))

    def test_aftersales_case_pages_return_each_owned_request_once(self):
        requests = {self.service.create_request(self.refund, ORDER)["request_id"] for _ in range(21)}
        self.service.create_request(Actor("charge"), "0BMOWC")
        with self.client() as client:
            path = "/aftersales-cases"
            auth = self.auth("refund")
            first = client.get(path, headers=auth).json()
            self.assertEqual(len(first["items"]), 20)
            self.assertEqual(first["next_after_id"], first["items"][-1]["request_id"])
            second = client.get(path, headers=auth, params={"after_id": first["next_after_id"]}).json()
            self.assertEqual(len(second["items"]), 1)
            self.assertIsNone(second["next_after_id"])
            observed = {item["request_id"] for page in (first, second) for item in page["items"]}
            self.assertEqual(observed, requests)
            self.assertEqual(client.get(path, headers=auth, params={"after_id": "invalid"}).status_code, 422)

    def test_committed_change_invalidates_existing_cancellation_selection(self):
        version = self.protected_state()["reservation"]["version"]
        selection = (self.refund, ORDER, "change_of_plan", version, "select-cancel")
        proposed = self.service.prepare_cancellation(*selection)
        change = self.change_quote()
        self.service.confirm(self.refund, change["quote_id"], change["digest"])
        self.service.submit(self.operator, change["quote_id"], change["digest"], "commit-change")

        replay = self.service.prepare_cancellation(*selection)
        self.assertEqual(replay["request"], proposed["request"])
        self.assertEqual(replay["quote"], {**proposed["quote"], "status": "superseded"})
        quote_id = replay["quote"]["quote_id"]
        self.assertEqual(self.service.get_quote(self.refund, quote_id), replay["quote"])
        with self.assertRaisesRegex(AirlineError, "stale_quote"):
            self.service.confirm(self.refund, quote_id, replay["quote"]["digest"])
        with self.assertRaisesRegex(AirlineError, "stale_quote"):
            self.service.prepare_cancellation(*selection[:-1], "new-selection")

    def test_cancellation_rolls_back_order_inventory_balance_and_ledger(self):
        before = self.protected_state()
        quote = self.service.prepare_cancellation(
            self.refund, ORDER, "change_of_plan", before["reservation"]["version"], "select-cancel"
        )["quote"]
        self.service.confirm(self.refund, quote["quote_id"], quote["digest"])

        def fail_before_commit(stage):
            if stage == "before_commit":
                raise RuntimeError("simulated_interruption")

        self.service.fault_hook = fail_before_commit
        with self.assertRaisesRegex(RuntimeError, "simulated_interruption"):
            self.service.submit(self.operator, quote["quote_id"], quote["digest"], "retry-cancel")
        self.assertEqual(self.protected_state(), before)
        self.assertEqual(self.service.get_quote(self.refund, quote["quote_id"])["status"], "consented")
        self.assertEqual(self.service.receipt_for_quote(self.refund, quote["quote_id"])["status"], "pending")

        self.service.fault_hook = None
        receipt = self.service.submit(self.operator, quote["quote_id"], quote["digest"], "retry-cancel")
        self.assertFalse(receipt["replayed"])
        self.assertEqual(len(self.protected_state()["ledger"]), 1)

    def test_confirmed_change_and_cancellation_can_commit_only_one_result(self):
        baseline = self.protected_state()
        cancellation = self.service.prepare_cancellation(
            self.refund, ORDER, "change_of_plan", baseline["reservation"]["version"], "select-cancel"
        )["quote"]
        change = self.change_quote()
        for quote in (cancellation, change):
            self.service.confirm(self.refund, quote["quote_id"], quote["digest"])
        barrier = Barrier(2, timeout=5)

        def submit(entry):
            index, quote = entry
            key = f"competing-{index}"
            barrier.wait()
            try:
                return key, quote, self.service.submit(self.operator, quote["quote_id"], quote["digest"], key)
            except AirlineError as error:
                return key, quote, error

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(submit, enumerate((cancellation, change))))
        successful = [(key, quote, result) for key, quote, result in outcomes if isinstance(result, dict)]
        self.assertEqual(len(successful), 1)
        loser = next(result for _, _, result in outcomes if isinstance(result, AirlineError))
        self.assertEqual(loser.code, "stale_quote")
        key, quote, receipt = successful[0]
        new_state = self.protected_state()
        self.assertEqual(len(new_state["ledger"]), 1)
        self.assertEqual(len(new_state["receipt"]), 1)
        self.assertEqual(new_state["reservation"]["version"], baseline["reservation"]["version"] + 1)
        self.assertEqual(new_state["old"]["data"]["available_seats"]["business"],
                         baseline["old"]["data"]["available_seats"]["business"] + 1)
        if quote["quote_id"] == cancellation["quote_id"]:
            self.assertEqual(new_state["reservation"]["data"]["status"], "cancelled")
            self.assertEqual(new_state["new"], baseline["new"])
            new_card = new_state["payment"]["data"]["payment_methods"][ORIGINAL_CARD]
            old_card = baseline["payment"]["data"]["payment_methods"][ORIGINAL_CARD]
            self.assertEqual(new_card["amount"], old_card["amount"] + 900)
        else:
            self.assertEqual(new_state["reservation"]["data"]["flights"][0]["date"], REQUEST["target_date"])
            self.assertEqual(new_state["new"]["data"]["available_seats"]["business"],
                             baseline["new"]["data"]["available_seats"]["business"] - 1)
            self.assertEqual(new_state["payment"], baseline["payment"])
        self.assertEqual(receipt["signed_delta_cents"], quote["proposal"]["delta_cents"])
        self.assertEqual(self.service.receipt_for_quote(self.refund, quote["quote_id"])["receipt"], receipt)
        retry = self.service.submit(self.operator, quote["quote_id"], quote["digest"], key)
        self.assertEqual(retry, {**receipt, "replayed": True})
        self.assertEqual(self.protected_state(), new_state)
