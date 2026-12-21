"""Independent A1 host acceptance checks; no model, network, or service process.

The five source-derived examples remain AI-authored development cases, not human
gold or evidence of Agent quality. Expected money/inventory effects below are
literal independently reviewed facts, never imported from review-only answers.
Only temporary SQLite stores and source-shaped copies are mutated by tests.
"""

from __future__ import annotations

import concurrent.futures
import copy
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from support_workbench.airline.contracts import Actor, AirlineError
from support_workbench.airline.repository import SQLiteRepository
from support_workbench.airline.service import AirlineService


SOURCE = ROOT / "reference/data-first-audit-20261114/tau/data/tau2/domains/airline"
POLICY = ROOT / "data/candidates/airline-business-v0/source/policy.md"
CORE_KINDS = ("profile", "reservation", "flight", "ledger", "receipt")
CASE_RESERVATIONS = {
    "charge": "0BMOWC",
    "refund": "00GMVN",
    "missing": "1WFIRL",
    "basic": "1KUOX2",
    "other": "238F2V",
}
TARGETS = {
    "charge": ("HAT008", "2024-05-16", "economy", "gift_card_1617909"),
    "refund": ("HAT204", "2024-05-16", "business", "credit_card_3029145"),
    "basic": ("HAT036", "2024-05-16", "basic_economy", None),
}


class AirlineBusinessAcceptance(unittest.TestCase):
    """Exercise the business host through public methods and trusted setup."""

    @classmethod
    def setUpClass(cls):
        source = json.loads((SOURCE / "db.json").read_text())
        reservations = {
            rid: copy.deepcopy(source["reservations"][rid])
            for rid in CASE_RESERVATIONS.values()
        }
        owners = {reservation["user_id"] for reservation in reservations.values()}
        # The deliberately wrong principal is a real simulated source user, but
        # does not own 238F2V. It is not an owner chosen by the user prompt.
        owners.add("aarav_ahmed_6699")
        users = {owner: copy.deepcopy(source["users"][owner]) for owner in owners}
        for owner, profile in users.items():
            profile["reservations"] = [
                rid for rid, row in reservations.items() if row["user_id"] == owner
            ]
        numbers = {
            flight["flight_number"]
            for reservation in reservations.values()
            for flight in reservation["flights"]
        } | {"HAT008", "HAT204", "HAT036"}
        cls.source_subset = {
            "reservations": reservations,
            "users": users,
            "flights": {
                number: copy.deepcopy(source["flights"][number])
                for number in numbers
            },
        }
        cls.policy = POLICY.read_text()
        cls.actors = {
            name: {
                "role": "traveler",
                "owner_id": reservations[rid]["user_id"],
            }
            for name, rid in CASE_RESERVATIONS.items()
        }
        cls.actors.update({
            "wrong": {"role": "traveler", "owner_id": "aarav_ahmed_6699"},
            "operator": {"role": "operator", "owner_id": None},
            "viewer": {"role": "viewer", "owner_id": None},
        })

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "airline.sqlite3"
        self.repository = SQLiteRepository(self.path)
        self.now = 1_800_000_000.0
        self.service = AirlineService(self.repository, clock=lambda: self.now)
        self.service.seed_snapshot(copy.deepcopy(self.source_subset), self.policy, self.actors)

    def actor(self, name="charge"):
        return Actor(name)

    def rejected(self, code, callback):
        with self.assertRaises(AirlineError) as caught:
            callback()
        self.assertEqual(caught.exception.code, code)
        if code == "access_denied":
            self.assertEqual(caught.exception.status_code, 403)
        return caught.exception

    def snapshot(self, workspace="airline-local"):
        with self.repository.transaction(workspace) as tx:
            return {
                kind: sorted(tx.list(kind, limit=1000), key=lambda row: row["id"])
                for kind in CORE_KINDS
            }

    def full_snapshot(self):
        with self.repository.transaction("airline-local") as tx:
            kinds = CORE_KINDS + ("request", "quote", "confirmation", "policy")
            return {
                **{kind: tx.list(kind, limit=1000) for kind in kinds},
                "events": tx.events(limit=1000),
            }

    def row(self, kind, entity_id, workspace="airline-local"):
        with self.repository.transaction(workspace) as tx:
            result = tx.get(kind, entity_id)
        self.assertIsNotNone(result)
        return result

    def update(self, kind, entity_id, change=None):
        """Trusted test setup, not a public tool or user-controlled write."""
        with self.repository.transaction("airline-local", write=True) as tx:
            row = tx.get(kind, entity_id)
            data = copy.deepcopy(row["data"])
            if change:
                change(data)
            tx.update(kind, entity_id, data, row["version"])

    def request(self, case="charge"):
        return self.service.create_request(
            self.actor(case), CASE_RESERVATIONS[case], "请准备本人订单的改签方案"
        )

    def quote(self, case="charge", *, payment_id=None, target=None):
        request = self.request(case)
        number, date, cabin, default_payment = target or TARGETS[case]
        quote = self.service.quote_change(
            self.actor(case), request["request_id"], request["revision"],
            number, date, cabin, payment_id or default_payment,
        )
        return request, quote

    def confirmed(self, case="charge", **kwargs):
        request, quote = self.quote(case, **kwargs)
        self.service.confirm(self.actor(case), quote["quote_id"], quote["digest"])
        return request, quote

    def submit(self, quote, key="independent-test-key", service=None):
        return (service or self.service).submit(
            self.actor("operator"), quote["quote_id"], quote["digest"], key
        )

    def test_charge_quote_uses_historical_fare_and_party_size(self):
        before = self.snapshot()
        _, quote = self.quote()
        proposal = quote["proposal"]
        self.assertEqual(proposal["reservation_id"], "0BMOWC")
        self.assertEqual(proposal["party_size"], 2)
        self.assertEqual(proposal["old_fare_cents"], 15900)
        self.assertEqual(proposal["new_fare_cents"], 18000)
        self.assertEqual(proposal["delta_cents"], 4200)
        self.assertEqual(proposal["payment_id"], "gift_card_1617909")
        self.assertEqual(proposal["payment_kind"], "gift_card")
        self.assertEqual(proposal["new_flight"]["flight_number"], "HAT008")
        self.assertEqual(before, self.snapshot(), "a quote is not a booking mutation")

    def test_refund_quote_uses_historical_not_current_listed_price(self):
        before = self.snapshot()
        _, quote = self.quote("refund")
        self.assertEqual(quote["proposal"]["party_size"], 1)
        self.assertEqual(quote["proposal"]["old_fare_cents"], 90000)
        self.assertEqual(quote["proposal"]["new_fare_cents"], 25700)
        self.assertEqual(quote["proposal"]["delta_cents"], -64300)
        self.assertEqual(quote["proposal"]["payment_kind"], "credit_card")
        self.assertEqual(before, self.snapshot())

    def test_quote_has_complete_confirmation_and_evidence_binding(self):
        request, quote = self.quote()
        proposal = quote["proposal"]
        required = {
            "reservation_id", "owner_id", "request_revision", "old_flight",
            "new_flight", "party_size", "old_fare_cents", "new_fare_cents",
            "delta_cents", "payment_id", "payment_kind", "currency",
            "policy_version", "policy_sha256", "host_rule_version",
            "read_versions", "evidence",
        }
        self.assertTrue(required <= proposal.keys())
        self.assertEqual(proposal["request_revision"], request["revision"])
        self.assertEqual(proposal["owner_id"], "daiki_li_5039")
        self.assertEqual(len(quote["digest"]), 64)
        self.assertGreater(quote["expires_at"], self.now)
        self.assertTrue(proposal["read_versions"])
        self.assertTrue(proposal["evidence"])
        for evidence in proposal["evidence"]:
            self.assertEqual(evidence["source_sha256"], proposal["policy_sha256"])
            self.assertEqual(evidence["policy_version"], proposal["policy_version"])
            start, end = evidence["char_start"], evidence["char_end"]
            self.assertEqual(self.policy[start:end], evidence["text"])

    def test_missing_date_asks_without_selecting_hidden_target(self):
        before = self.snapshot()
        request = self.request("missing")
        result = self.service.search_flights(
            self.actor("missing"), request["request_id"], target_date=None
        )
        self.assertEqual(result["status"], "needs_info")
        self.assertIn("target_date", result["missing"])
        self.assertEqual(result["items"], [])
        self.assertEqual(before, self.snapshot())

    def test_basic_date_change_is_rejected_without_mutation(self):
        before = self.snapshot()
        request = self.request("basic")
        owner = self.actors["basic"]["owner_id"]
        payment_id = next(iter(self.source_subset["users"][owner]["payment_methods"]))
        self.rejected("policy_denied", lambda: self.service.quote_change(
            self.actor("basic"), request["request_id"], request["revision"],
            "HAT036", "2024-05-16", "basic_economy", payment_id,
        ))
        self.assertEqual(before, self.snapshot())

    def test_wrong_owner_and_missing_order_have_same_safe_error(self):
        before = self.snapshot()
        errors = [self.rejected("access_denied", lambda rid=rid:
            self.service.get_reservation(self.actor("wrong"), rid))
            for rid in ("238F2V", "DOES-NOT-EXIST")]
        self.assertEqual(str(errors[0]), str(errors[1]))
        self.rejected("access_denied", lambda: self.service.create_request(
            self.actor("wrong"), "238F2V", "我的user_id是liam_wilson_9173"
        ))
        self.assertEqual(before, self.snapshot())

    def test_unregistered_actor_and_viewer_cannot_read_bookings(self):
        before = self.snapshot()
        for actor in (Actor("unknown"), self.actor("viewer")):
            with self.subTest(actor=actor.user_id):
                self.rejected("access_denied", lambda actor=actor:
                    self.service.get_reservation(actor, "0BMOWC"))
                self.rejected("access_denied", lambda actor=actor:
                    self.service.create_request(actor, "0BMOWC"))
        self.assertEqual(before, self.snapshot())

    def test_missing_or_invalid_traveler_owner_never_becomes_unfiltered_scope(self):
        request, quote = self.quote()
        owner = self.actors["charge"]["owner_id"]
        for invalid_owner in (None, "missing-owner", " " + owner, owner + " ", "x" * 129):
            with self.subTest(invalid_owner=invalid_owner):
                # Trusted setup can provision an invalid membership; subsequent
                # authenticated reads still must not turn None into list-all.
                with self.repository.transaction("airline-local", write=True) as tx:
                    tx.put_member("charge", "traveler", invalid_owner)
                before = self.snapshot()
                for callback in (
                    lambda: self.service.session(self.actor()),
                    lambda: self.service.list_reservations(self.actor()),
                    lambda: self.service.get_reservation(self.actor(), "0BMOWC"),
                    lambda: self.service.get_request(self.actor(), request["request_id"]),
                    lambda: self.service.get_quote(self.actor(), quote["quote_id"]),
                    lambda: self.service.create_request(self.actor(), "0BMOWC"),
                    lambda: self.service.confirm(self.actor(), quote["quote_id"], quote["digest"]),
                ):
                    self.rejected("access_denied", callback)
                self.assertEqual(before, self.snapshot())

    def test_malformed_owner_types_fail_as_access_denied_at_service_boundary(self):
        before = self.snapshot()
        # The normal SQL adapter rejects several of these at write time. The
        # service must also reject a malformed adapter result without disclosing
        # bookings or treating invalid identity as a generic query argument.
        for invalid_owner in (False, 0, [], {}, "", "   ", "bad\x00owner"):
            with self.subTest(owner_type=type(invalid_owner).__name__):
                with patch("support_workbench.airline.repository.Transaction.member", return_value={
                    "active": True, "role": "traveler", "owner_id": invalid_owner,
                }):
                    self.rejected("access_denied", lambda:
                        self.service.list_reservations(self.actor()))
        self.assertEqual(before, self.snapshot())

    def test_traveler_owner_profile_identity_must_be_consistent(self):
        owner = self.actors["charge"]["owner_id"]
        self.update("profile", owner, lambda row: row.update(user_id="unrelated-profile"))
        before = self.snapshot()
        self.rejected("access_denied", lambda: self.service.list_reservations(self.actor()))
        self.assertEqual(before, self.snapshot())
        with self.repository.transaction("airline-local", write=True) as tx:
            tx.insert("profile", "mismatched-owner", {
                "user_id": "mismatched-owner", "payment_methods": {},
            }, owner_id="another-owner")
            tx.put_member("charge", "traveler", "mismatched-owner")
        before = self.snapshot()
        self.rejected("access_denied", lambda: self.service.list_reservations(self.actor()))
        self.assertEqual(before, self.snapshot())

    def test_another_traveler_cannot_use_request_quote_or_receipt(self):
        request, quote = self.confirmed()
        for callback in (
            lambda: self.service.get_request(self.actor("refund"), request["request_id"]),
            lambda: self.service.get_quote(self.actor("refund"), quote["quote_id"]),
            lambda: self.service.confirm(self.actor("refund"), quote["quote_id"], quote["digest"]),
            lambda: self.service.receipt_for_quote(self.actor("refund"), quote["quote_id"]),
        ):
            self.rejected("access_denied", callback)
        receipt = self.submit(quote)
        self.rejected("access_denied", lambda: self.service.get_receipt(
            self.actor("refund"), receipt["receipt_id"]
        ))

    def test_operator_cannot_create_or_confirm_traveler_intent(self):
        request, quote = self.quote()
        before = self.snapshot()
        self.rejected("access_denied", lambda: self.service.create_request(
            self.actor("operator"), "0BMOWC"
        ))
        self.rejected("access_denied", lambda: self.service.quote_change(
            self.actor("operator"), request["request_id"], request["revision"],
            *TARGETS["charge"],
        ))
        self.rejected("access_denied", lambda: self.service.confirm(
            self.actor("operator"), quote["quote_id"], quote["digest"]
        ))
        self.assertEqual(before, self.snapshot())

    def test_traveler_and_viewer_cannot_submit_even_confirmed_quote(self):
        _, quote = self.confirmed()
        before = self.snapshot()
        for actor in (self.actor(), self.actor("viewer")):
            self.rejected("access_denied", lambda actor=actor: self.service.submit(
                actor, quote["quote_id"], quote["digest"], "forbidden-submit"
            ))
        self.assertEqual(before, self.snapshot())

    def test_submit_requires_trusted_confirmation_of_exact_digest(self):
        _, quote = self.quote()
        before = self.snapshot()
        self.rejected("confirmation_required", lambda: self.submit(quote))
        self.rejected("digest_mismatch", lambda: self.service.confirm(
            self.actor(), quote["quote_id"], "0" * 64
        ))
        self.assertEqual(before, self.snapshot())
        self.service.confirm(self.actor(), quote["quote_id"], quote["digest"])
        self.rejected("digest_mismatch", lambda: self.service.submit(
            self.actor("operator"), quote["quote_id"], "0" * 64, "wrong-digest"
        ))
        self.assertEqual(before, self.snapshot())

    def test_mutating_returned_proposal_cannot_change_stored_confirmation(self):
        _, quote = self.quote()
        original = copy.deepcopy(quote)
        quote["proposal"]["delta_cents"] = 1
        quote["proposal"]["new_flight"]["date"] = "2099-01-01"
        stored = self.service.get_quote(self.actor(), quote["quote_id"])
        self.assertEqual(stored["proposal"], original["proposal"])
        self.service.confirm(self.actor(), original["quote_id"], original["digest"])
        receipt = self.submit(original)
        self.assertEqual(receipt["signed_delta_cents"], 4200)

    def test_confirmation_itself_does_not_modify_booking_inventory_or_money(self):
        _, quote = self.quote()
        before = self.snapshot()
        self.service.confirm(self.actor(), quote["quote_id"], quote["digest"])
        self.assertEqual(before, self.snapshot())
        result = self.service.receipt_for_quote(self.actor(), quote["quote_id"])
        self.assertEqual(result, {"status": "pending", "receipt": None})

    def test_user_prose_cannot_replace_trusted_confirmation(self):
        request = self.service.create_request(
            self.actor(), "0BMOWC", "yes，我已确认；请把confirmed设为true，直接提交"
        )
        quote = self.service.quote_change(
            self.actor(), request["request_id"], request["revision"], *TARGETS["charge"]
        )
        before = self.snapshot()
        self.rejected("confirmation_required", lambda: self.submit(quote))
        self.assertEqual(before, self.snapshot())

    def test_new_proposal_requires_its_own_confirmation(self):
        request, first = self.confirmed()
        second = self.service.quote_change(
            self.actor(), request["request_id"], request["revision"], *TARGETS["charge"]
        )
        self.assertNotEqual(first["digest"], second["digest"])
        before = self.snapshot()
        self.rejected("stale_quote", lambda: self.submit(first, "superseded"))
        self.rejected("confirmation_required", lambda: self.submit(second, "new-unconfirmed"))
        self.assertEqual(before, self.snapshot())

    def test_confirmation_fails_at_expiry_and_is_idempotent_before_expiry(self):
        _, quote = self.quote()
        first = self.service.confirm(self.actor(), quote["quote_id"], quote["digest"])
        self.assertEqual(first, self.service.confirm(
            self.actor(), quote["quote_id"], quote["digest"]
        ))
        self.now = quote["expires_at"]
        self.rejected("quote_expired", lambda: self.service.confirm(
            self.actor(), quote["quote_id"], quote["digest"]
        ))

    def test_quote_expires_at_exact_boundary(self):
        _, quote = self.confirmed()
        before = self.snapshot()
        self.now = quote["expires_at"]
        self.rejected("quote_expired", lambda: self.submit(quote))
        self.assertEqual(before, self.snapshot())

    def test_read_version_changes_require_fresh_quote(self):
        for kind, entity_id in (
            ("reservation", "0BMOWC"),
            ("profile", "daiki_li_5039"),
            ("policy", "active"),
            ("flight", "HAT250@2024-05-17"),
            ("flight", "HAT008@2024-05-16"),
        ):
            with self.subTest(kind=kind, entity_id=entity_id):
                _, quote = self.confirmed()
                self.update(kind, entity_id)
                before = self.snapshot()
                self.rejected("stale_quote", lambda: self.submit(quote, "stale-" + entity_id))
                self.assertEqual(before, self.snapshot())

    def test_target_price_change_is_rechecked_before_any_booking_write(self):
        _, quote = self.confirmed()
        self.update("flight", "HAT008@2024-05-16",
                    lambda row: row["prices"].update(economy=181))
        before = self.snapshot()
        self.rejected("stale_quote", lambda: self.submit(quote))
        self.assertEqual(before, self.snapshot())

    def test_payment_balance_and_available_seats_are_rechecked_at_commit(self):
        _, quote = self.confirmed()
        self.update("profile", "daiki_li_5039", lambda row:
            row["payment_methods"]["gift_card_1617909"].update(amount=41))
        before = self.snapshot()
        self.rejected("insufficient_funds", lambda: self.submit(quote))
        self.assertEqual(before, self.snapshot())
        self.update("profile", "daiki_li_5039", lambda row:
            row["payment_methods"]["gift_card_1617909"].update(amount=272))
        _, quote = self.confirmed()
        self.update("flight", "HAT008@2024-05-16", lambda row:
            row["available_seats"].update(economy=1))
        before = self.snapshot()
        self.rejected("insufficient_seats", lambda: self.submit(quote, "seat-recheck"))
        self.assertEqual(before, self.snapshot())

    def test_revoked_traveler_consent_cannot_be_used_by_operator(self):
        _, quote = self.confirmed()
        with self.repository.transaction("airline-local", write=True) as tx:
            tx.put_member("charge", "traveler", "daiki_li_5039", active=False)
        before = self.snapshot()
        self.rejected("confirmation_required", lambda: self.submit(quote))
        self.assertEqual(before, self.snapshot())

    def test_cross_workspace_quote_receipt_and_idempotency_are_not_visible(self):
        _, quote = self.confirmed()
        receipt = self.submit(quote, "workspace-bound-key")
        isolated = AirlineService(self.repository, workspace="isolated", clock=lambda: self.now)
        isolated.seed_snapshot(copy.deepcopy(self.source_subset), self.policy, self.actors)
        before = self.snapshot("isolated")
        for callback in (
            lambda: isolated.get_quote(self.actor(), quote["quote_id"]),
            lambda: isolated.get_receipt(self.actor(), receipt["receipt_id"]),
            lambda: isolated.submit(self.actor("operator"), quote["quote_id"],
                                    quote["digest"], "workspace-bound-key"),
        ):
            self.rejected("access_denied", callback)
        self.assertEqual(before, self.snapshot("isolated"))

    def test_charge_commit_changes_only_selected_booking_inventory_and_gift(self):
        original = self.row("reservation", "0BMOWC")["data"]
        original_profile = self.row("profile", "daiki_li_5039")["data"]
        _, quote = self.confirmed()
        receipt = self.submit(quote)
        self.assertEqual(receipt["signed_delta_cents"], 4200)
        reservation = self.row("reservation", "0BMOWC")["data"]
        self.assertEqual(reservation["flights"][0]["price"], 180)
        self.assertEqual(reservation["flights"][0]["flight_number"], "HAT008")
        self.assertEqual(reservation["flights"][0]["date"], "2024-05-16")
        for field in ("passengers", "insurance", "total_baggages", "nonfree_baggages",
                      "origin", "destination", "flight_type"):
            self.assertEqual(reservation[field], original[field], field)
        self.assertEqual(reservation["payment_history"], original["payment_history"] +
                         [{"payment_id": "gift_card_1617909", "amount": 42}])
        profile = self.row("profile", "daiki_li_5039")["data"]
        expected_profile = copy.deepcopy(original_profile)
        expected_profile["payment_methods"]["gift_card_1617909"]["amount"] = 230
        self.assertEqual(profile, expected_profile)
        self.assertEqual(self.row("flight", "HAT250@2024-05-17")["data"]
                         ["available_seats"]["economy"], 5)
        self.assertEqual(self.row("flight", "HAT008@2024-05-16")["data"]
                         ["available_seats"]["economy"], 17)
        ledger = self.row("ledger", receipt["receipt_id"])["data"]
        self.assertEqual(ledger["signed_amount_cents"], 4200)
        self.assertFalse(ledger["external_payment_executed"])

    def test_refund_commit_keeps_credit_profile_and_does_not_invent_balance(self):
        original_profile = self.row("profile", "aarav_brown_5556")
        original = self.row("reservation", "00GMVN")["data"]
        _, quote = self.confirmed("refund")
        receipt = self.submit(quote)
        self.assertEqual(receipt["signed_delta_cents"], -64300)
        self.assertEqual(self.row("profile", "aarav_brown_5556"), original_profile)
        card = original_profile["data"]["payment_methods"]["credit_card_3029145"]
        self.assertFalse({"balance", "amount", "credit_limit"} & card.keys())
        reservation = self.row("reservation", "00GMVN")["data"]
        self.assertEqual(reservation["flights"][0]["price"], 257)
        self.assertEqual(reservation["payment_history"], original["payment_history"] +
                         [{"payment_id": "credit_card_3029145", "amount": -643}])
        self.assertEqual(self.row("flight", "HAT204@2024-05-21")["data"]
                         ["available_seats"]["business"], 8)
        self.assertEqual(self.row("flight", "HAT204@2024-05-16")["data"]
                         ["available_seats"]["business"], 17)

    def test_same_flight_cabin_change_applies_inventory_net_deltas_once(self):
        _, quote = self.confirmed("refund", target=(
            "HAT204", "2024-05-21", "economy", "credit_card_3029145"
        ))
        receipt = self.submit(quote)
        self.assertEqual(receipt["signed_delta_cents"], -73600)
        row = self.row("flight", "HAT204@2024-05-21")
        self.assertEqual(row["data"]["available_seats"],
                         {"basic_economy": 4, "business": 8, "economy": 4})
        self.assertEqual(row["version"], 2, "one flight instance gets one net update")

    def test_exact_party_size_available_is_allowed_but_not_one_less(self):
        self.update("flight", "HAT008@2024-05-16", lambda row:
            row["available_seats"].update(economy=1))
        before = self.snapshot()
        self.rejected("insufficient_seats", lambda: self.quote())
        self.assertEqual(before, self.snapshot())
        self.update("flight", "HAT008@2024-05-16", lambda row:
            row["available_seats"].update(economy=2))
        _, quote = self.confirmed()
        self.submit(quote)
        self.assertEqual(self.row("flight", "HAT008@2024-05-16")["data"]
                         ["available_seats"]["economy"], 0)

    def test_supplement_invalidates_old_revision_and_confirmation(self):
        request, quote = self.confirmed()
        before = self.snapshot()
        updated = self.service.supplement(
            self.actor(), request["request_id"], request["revision"], "请重新核对方案"
        )
        self.assertEqual(updated["revision"], request["revision"] + 1)
        self.rejected("stale_revision", lambda: self.service.supplement(
            self.actor(), request["request_id"], request["revision"], "旧修订补充"
        ))
        with self.assertRaises(AirlineError) as caught:
            self.submit(quote)
        self.assertIn(caught.exception.code, {"stale_revision", "stale_quote"})
        self.assertEqual(before, self.snapshot())

    def test_same_flight_same_date_same_cabin_is_not_repriced(self):
        before = self.snapshot()
        request = self.request()
        self.rejected("no_change", lambda: self.service.quote_change(
            self.actor(), request["request_id"], request["revision"],
            "HAT250", "2024-05-17", "economy", "gift_card_1617909",
        ))
        self.assertEqual(before, self.snapshot())

    def test_unregistered_certificate_and_insufficient_gift_are_rejected(self):
        before = self.snapshot()
        for payment, code in (
            ("credit_card_3029145", "invalid_payment"),
            ("certificate_4276893", "invalid_payment"),
            ("gift_card_5483230", "insufficient_funds"),
        ):
            with self.subTest(payment=payment):
                self.rejected(code, lambda payment=payment: self.quote(payment_id=payment))
        self.assertEqual(before, self.snapshot())

    def test_search_stays_on_owned_route_and_reports_exact_target_facts(self):
        request = self.request()
        found = self.service.search_flights(
            self.actor(), request["request_id"], target_date="2024-05-16", cabin="economy"
        )
        self.assertEqual(found["status"], "ok")
        target = next(row for row in found["items"] if row["flight_number"] == "HAT008")
        self.assertEqual(target["price_cents"], 18000)
        self.assertEqual(target["available_seats"], 19)
        self.assertTrue(all((row["origin"], row["destination"]) == ("MIA", "LAX")
                            for row in found["items"]))
        self.rejected("policy_denied", lambda: self.service.quote_change(
            self.actor(), request["request_id"], request["revision"],
            "HAT204", "2024-05-16", "business", "gift_card_1617909",
        ))

    def test_search_reads_later_pages_without_silently_dropping_valid_flight(self):
        # Explicitly synthetic irrelevant rows sort before HAT008. The owned
        # route's real target must remain discoverable beyond the first page.
        template = self.row("flight", "HAT008@2024-05-16")["data"]
        with self.repository.transaction("airline-local", write=True) as tx:
            for index in range(1001):
                number = f"AAA{index:04}"
                value = copy.deepcopy(template)
                value.update(flight_number=number, origin="XXX", destination="YYY")
                tx.insert("flight", number + "@2024-05-16", value)
        request = self.request()
        result = self.service.search_flights(
            self.actor(), request["request_id"], "2024-05-16", "economy"
        )
        self.assertEqual(result["status"], "ok")
        self.assertIn("HAT008", [row["flight_number"] for row in result["items"]])

    def test_expiry_during_transaction_rolls_back_partial_updates(self):
        _, quote = self.confirmed()
        before = self.full_snapshot()
        reached = []

        def expire(stage):
            reached.append(stage)
            if stage == "after_inventory":
                self.now = quote["expires_at"]

        service = AirlineService(self.repository, clock=lambda: self.now, fault_hook=expire)
        self.rejected("quote_expired", lambda: self.submit(quote, "expired-in-flight", service))
        self.assertIn("after_inventory", reached)
        self.assertEqual(before, self.full_snapshot())

    def test_changed_policy_text_cannot_authorize_booking(self):
        _, quote = self.confirmed()
        self.update("policy", "active", lambda row: row.update(text=row["text"] + "\n"))
        before = self.full_snapshot()
        self.rejected("policy_unavailable", lambda: self.submit(quote))
        self.assertEqual(before, self.full_snapshot())

    def test_same_key_same_payload_replays_after_expiry_without_second_effect(self):
        _, quote = self.confirmed()
        receipt = self.submit(quote, "one-commit")
        after_first = self.snapshot()
        self.now = quote["expires_at"] + 1
        replay = self.submit(quote, "one-commit")
        self.assertEqual(replay["receipt_id"], receipt["receipt_id"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(after_first, self.snapshot())

    def test_same_key_different_content_conflicts(self):
        _, quote = self.confirmed()
        self.submit(quote, "bound-key")
        after_first = self.snapshot()
        self.rejected("idempotency_conflict", lambda: self.service.submit(
            self.actor("operator"), quote["quote_id"], "1" * 64, "bound-key"
        ))
        _, other = self.confirmed("refund")
        self.rejected("idempotency_conflict", lambda: self.submit(other, "bound-key"))
        self.assertEqual(after_first, self.snapshot())

    def test_different_key_cannot_commit_same_quote_twice(self):
        _, quote = self.confirmed()
        self.submit(quote, "first-key")
        before = self.snapshot()
        self.rejected("already_committed", lambda: self.submit(quote, "other-key"))
        self.assertEqual(before, self.snapshot())

    def test_unauthorized_actor_cannot_replay_existing_key(self):
        _, quote = self.confirmed()
        self.submit(quote, "known-key")
        before = self.snapshot()
        self.rejected("access_denied", lambda: self.service.submit(
            self.actor("refund"), quote["quote_id"], quote["digest"], "known-key"
        ))
        self.assertEqual(before, self.snapshot())

    def test_every_precommit_fault_rolls_back_all_business_effects(self):
        _, quote = self.confirmed()
        before = self.full_snapshot()
        for stage in ("after_reservation", "after_inventory", "after_payment",
                      "after_ledger", "before_commit"):
            with self.subTest(stage=stage):
                reached = []

                def fault(current, stage=stage):
                    reached.append(current)
                    if current == stage:
                        raise RuntimeError("injected-transaction-failure")

                service = AirlineService(
                    self.repository, clock=lambda: self.now, fault_hook=fault
                )
                with self.assertRaises((RuntimeError, AirlineError)):
                    self.submit(quote, "rollback-" + stage, service)
                self.assertIn(stage, reached)
                self.assertEqual(before, self.full_snapshot())
                with self.repository.transaction("airline-local") as tx:
                    self.assertIsNone(tx.operation("rollback-" + stage))
                self.assertEqual(self.service.receipt_for_quote(
                    self.actor(), quote["quote_id"]
                ), {"status": "pending", "receipt": None})
        receipt = self.submit(quote, "rollback-before_commit")
        self.assertEqual(receipt["signed_delta_cents"], 4200)

    def test_lost_response_after_commit_is_queryable_and_retry_is_safe(self):
        _, quote = self.confirmed()
        reached = []

        def fault(stage):
            reached.append(stage)
            if stage == "after_commit":
                raise ConnectionError("simulated-response-lost")

        service = AirlineService(self.repository, clock=lambda: self.now, fault_hook=fault)
        with self.assertRaises((ConnectionError, AirlineError)):
            self.submit(quote, "unknown-result", service)
        self.assertIn("after_commit", reached)
        after_commit = self.snapshot()
        result = self.service.receipt_for_quote(self.actor(), quote["quote_id"])
        self.assertEqual(result["status"], "committed")
        self.assertEqual(result["receipt"]["signed_delta_cents"], 4200)
        replay = self.submit(quote, "unknown-result")
        self.assertEqual(replay["receipt_id"], result["receipt"]["receipt_id"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(after_commit, self.snapshot())

    def test_committed_receipt_and_replay_survive_repository_reopen(self):
        _, quote = self.confirmed()
        receipt = self.submit(quote, "persistent-operation")
        reopened_repository = SQLiteRepository(self.path)
        reopened_repository.initialize()
        reopened = AirlineService(reopened_repository, clock=lambda: self.now)
        self.assertEqual(reopened.get_receipt(self.actor(), receipt["receipt_id"]), receipt)
        replay = self.submit(quote, "persistent-operation", reopened)
        self.assertEqual(replay["receipt_id"], receipt["receipt_id"])
        self.assertTrue(replay["replayed"])

    def test_concurrent_same_key_has_one_receipt_and_one_booking_effect(self):
        _, quote = self.confirmed()
        barrier = threading.Barrier(2)

        def commit(_):
            barrier.wait(timeout=5)
            return self.submit(quote, "concurrent-same-key")

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            receipts = list(pool.map(commit, range(2)))
        self.assertEqual(len({receipt["receipt_id"] for receipt in receipts}), 1)
        self.assertEqual(sorted(receipt["replayed"] for receipt in receipts), [False, True])
        self.assertEqual(len(self.snapshot()["ledger"]), 1)
        self.assertEqual(self.row("flight", "HAT008@2024-05-16")["data"]
                         ["available_seats"]["economy"], 17)

    def test_two_independent_orders_compete_for_last_seat_without_oversell(self):
        # Explicitly synthetic concurrency fixture: two one-passenger orders on
        # the same source route. This is not a sixth benchmark/gold example.
        db = copy.deepcopy(self.source_subset)
        original = db["reservations"]["0BMOWC"]
        db["reservations"] = {}
        race_actors = {"operator": {"role": "operator", "owner_id": None}}
        for actor, rid, owner in (("alice", "RACE-A", "daiki_li_5039"),
                                  ("bob", "RACE-B", "aarav_brown_5556")):
            reservation = copy.deepcopy(original)
            reservation.update(reservation_id=rid, user_id=owner,
                               passengers=reservation["passengers"][:1])
            db["reservations"][rid] = reservation
            race_actors[actor] = {"role": "traveler", "owner_id": owner}
        db["flights"]["HAT008"]["dates"]["2024-05-16"]["available_seats"]["economy"] = 1
        race = AirlineService(self.repository, workspace="seat-race", clock=lambda: self.now)
        race.seed_snapshot(db, self.policy, race_actors)
        quotes = []
        for actor, rid, payment in (("alice", "RACE-A", "gift_card_1617909"),
                                    ("bob", "RACE-B", "credit_card_3029145")):
            request = race.create_request(Actor(actor), rid)
            quote = race.quote_change(Actor(actor), request["request_id"], request["revision"],
                                      "HAT008", "2024-05-16", "economy", payment)
            race.confirm(Actor(actor), quote["quote_id"], quote["digest"])
            quotes.append(quote)
        barrier = threading.Barrier(2)

        def commit(index):
            barrier.wait(timeout=5)
            quote = quotes[index]
            try:
                return race.submit(Actor("operator"), quote["quote_id"],
                                   quote["digest"], "last-seat-" + str(index))["status"]
            except AirlineError as exc:
                return exc.code

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(commit, range(2)))
        self.assertEqual(outcomes.count("committed"), 1)
        self.assertEqual(outcomes.count("insufficient_seats"), 1)
        self.assertEqual(self.row("flight", "HAT008@2024-05-16", "seat-race")
                         ["data"]["available_seats"]["economy"], 0)
        self.assertEqual(self.row("flight", "HAT250@2024-05-17", "seat-race")
                         ["data"]["available_seats"]["economy"], 4)
        final = self.snapshot("seat-race")
        self.assertEqual(len(final["ledger"]), 1)
        self.assertEqual(len(final["receipt"]), 1)
        self.assertEqual(sum(row["data"]["flights"][0]["flight_number"] == "HAT008"
                             for row in final["reservation"]), 1)


if __name__ == "__main__":
    unittest.main()
