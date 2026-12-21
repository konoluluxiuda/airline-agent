"""Host-owned, single-segment cancellation and original-payment refund."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
from uuid import uuid4

from .contracts import AirlineError, HOST_RULE_VERSION, POLICY_SHA256, POLICY_VERSION
from .service import (
    CABINS, KINDS, SCENARIO, canonical_digest, cents, flight_key, guarded, identifier, require, source_amount,
)


CANCELLATION = "cancel_refund"
CANCELLATION_REQUEST = "cancellation"
CANCELLATION_REASONS = {"change_of_plan", "airline_cancelled", "other"}
_CURRENCY = "BENCHMARK_DOLLARS"
_REVIEW_CODES = {
    "unsupported_itinerary", "cancellation_flight_review", "cancellation_airline_review",
    "cancellation_insurance_review", "cancellation_payment_review",
}
_CANCELLATION_POLICY_LINES = (
    "The agent must also obtain the reason for cancellation (change of plan, airline cancelled flight, or other reasons)",
    "If any portion of the flight has already been flown, the agent cannot help and transfer is needed.",
    "- The booking was made within the last 24 hrs",
    "- The flight is cancelled by airline",
    "- It is a business flight",
    "- The refund will go to original payment methods within 5 to 7 business days.",
)


def _evidence(policy):
    text = policy["data"]["text"]
    references = []
    for line in _CANCELLATION_POLICY_LINES:
        require(text.count(line) == 1, "policy_unavailable")
        start = text.index(line)
        end = start + len(line)
        references.append({
            "evidence_id": f"policy:{POLICY_SHA256[:12]}:{start}-{end}",
            "source_sha256": POLICY_SHA256, "policy_version": POLICY_VERSION,
            "char_start": start, "char_end": end, "text": line,
        })
    return references


class CancellationMixin:
    """Extend an isolated service instance with one simulated cancellation flow."""

    def _shape(self, reservation):
        require(reservation.get("status") != "cancelled", "reservation_cancelled")
        return super()._shape(reservation)

    def _change_request(self, actor, request_id):
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {"traveler"})
            request = self._request(tx, member, request_id, operator=False)
            require(request["data"].get("operation") != CANCELLATION_REQUEST, "cancellation_request_not_changeable")

    @guarded
    def supplement(self, actor, request_id, revision, text):
        self._change_request(actor, request_id)
        return super().supplement(actor, request_id, revision, text)

    @guarded
    def quote_change(self, actor, request_id, revision, target_flight_number, target_date, cabin, payment_id):
        self._change_request(actor, request_id)
        return super().quote_change(actor, request_id, revision, target_flight_number, target_date, cabin, payment_id)

    def _projection(self, tx, row, member):
        projection = super()._projection(tx, row, member)
        return {**projection, "status": row["data"].get("status", "booked")}

    def _active_quote(self, tx, row):
        request = super()._active_quote(tx, row)
        payload = row["data"]["proposal"]
        reservation = tx.get("reservation", payload["reservation_id"])
        require(reservation is not None and reservation["owner_id"] == payload["owner_id"]
                and reservation["version"] == payload["read_versions"]["reservation"]
                and reservation["data"].get("status") != "cancelled", "stale_quote")
        return request

    @guarded
    def get_quote(self, actor, quote_id):
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {"traveler", "operator"})
            return self._quote_for_display(tx, self._quote(tx, member, quote_id))

    def _quote_for_display(self, tx, row):
        quote = row["data"]
        if quote["status"] in {"awaiting_confirmation", "consented"}:
            try:
                self._active_quote(tx, row)
            except AirlineError as error:
                statuses = {"stale_quote": "superseded", "quote_expired": "expired"}
                if error.code not in statuses:
                    raise
                display = {**quote, "status": statuses[error.code]}
                if quote["status"] == "consented":
                    display["traveler_confirmed"] = True
                return display
        return quote

    def _cancellation_terms(self, tx, row, reason):
        require(isinstance(reason, str) and reason in CANCELLATION_REASONS,
                "invalid_cancellation_reason", 422)
        order = row["data"]
        self._shape(order)
        require(order.get("status", "booked") == "booked", "cancellation_flight_review")
        old = order["flights"][0]
        flight_id = flight_key(old["flight_number"], old["date"])
        flight = tx.get("flight", flight_id)
        require(flight is not None and self._future(flight["data"]), "cancellation_flight_review")
        require(reason != "airline_cancelled", "cancellation_airline_review")
        require((old["origin"], old["destination"]) == (order["origin"], order["destination"])
                == (flight["data"]["origin"], flight["data"]["destination"]), "invalid_source")
        cabin = order["cabin"]
        require(cabin in CABINS | {"basic_economy"}, "unsupported_itinerary")
        seats = flight["data"]["available_seats"].get(cabin)
        require(type(seats) is int and seats >= 0, "invalid_inventory")

        if cabin == "business":
            eligible_by = "business_class"
        else:
            try:
                booked = datetime.fromisoformat(order["created_at"])
                age = SCENARIO - booked
            except (KeyError, TypeError, ValueError):
                raise AirlineError("invalid_source", 503) from None
            require(age >= timedelta(0), "invalid_source", 503)
            if age <= timedelta(hours=24):
                eligible_by = "booked_within_24_hours"
            elif order.get("insurance") == "yes":
                raise AirlineError("cancellation_insurance_review")
            else:
                raise AirlineError("cancellation_policy_denied")

        profile = tx.get("profile", row["owner_id"])
        history = order.get("payment_history")
        require(isinstance(history, list) and len(history) == 1 and isinstance(history[0], dict),
                "cancellation_payment_review")
        payment_id = history[0].get("payment_id")
        require(isinstance(payment_id, str) and payment_id, "cancellation_payment_review")
        paid = cents(history[0].get("amount"))
        require(paid > 0, "cancellation_payment_review")
        method = profile["data"]["payment_methods"].get(payment_id) if profile is not None else None
        require(isinstance(method, dict) and method.get("id") == payment_id and method.get("source") in KINDS,
                "cancellation_payment_review")
        if method["source"] == "gift_card":
            require(cents(method.get("amount")) >= 0, "cancellation_payment_review")
        policy = self._policy(tx)
        versions = {
            "reservation": row["version"], "profile": profile["version"],
            "policy": policy["version"], "flights": {flight["id"]: flight["version"]},
        }
        return {
            "old_flight": {key: old[key] for key in ("flight_number", "date", "origin", "destination")} | {"cabin": cabin},
            "old_fare_cents": cents(old["price"]),
            "eligible_by": eligible_by, "reason": reason, "refund_cents": paid, "delta_cents": -paid,
            "payment_id": payment_id, "payment_kind": method["source"], "currency": _CURRENCY,
            "party_size": len(order["passengers"]), "evidence": _evidence(policy), "read_versions": versions,
            "flight": flight, "profile": profile, "method": method,
        }

    def _cancellation_preview(self, tx, row, reason=None):
        base = {"operation": CANCELLATION, "reservation_id": row["id"],
                "reservation_version": row["version"]}
        if row["data"].get("status") == "cancelled":
            return {**base, "status": "denied", "code": "reservation_cancelled"}
        if reason is None:
            return {**base, "status": "needs_info", "missing": ["reason"]}
        try:
            terms = self._cancellation_terms(tx, row, reason)
        except AirlineError as error:
            if error.code in _REVIEW_CODES:
                return {**base, "status": "needs_review", "code": error.code}
            if error.code == "cancellation_policy_denied":
                return {**base, "status": "denied", "code": error.code}
            raise
        public = ("reason", "eligible_by", "refund_cents", "delta_cents", "payment_id", "payment_kind",
                  "currency", "party_size", "old_flight", "evidence")
        return {**base, "status": "available", **{key: terms[key] for key in public}}

    @guarded
    def preview_cancellation(self, actor, reservation_id, reason=None):
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {"traveler"})
            row = self._reservation(tx, member, reservation_id)
            return self._cancellation_preview(tx, row, reason)

    def _save_cancellation_quote(self, tx, request, reservation, terms):
        quote_id = uuid4().hex
        request_id = request["request_id"]
        now = self._now()
        keys = ("reason", "eligible_by", "refund_cents", "delta_cents", "payment_id", "payment_kind",
                "currency", "party_size", "old_flight", "old_fare_cents", "evidence", "read_versions")
        payload = {
            **{key: terms[key] for key in keys}, "operation": CANCELLATION,
            "quote_id": quote_id, "request_id": request_id,
            "request_revision": request["revision"], "owner_actor_id": request["owner_actor_id"],
            "reservation_id": reservation["id"], "owner_id": reservation["owner_id"],
            "new_flight": None, "new_fare_cents": None, "created_at": now,
            "expires_at": now + self.quote_ttl_seconds, "policy_version": POLICY_VERSION,
            "policy_sha256": POLICY_SHA256, "host_rule_version": HOST_RULE_VERSION,
        }
        quote = {"quote_id": quote_id, "request_id": request_id, "status": "awaiting_confirmation",
                 "digest": canonical_digest(payload), "expires_at": payload["expires_at"], "proposal": payload}
        request = {**request, "quote_id": quote_id, "selection_quote_id": quote_id, "state": "proposal_ready"}
        tx.insert("request", request_id, request, owner_id=reservation["owner_id"])
        tx.insert("quote", quote_id, quote, owner_id=reservation["owner_id"])
        tx.audit("proposal_created", {"request_id": request_id, "quote_id": quote_id,
                                      "revision": request["revision"], "operation": CANCELLATION})
        return {"request": request, "quote": quote}

    @guarded
    def prepare_cancellation(self, actor, reservation_id, reason, expected_reservation_version, selection_key):
        require(type(expected_reservation_version) is int and expected_reservation_version > 0,
                "invalid_argument", 422)
        identifier(selection_key)
        with self.repository.transaction(self.workspace, write=True) as tx:
            member = self._member(tx, actor, {"traveler"})
            reservation = self._reservation(tx, member, reservation_id)
            request_id = canonical_digest([CANCELLATION, actor.user_id, selection_key])[:32]
            binding = {"operation": CANCELLATION, "reason": reason,
                       "reservation_version": expected_reservation_version}
            existing = tx.get("request", request_id)
            if existing is not None:
                request = existing["data"]
                require(request["owner_actor_id"] == actor.user_id and request["reservation_id"] == reservation_id
                        and request.get("selection") == binding, "idempotency_conflict")
                require(request.get("quote_id") == request.get("selection_quote_id"), "stale_quote")
                quote = self._quote_for_display(tx, self._quote(tx, member, request["quote_id"]))
                return {"request": request, "quote": quote}
            require(reservation["version"] == expected_reservation_version, "stale_quote")
            terms = self._cancellation_terms(tx, reservation, reason)
            request = {"request_id": request_id, "reservation_id": reservation_id, "revision": 1,
                       "text": "旅客已选择准备取消与原路退款方案。", "owner_id": reservation["owner_id"],
                       "owner_actor_id": actor.user_id, "operation": CANCELLATION_REQUEST, "selection": binding}
            return self._save_cancellation_quote(tx, request, reservation, terms)

    @guarded
    def submit(self, actor, quote_id, digest, idempotency_key):
        # Proposal operation is immutable and covered by its digest. Dispatch
        # without holding a transaction while the selected path opens its own.
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {"operator"})
            quote = self._quote(tx, member, quote_id)["data"]
        if quote["proposal"].get("operation") == CANCELLATION:
            return self._submit_cancellation(actor, quote_id, digest, idempotency_key)
        return super().submit(actor, quote_id, digest, idempotency_key)

    def _submit_cancellation(self, actor, quote_id, digest, idempotency_key):
        identifier(idempotency_key)
        with self.repository.transaction(self.workspace, write=True) as tx:
            member = self._member(tx, actor, {"operator"})
            operation = tx.operation(idempotency_key)
            if operation is not None:
                require(operation["actor_id"] == actor.user_id, "access_denied", 403)
                require(operation["quote_id"] == quote_id and operation["digest"] == digest, "idempotency_conflict")
                receipt = tx.get("receipt", operation["receipt_id"])
                require(receipt is not None, "storage_unavailable", 503)
                return {**receipt["data"], "replayed": True}

            row = self._quote(tx, member, quote_id)
            require(digest == row["data"]["digest"], "digest_mismatch")
            request = self._active_quote(tx, row)
            payload = row["data"]["proposal"]
            require(payload["operation"] == CANCELLATION, "invalid_argument", 422)
            consent = tx.get("confirmation", quote_id)
            require(consent is not None and consent["data"]["digest"] == digest, "confirmation_required")
            owner = tx.member(consent["data"]["actor_id"])
            require(owner is not None and owner["active"] and owner["role"] == "traveler"
                    and owner["owner_id"] == payload["owner_id"], "confirmation_required")
            reservation = tx.get("reservation", payload["reservation_id"])
            terms = self._cancellation_terms(tx, reservation, payload["reason"])
            safe_fields = ("read_versions", "old_flight", "party_size", "eligible_by", "refund_cents",
                           "delta_cents", "payment_id", "payment_kind")
            require(all(terms[key] == payload[key] for key in safe_fields), "stale_quote")
            receipt = self._record_cancellation(tx, actor, row, request, reservation, terms, idempotency_key)
        self._fault("after_commit")
        return receipt

    def _record_cancellation(self, tx, actor, row, request, reservation, terms, operation_key):
        payload = row["data"]["proposal"]
        quote_id, request_id, reservation_id, owner_id = (payload[key] for key in
                                                          ("quote_id", "request_id", "reservation_id", "owner_id"))
        payment_id = terms["payment_id"]
        delta = terms["delta_cents"]
        changed = deepcopy(reservation["data"])
        changed.update(status="cancelled", cancellation_reason=terms["reason"])
        changed["payment_history"].append({"payment_id": payment_id, "amount": source_amount(delta)})
        tx.update("reservation", reservation_id, changed, reservation["version"])
        self._fault("after_reservation")

        flight = terms["flight"]
        inventory = deepcopy(flight["data"])
        inventory["available_seats"][changed["cabin"]] += terms["party_size"]
        tx.update("flight", flight["id"], inventory, flight["version"])
        self._fault("after_inventory")

        if terms["payment_kind"] == "gift_card":
            profile = terms["profile"]
            funds = deepcopy(profile["data"])
            funds["payment_methods"][payment_id]["amount"] = source_amount(cents(terms["method"]["amount"]) - delta)
            tx.update("profile", owner_id, funds, profile["version"])
        self._fault("after_payment")

        receipt_id = uuid4().hex
        committed_at = self._now()
        require(committed_at < payload["expires_at"], "quote_expired")
        tx.insert("ledger", receipt_id, {
            "receipt_id": receipt_id, "reservation_id": reservation_id, "payment_id": payment_id,
            "signed_amount_cents": delta, "currency": _CURRENCY, "external_payment_executed": False,
            "operation": CANCELLATION,
        }, owner_id=owner_id)
        self._fault("after_ledger")
        receipt = {
            "receipt_id": receipt_id, "quote_id": quote_id, "request_id": request_id,
            "reservation_id": reservation_id, "owner_id": owner_id, "signed_delta_cents": delta,
            "payment_id": payment_id, "status": "committed", "committed_at": committed_at,
            "operation": CANCELLATION, "replayed": False,
        }
        tx.insert("receipt", receipt_id, receipt, owner_id=owner_id)
        tx.add_operation(operation_key, actor.user_id, quote_id, row["data"]["digest"], receipt_id)
        tx.update("quote", quote_id, {**row["data"], "status": "committed", "receipt_id": receipt_id}, row["version"])
        tx.update("request", request_id, {**request["data"], "state": "closed", "receipt_id": receipt_id},
                  request["version"])
        tx.audit("booking_committed", {"request_id": request_id, "quote_id": quote_id,
                                       "receipt_id": receipt_id, "signed_delta_cents": delta,
                                       "operation": CANCELLATION})
        self._fault("before_commit")
        return receipt
