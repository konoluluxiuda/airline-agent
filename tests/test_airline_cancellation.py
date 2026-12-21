"""Cancellation eligibility and transaction checks against an isolated fixture."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
from threading import Barrier
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from support_workbench.airline.cancellation import CancellationMixin
from support_workbench.airline.contracts import Actor, AirlineError
from support_workbench.airline.repository import SQLiteRepository
from support_workbench.airline.service import AirlineService


class CancellationService(CancellationMixin, AirlineService):
    pass


class AirlineCancellationTests(unittest.TestCase):
    ORDER = "00GMVN"
    CREDIT_ORDER = "1KUOX2"
    PAYMENT = "gift_card_7654035"
    FLIGHT = "HAT204@2024-05-21"
    REASON = "change_of_plan"

    @classmethod
    def setUpClass(cls):
        source = ROOT / "reference/data-first-audit-20261114/tau/data/tau2/domains/airline/db.json"
        data = json.loads(source.read_text())
        reservations = {key: data["reservations"][key] for key in (cls.ORDER, cls.CREDIT_ORDER)}
        users = {value["user_id"]: data["users"][value["user_id"]] for value in reservations.values()}
        flights = {key: data["flights"][key] for key in ("HAT204", "HAT036")}
        cls.fixture = {"reservations": reservations, "users": users, "flights": flights}
        cls.policy = (ROOT / "data/candidates/airline-business-v0/source/policy.md").read_text()
        cls.owner_id = reservations[cls.ORDER]["user_id"]
        cls.actors = {
            "traveler": {"role": "traveler", "owner_id": cls.owner_id},
            "other": {"role": "traveler", "owner_id": reservations[cls.CREDIT_ORDER]["user_id"]},
            "operator": {"role": "operator", "owner_id": None},
            "other-operator": {"role": "operator", "owner_id": None},
        }

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repository = SQLiteRepository(Path(temp.name) / "cancellation.sqlite3")
        self.now = 1_800_000_000
        self.service = CancellationService(self.repository, clock=lambda: self.now)
        self.service.seed_snapshot(deepcopy(self.fixture), self.policy, self.actors)
        self.traveler = Actor("traveler")
        self.other = Actor("other")
        self.operator = Actor("operator")

    def rejected(self, code, method, *args):
        with self.assertRaises(AirlineError) as error:
            method(*args)
        self.assertEqual(error.exception.code, code)

    def prepare(self, key="cancel-selection"):
        return self.service.prepare_cancellation(self.traveler, self.ORDER, self.REASON, 1, key)

    def confirm(self, quote, actor=None):
        return self.service.confirm(actor or self.traveler, quote["quote_id"], quote["digest"])

    def submit(self, quote, key="cancel-submit", actor=None):
        return self.service.submit(actor or self.operator, quote["quote_id"], quote["digest"], key)

    def snapshot(self):
        with self.repository.transaction(self.service.workspace) as tx:
            kinds = ("reservation", "flight", "profile", "request", "quote", "confirmation", "ledger", "receipt")
            return {**{kind: tx.list(kind) for kind in kinds}, "audit": tx.events()}

    def row(self, kind, key):
        with self.repository.transaction(self.service.workspace) as tx:
            return tx.get(kind, key)

    def set_credit_order_terms(self, **fields):
        with self.repository.transaction(self.service.workspace, write=True) as tx:
            row = tx.get("reservation", self.CREDIT_ORDER)
            tx.update("reservation", self.CREDIT_ORDER, {**row["data"], **fields}, row["version"])

    def test_preview_is_read_only_and_policy_evidence_matches_source(self):
        before = self.snapshot()
        result = self.service.preview_cancellation(self.traveler, self.ORDER, self.REASON)
        self.assertEqual((result["status"], result["reservation_version"], result["eligible_by"]),
                         ("available", 1, "business_class"))
        self.assertEqual((result["refund_cents"], result["delta_cents"], result["payment_id"]),
                         (90000, -90000, self.PAYMENT))
        for entry in result["evidence"]:
            self.assertEqual(self.policy[entry["char_start"]:entry["char_end"]], entry["text"])
        self.assertEqual(self.service.preview_cancellation(self.traveler, self.ORDER)["missing"], ["reason"])
        self.assertEqual(
            self.service.preview_cancellation(self.traveler, self.ORDER, "airline_cancelled")["status"],
            "needs_review",
        )
        self.assertEqual(self.snapshot(), before)

    def test_role_and_confirmation_boundaries_and_request_immutability(self):
        self.rejected("access_denied", self.service.preview_cancellation, self.other, self.ORDER, self.REASON)
        self.rejected("access_denied", self.service.prepare_cancellation,
                      self.operator, self.ORDER, self.REASON, 1, "bad-selection")
        prepared = self.prepare()
        request, quote = prepared["request"], prepared["quote"]
        self.assertEqual(request["operation"], "cancellation")
        self.assertEqual(self.prepare(), prepared)
        self.rejected("idempotency_conflict", self.service.prepare_cancellation,
                      self.traveler, self.ORDER, "other", 1, "cancel-selection")
        self.rejected("cancellation_request_not_changeable", self.service.supplement,
                      self.traveler, request["request_id"], 1, "改签")
        self.rejected("cancellation_request_not_changeable", self.service.quote_change,
                      self.traveler, request["request_id"], 1, "HAT204", "2024-05-16",
                      "business", "credit_card_3029145")
        self.rejected("access_denied", self.confirm, quote, self.other)
        self.rejected("access_denied", self.confirm, quote, self.operator)
        self.rejected("access_denied", self.submit, quote, "invalid-role", self.traveler)
        self.rejected("digest_mismatch", self.service.confirm, self.traveler, quote["quote_id"], "wrong-digest")
        self.rejected("confirmation_required", self.submit, quote)
        self.assertFalse(self.snapshot()["ledger"])

    def test_credit_card_refund_at_24_hours_and_policy_review_after_boundary(self):
        self.set_credit_order_terms(created_at="2024-05-14T14:59:59")
        result = self.service.preview_cancellation(self.other, self.CREDIT_ORDER, self.REASON)
        self.assertEqual((result["status"], result["code"]), ("denied", "cancellation_policy_denied"))
        self.set_credit_order_terms(insurance="yes")
        result = self.service.preview_cancellation(self.other, self.CREDIT_ORDER, self.REASON)
        self.assertEqual((result["status"], result["code"]), ("needs_review", "cancellation_insurance_review"))
        self.set_credit_order_terms(created_at="2024-05-14T15:00:00", insurance="no")
        result = self.service.preview_cancellation(self.other, self.CREDIT_ORDER, self.REASON)
        self.assertEqual((result["status"], result["eligible_by"], result["refund_cents"]),
                         ("available", "booked_within_24_hours", 9100))
        quote = self.service.prepare_cancellation(
            self.other, self.CREDIT_ORDER, self.REASON, result["reservation_version"], "credit-selection",
        )["quote"]
        before = self.snapshot()["profile"]
        self.confirm(quote, self.other)
        receipt = self.submit(quote)
        self.assertEqual((receipt["signed_delta_cents"], receipt["payment_id"]), (-9100, "credit_card_1697462"))
        self.assertEqual(self.snapshot()["profile"], before)

    def test_gift_refund_is_atomic_and_recovers_the_committed_receipt(self):
        quote = self.prepare()["quote"]
        self.confirm(quote)
        before = self.snapshot()
        initial_seats = self.row("flight", self.FLIGHT)["data"]["available_seats"]["business"]

        def fail_at(stage):
            def fault(actual):
                if actual == stage:
                    raise RuntimeError(stage)
            return fault

        self.service.fault_hook = fail_at("after_ledger")
        with self.assertRaisesRegex(RuntimeError, "after_ledger"):
            self.submit(quote)
        self.assertEqual(self.snapshot(), before)
        self.service.fault_hook = fail_at("after_commit")
        with self.assertRaisesRegex(RuntimeError, "after_commit"):
            self.submit(quote)
        self.service.fault_hook = None

        receipt = self.service.receipt_for_quote(self.traveler, quote["quote_id"])["receipt"]
        self.assertEqual((receipt["signed_delta_cents"], receipt["payment_id"], receipt["operation"]),
                         (-90000, self.PAYMENT, "cancel_refund"))
        self.assertEqual(self.submit(quote), {**receipt, "replayed": True})
        self.rejected("access_denied", self.submit, quote, "cancel-submit", Actor("other-operator"))
        self.rejected("already_committed", self.submit, quote, "duplicate")
        self.assertEqual(self.prepare()["quote"]["status"], "committed")
        self.assertEqual(self.service.get_reservation(self.traveler, self.ORDER)["status"], "cancelled")
        self.assertEqual(self.row("profile", self.owner_id)["data"]["payment_methods"][self.PAYMENT]["amount"], 1199)
        self.assertEqual(self.row("flight", self.FLIGHT)["data"]["available_seats"]["business"], initial_seats + 1)
        after = self.snapshot()
        self.assertEqual(len(after["ledger"]), 1)
        self.assertEqual(len(after["receipt"]), 1)
        self.assertFalse(after["ledger"][0]["data"]["external_payment_executed"])

    def test_concurrent_same_key_cancellation_creates_one_receipt(self):
        quote = self.prepare()["quote"]
        self.confirm(quote)
        barrier = Barrier(2)

        def submit_concurrently():
            barrier.wait(timeout=5)
            return self.submit(quote)

        with ThreadPoolExecutor(max_workers=2) as executor:
            submissions = [executor.submit(submit_concurrently) for _ in range(2)]
            outcomes = [submission.result(timeout=5) for submission in submissions]
        effects = self.snapshot()
        self.assertEqual(len(effects["receipt"]), 1)
        self.assertEqual(len(effects["ledger"]), 1)
        self.assertEqual({result["receipt_id"] for result in outcomes}, {effects["receipt"][0]["id"]})
        self.assertEqual(sorted(result["replayed"] for result in outcomes), [False, True])

    def test_expired_selection_replay_preserves_identity_and_returns_expired(self):
        quote = self.prepare()["quote"]
        self.now = quote["expires_at"]
        replayed = self.prepare()["quote"]
        self.assertEqual(replayed, {**quote, "status": "expired"})
        self.rejected("quote_expired", self.confirm, quote)
        self.assertEqual(len(self.snapshot()["quote"]), 1)
        fresh = self.prepare("new-selection")["quote"]
        self.assertNotEqual(fresh["quote_id"], quote["quote_id"])
        self.assertEqual(fresh["status"], "awaiting_confirmation")


if __name__ == "__main__":
    unittest.main()
