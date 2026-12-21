"""Deterministic airline business host; no model, oracle or network calls.

All booking writes occur in submit() after trusted consent and authorization.
Graph state, user prose and tool arguments cannot establish identity or consent.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import wraps
import hashlib
import json
import math
import time
from uuid import uuid4

from .contracts import Actor, AirlineError, HOST_RULE_VERSION, POLICY_SHA256, POLICY_VERSION
from .repository import StorageConflict, StorageInvalid, StorageUnavailable


SCENARIO = datetime(2024, 5, 15, 15, 0, 0)
CABINS = {"economy", "business"}
KINDS = {"credit_card", "gift_card"}


def guarded(function):
    @wraps(function)
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except StorageConflict:
            raise AirlineError("stale_state") from None
        except StorageUnavailable:
            raise AirlineError("storage_unavailable", 503) from None
        except StorageInvalid:
            raise AirlineError("invalid_argument", 422) from None
    return call


def require(condition, code, status=409):
    if not condition:
        raise AirlineError(code, status)


def identifier(value):
    require(isinstance(value, str) and 0 < len(value) <= 128 and value == value.strip(), "invalid_argument", 422)
    return value


def cents(value):
    try:
        require(not isinstance(value, bool), "invalid_money", 422)
        result = Decimal(str(value)) * 100
        require(result.is_finite() and result == result.to_integral_value(), "invalid_money", 422)
        return int(result)
    except (InvalidOperation, ValueError, TypeError):
        raise AirlineError("invalid_money", 422) from None


def source_amount(value):
    return value // 100 if value % 100 == 0 else float(Decimal(value) / 100)


def canonical_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def flight_key(number, day):
    return identifier(number) + "@" + day


class AirlineService:
    def __init__(self, repository, workspace="airline-local", *, clock=time.time, quote_ttl_seconds=300, fault_hook=None):
        self.repository = repository
        self.workspace = identifier(workspace)
        self.clock = clock
        require(type(quote_ttl_seconds) in (int, float) and math.isfinite(quote_ttl_seconds) and 0 < quote_ttl_seconds <= 3600, "invalid_argument", 422)
        self.quote_ttl_seconds = quote_ttl_seconds
        self.fault_hook = fault_hook

    def _now(self):
        value = self.clock()
        require(type(value) in (int, float) and math.isfinite(value), "clock_unavailable", 503)
        return value

    def _fault(self, stage):
        if self.fault_hook is not None:
            self.fault_hook(stage)

    @guarded
    def seed_snapshot(self, db, policy_text, actors):
        """Trusted setup only: raw source-shaped facts, never evaluation answers."""
        require(hashlib.sha256(policy_text.encode()).hexdigest() == POLICY_SHA256, "unsupported_policy")
        self.repository.initialize()
        with self.repository.transaction(self.workspace, write=True) as tx:
            require(tx.get("policy", "active") is None, "workspace_already_initialized")
            tx.insert("policy", "active", {"policy_version": POLICY_VERSION, "sha256": POLICY_SHA256, "text": policy_text, "active": True})
            for uid, user in sorted(db["users"].items()):
                require(uid == user["user_id"], "invalid_source")
                tx.insert("profile", uid, {"user_id": uid, "payment_methods": deepcopy(user["payment_methods"])}, owner_id=uid)
            for rid, reservation in sorted(db["reservations"].items()):
                require(rid == reservation["reservation_id"] and reservation["user_id"] in db["users"], "invalid_source")
                tx.insert("reservation", rid, deepcopy(reservation), owner_id=reservation["user_id"])
            for number, flight in sorted(db["flights"].items()):
                require(number == flight["flight_number"], "invalid_source")
                for day, slot in sorted(flight["dates"].items()):
                    value = {key: deepcopy(flight[key]) for key in ("flight_number", "origin", "destination", "scheduled_departure_time_est", "scheduled_arrival_time_est")}
                    value.update(deepcopy(slot))
                    value["date"] = day
                    tx.insert("flight", flight_key(number, day), value)
            for actor_id, member in actors.items():
                identifier(actor_id)
                require(member["role"] in {"traveler", "operator", "viewer"}, "invalid_argument", 422)
                owner = member.get("owner_id")
                require(member["role"] != "traveler" or owner in db["users"], "invalid_source")
                tx.put_member(actor_id, member["role"], owner_id=owner, active=True)

    def _member(self, tx, actor, roles=None):
        require(isinstance(actor, Actor), "access_denied", 403)
        member = tx.member(actor.user_id)
        require(member is not None and member["active"], "access_denied", 403)
        if roles:
            require(member["role"] in roles, "access_denied", 403)
        if member["role"] == "traveler":
            owner = member.get("owner_id")
            # None means an unfiltered repository list, never a traveler scope.
            # Recheck this invariant at every operation, including after setup
            # or a trusted membership update; malformed identity must fail shut.
            require(isinstance(owner, str) and 0 < len(owner) <= 128
                    and owner == owner.strip()
                    and not any(ord(char) < 32 or ord(char) == 127 for char in owner),
                    "access_denied", 403)
            profile = tx.get("profile", owner)
            require(profile is not None and profile["owner_id"] == owner
                    and profile["data"].get("user_id") == owner,
                    "access_denied", 403)
        return member

    def _reservation(self, tx, member, reservation_id, *, operator=False):
        row = tx.get("reservation", identifier(reservation_id))
        require(row is not None and (row["owner_id"] == member["owner_id"] or (operator and member["role"] == "operator")), "access_denied", 403)
        return row

    def _request(self, tx, member, request_id, *, operator=True):
        row = tx.get("request", identifier(request_id))
        require(row is not None and (row["owner_id"] == member["owner_id"] or (operator and member["role"] == "operator")), "access_denied", 403)
        return row

    def _policy(self, tx):
        row = tx.get("policy", "active")
        require(row is not None and row["data"].get("active"), "policy_unavailable")
        value = row["data"]
        require(value["policy_version"] == POLICY_VERSION and value["sha256"] == POLICY_SHA256 and hashlib.sha256(value["text"].encode()).hexdigest() == POLICY_SHA256, "policy_unavailable")
        return row

    def _evidence(self, policy, *, cabin=False):
        text = policy["data"]["text"]
        lines = [
            "Before taking any actions that update the booking database (booking, modifying flights, editing baggage, changing cabin class, or updating passenger information), you must list the action details and obtain explicit user confirmation (yes) to proceed.",
            "- Basic economy flights cannot be modified.",
            "- Other reservations can be modified without changing the origin, destination, and trip type.",
            "- Some flight segments can be kept, but their prices will not be updated based on the current price.",
            "- If the flights are changed, the user needs to provide a single gift card or credit card for payment or refund method. The payment method must already be in user profile for safety reasons.",
        ]
        if cabin:
            lines += [
                "- Cabin cannot be changed if any flight in the reservation has already been flown.",
                "- Cabin class must remain the same across all the flights in the same reservation; changing cabin for just one flight segment is not possible.",
                "- If the price after cabin change is higher than the original price, the user is required to pay for the difference.",
                "- If the price after cabin change is lower than the original price, the user is should be refunded the difference.",
            ]
        result = []
        for line in lines:
            require(text.count(line) == 1, "policy_unavailable")
            start = text.index(line)
            result.append({"evidence_id": f"policy:{POLICY_SHA256[:12]}:{start}-{start + len(line)}", "source_sha256": POLICY_SHA256, "policy_version": POLICY_VERSION, "char_start": start, "char_end": start + len(line), "text": line})
        return result

    def _projection(self, tx, row, member):
        value = row["data"]
        result = {key: deepcopy(value[key]) for key in ("reservation_id", "origin", "destination", "flight_type", "cabin", "flights", "total_baggages", "nonfree_baggages", "insurance")}
        result.update(version=row["version"], party_size=len(value["passengers"]), passengers=[{k: p[k] for k in ("first_name", "last_name")} for p in value["passengers"]])
        if member["role"] == "traveler":
            methods = tx.get("profile", row["owner_id"])["data"]["payment_methods"]
            result["payment_methods"] = [{"id": key, "source": item["source"], **({"balance_cents": cents(item["amount"])} if item["source"] == "gift_card" else {})} for key, item in sorted(methods.items()) if item["source"] in KINDS]
        return result

    @guarded
    def session(self, actor):
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor)
            return {"user_id": actor.user_id, "workspace": self.workspace, "role": member["role"], "owner_id": member["owner_id"], "runtime_mode": "deterministic_business_only"}

    @guarded
    def list_reservations(self, actor):
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {"traveler", "operator"})
            rows = tx.list("reservation", owner_id=member["owner_id"] if member["role"] == "traveler" else None, limit=100)
            return {"items": [self._projection(tx, row, member) for row in rows]}

    @guarded
    def get_reservation(self, actor, reservation_id):
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {"traveler", "operator"})
            return self._projection(tx, self._reservation(tx, member, reservation_id, operator=True), member)

    @guarded
    def create_request(self, actor, reservation_id, text=""):
        require(isinstance(text, str) and len(text) <= 12000, "invalid_argument", 422)
        with self.repository.transaction(self.workspace, write=True) as tx:
            member = self._member(tx, actor, {"traveler"})
            reservation = self._reservation(tx, member, reservation_id)
            request_id = uuid4().hex
            value = {"request_id": request_id, "reservation_id": reservation_id, "revision": 1, "state": "open", "text": text, "quote_id": None, "owner_id": reservation["owner_id"], "owner_actor_id": actor.user_id}
            tx.insert("request", request_id, value, owner_id=reservation["owner_id"])
            return value

    @guarded
    def get_request(self, actor, request_id):
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {"traveler", "operator"})
            return self._request(tx, member, request_id)["data"]

    @guarded
    def supplement(self, actor, request_id, revision, text):
        require(type(revision) is int and revision > 0 and isinstance(text, str) and 0 < len(text.strip()) <= 12000, "invalid_argument", 422)
        with self.repository.transaction(self.workspace, write=True) as tx:
            member = self._member(tx, actor, {"traveler"})
            row = self._request(tx, member, request_id, operator=False)
            value = deepcopy(row["data"])
            require(value["revision"] == revision, "stale_revision")
            require(value["state"] != "closed", "already_committed")
            require(len(value["text"]) + len(text) + 1 <= 24000, "request_text_limit", 422)
            value.update(revision=revision + 1, text=value["text"] + "\n" + text, quote_id=None, state="open")
            tx.update("request", request_id, value, row["version"])
            return value

    @staticmethod
    def _day(value):
        require(isinstance(value, str), "invalid_argument", 422)
        try:
            parsed = date.fromisoformat(value)
            require(parsed.isoformat() == value, "invalid_argument", 422)
            return parsed
        except ValueError:
            raise AirlineError("invalid_argument", 422) from None

    @staticmethod
    def _future(flight):
        try:
            return flight["status"] == "available" and datetime.fromisoformat(flight["date"] + "T" + flight["scheduled_departure_time_est"]) > SCENARIO
        except (ValueError, KeyError, TypeError):
            return False

    def _shape(self, reservation):
        require(reservation["flight_type"] == "one_way" and len(reservation["flights"]) == 1 and 1 <= len(reservation["passengers"]) <= 5, "unsupported_itinerary")

    @guarded
    def search_flights(self, actor, request_id, target_date=None, cabin=None, limit=10):
        require(type(limit) is int and 1 <= limit <= 20, "invalid_argument", 422)
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {"traveler", "operator"})
            request = self._request(tx, member, request_id)["data"]
            reservation = self._reservation(tx, member, request["reservation_id"], operator=True)["data"]
            self._shape(reservation)
            if target_date is None:
                return {"status": "needs_info", "missing": ["target_date"], "items": []}
            self._day(target_date)
            cabin = cabin or reservation["cabin"]
            require(cabin in CABINS | {"basic_economy"}, "unsupported_cabin")
            items = []
            # Bounded stable pages; never silently omit later flight IDs.
            flight_rows = []
            after_id = None
            for _ in range(20):
                page = tx.list("flight", limit=1000, after_id=after_id)
                flight_rows.extend(page)
                if len(page) < 1000:
                    break
                after_id = page[-1]["id"]
            else:
                raise AirlineError("search_capacity_exceeded", 503)
            for row in flight_rows:
                value = row["data"]
                if value["date"] != target_date or (value["origin"], value["destination"]) != (reservation["origin"], reservation["destination"]) or not self._future(value):
                    continue
                available = value["available_seats"].get(cabin, 0)
                if type(available) is not int or available < len(reservation["passengers"]):
                    continue
                items.append({"flight_number": value["flight_number"], "date": value["date"], "cabin": cabin, "price_cents": cents(value["prices"][cabin]), "available_seats": available, "version": row["version"], "origin": value["origin"], "destination": value["destination"]})
            items.sort(key=lambda value: (value["price_cents"], value["flight_number"]))
            return {"status": "ok" if items else "empty", "missing": [], "items": items[:limit]}

    def _terms(self, tx, reservation_row, number, day, cabin, payment_id):
        reservation = reservation_row["data"]
        self._shape(reservation)
        self._day(day)
        old = reservation["flights"][0]
        changed_flight = (number, day) != (old["flight_number"], old["date"])
        if reservation["cabin"] == "basic_economy" and changed_flight:
            raise AirlineError("policy_denied")
        require(cabin in CABINS, "unsupported_cabin")
        require(reservation["cabin"] in CABINS, "unsupported_cabin")
        require(changed_flight or cabin != reservation["cabin"], "no_change")
        old_id, new_id = flight_key(old["flight_number"], old["date"]), flight_key(number, day)
        rows = {key: tx.get("flight", key) for key in sorted({old_id, new_id})}
        require(all(rows.values()), "flight_unavailable")
        require(all(self._future(row["data"]) for row in rows.values()), "flight_unavailable")
        target = rows[new_id]["data"]
        require((target["origin"], target["destination"]) == (reservation["origin"], reservation["destination"]), "policy_denied")
        require((old["origin"], old["destination"]) == (reservation["origin"], reservation["destination"]), "invalid_source")
        n = len(reservation["passengers"])
        old_price, price = cents(old["price"]), cents(target["prices"][cabin])
        require(old_price >= 0 and price >= 0, "invalid_money")
        # Historical booking price, never the current quote on the old flight.
        delta = (price - old_price) * n
        changes = defaultdict(lambda: defaultdict(int))
        changes[old_id][reservation["cabin"]] += n
        changes[new_id][cabin] -= n
        for key, cabins in changes.items():
            for selected, difference in cabins.items():
                available = rows[key]["data"]["available_seats"].get(selected)
                require(type(available) is int and available >= 0, "invalid_inventory")
                require(available + difference >= 0, "insufficient_seats")
        profile = tx.get("profile", reservation_row["owner_id"])
        require(profile is not None, "invalid_source")
        method = profile["data"]["payment_methods"].get(identifier(payment_id))
        require(method is not None and method["source"] in KINDS and method["id"] == payment_id, "invalid_payment")
        if method["source"] == "gift_card":
            require(cents(method["amount"]) >= max(0, delta), "insufficient_funds")
        policy = self._policy(tx)
        return {"old": old, "rows": rows, "old_id": old_id, "new_id": new_id, "profile": profile, "method": method, "policy": policy, "delta": delta, "old_price": old_price, "price": price, "n": n, "changes": changes}

    @guarded
    def quote_change(self, actor, request_id, revision, target_flight_number, target_date, cabin, payment_id):
        require(type(revision) is int and revision > 0, "invalid_argument", 422)
        identifier(target_flight_number)
        with self.repository.transaction(self.workspace, write=True) as tx:
            member = self._member(tx, actor, {"traveler"})
            request_row = self._request(tx, member, request_id, operator=False)
            request = deepcopy(request_row["data"])
            require(request["revision"] == revision, "stale_revision")
            require(request["state"] != "closed", "already_committed")
            reservation = self._reservation(tx, member, request["reservation_id"])
            terms = self._terms(tx, reservation, target_flight_number, target_date, cabin, payment_id)
            now = self._now()
            quote_id = uuid4().hex
            old = terms["old"]
            payload = {
                "quote_id": quote_id, "request_id": request_id, "request_revision": revision,
                "reservation_id": request["reservation_id"], "owner_id": reservation["owner_id"], "owner_actor_id": request["owner_actor_id"],
                "old_flight": {key: old[key] for key in ("flight_number", "date", "origin", "destination")},
                "new_flight": {"flight_number": target_flight_number, "date": target_date, "cabin": cabin, "origin": reservation["data"]["origin"], "destination": reservation["data"]["destination"]},
                "party_size": terms["n"], "old_fare_cents": terms["old_price"], "new_fare_cents": terms["price"], "delta_cents": terms["delta"],
                "payment_id": payment_id, "payment_kind": terms["method"]["source"], "currency": "BENCHMARK_DOLLARS", "created_at": now, "expires_at": now + self.quote_ttl_seconds,
                "policy_version": POLICY_VERSION, "policy_sha256": POLICY_SHA256, "host_rule_version": HOST_RULE_VERSION,
                "read_versions": {"reservation": reservation["version"], "profile": terms["profile"]["version"], "policy": terms["policy"]["version"], "flights": {key: row["version"] for key, row in terms["rows"].items()}},
                "evidence": self._evidence(terms["policy"], cabin=cabin != reservation["data"]["cabin"]),
            }
            payload["old_flight"]["cabin"] = reservation["data"]["cabin"]
            value = {"quote_id": quote_id, "request_id": request_id, "status": "awaiting_confirmation", "digest": canonical_digest(payload), "expires_at": payload["expires_at"], "proposal": payload}
            tx.insert("quote", quote_id, value, owner_id=reservation["owner_id"])
            request.update(quote_id=quote_id, state="proposal_ready")
            tx.update("request", request_id, request, request_row["version"])
            tx.audit("proposal_created", {"request_id": request_id, "quote_id": quote_id, "revision": revision})
            return value

    def _quote(self, tx, member, quote_id):
        row = tx.get("quote", identifier(quote_id))
        require(row is not None and (row["owner_id"] == member["owner_id"] or member["role"] == "operator"), "access_denied", 403)
        require(row["data"]["digest"] == canonical_digest(row["data"]["proposal"]), "digest_mismatch")
        return row

    def _active_quote(self, tx, row):
        value, proposal = row["data"], row["data"]["proposal"]
        require(value["status"] != "committed", "already_committed")
        require(self._now() < proposal["expires_at"], "quote_expired")
        request_row = tx.get("request", proposal["request_id"])
        require(request_row is not None and request_row["data"]["revision"] == proposal["request_revision"] and request_row["data"]["quote_id"] == value["quote_id"], "stale_quote")
        require(proposal["host_rule_version"] == HOST_RULE_VERSION, "stale_quote")
        return request_row

    @guarded
    def get_quote(self, actor, quote_id):
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {"traveler", "operator"})
            return self._quote(tx, member, quote_id)["data"]

    @guarded
    def confirm(self, actor, quote_id, digest):
        with self.repository.transaction(self.workspace, write=True) as tx:
            member = self._member(tx, actor, {"traveler"})
            row = self._quote(tx, member, quote_id)
            require(digest == row["data"]["digest"], "digest_mismatch")
            self._active_quote(tx, row)
            existing = tx.get("confirmation", quote_id)
            if existing:
                require(existing["data"]["digest"] == digest and existing["data"]["actor_id"] == actor.user_id, "digest_mismatch")
                return existing["data"]
            value = {"quote_id": quote_id, "digest": digest, "status": "confirmed", "actor_id": actor.user_id, "confirmed_at": self._now()}
            tx.insert("confirmation", quote_id, value, owner_id=row["owner_id"])
            quote = deepcopy(row["data"])
            quote["status"] = "consented"
            tx.update("quote", quote_id, quote, row["version"])
            tx.audit("proposal_confirmed", {"quote_id": quote_id, "request_id": quote["request_id"]})
            return value

    @guarded
    def submit(self, actor, quote_id, digest, idempotency_key):
        identifier(idempotency_key)
        with self.repository.transaction(self.workspace, write=True) as tx:
            member = self._member(tx, actor, {"operator"})
            operation = tx.operation(idempotency_key)
            if operation:
                require(operation["actor_id"] == actor.user_id, "access_denied", 403)
                require(operation["quote_id"] == quote_id and operation["digest"] == digest, "idempotency_conflict")
                receipt = tx.get("receipt", operation["receipt_id"])
                require(receipt is not None, "storage_unavailable", 503)
                return {**receipt["data"], "replayed": True}
            row = self._quote(tx, member, quote_id)
            require(digest == row["data"]["digest"], "digest_mismatch")
            request_row = self._active_quote(tx, row)
            payload = row["data"]["proposal"]
            consent = tx.get("confirmation", quote_id)
            require(consent is not None and consent["data"]["digest"] == digest, "confirmation_required")
            owner_member = tx.member(consent["data"]["actor_id"])
            require(owner_member is not None and owner_member["active"] and owner_member["role"] == "traveler" and owner_member["owner_id"] == payload["owner_id"], "confirmation_required")
            reservation = tx.get("reservation", payload["reservation_id"])
            require(reservation is not None and reservation["owner_id"] == payload["owner_id"], "stale_quote")
            goal = payload["new_flight"]
            terms = self._terms(tx, reservation, goal["flight_number"], goal["date"], goal["cabin"], payload["payment_id"])
            versions = {"reservation": reservation["version"], "profile": terms["profile"]["version"], "policy": terms["policy"]["version"], "flights": {key: value["version"] for key, value in terms["rows"].items()}}
            require(versions == payload["read_versions"] and terms["delta"] == payload["delta_cents"] and terms["n"] == payload["party_size"], "stale_quote")

            changed = deepcopy(reservation["data"])
            changed["cabin"] = goal["cabin"]
            changed["flights"] = [{key: goal[key] for key in ("flight_number", "date", "origin", "destination")} | {"price": source_amount(terms["price"])}]
            changed["payment_history"].append({"payment_id": payload["payment_id"], "amount": source_amount(terms["delta"])})
            tx.update("reservation", payload["reservation_id"], changed, reservation["version"])
            self._fault("after_reservation")
            for key, cabin_changes in sorted(terms["changes"].items()):
                inventory = terms["rows"][key]
                value = deepcopy(inventory["data"])
                for cabin, delta in cabin_changes.items():
                    value["available_seats"][cabin] += delta
                tx.update("flight", key, value, inventory["version"])
            self._fault("after_inventory")
            if terms["method"]["source"] == "gift_card":
                profile = terms["profile"]
                value = deepcopy(profile["data"])
                value["payment_methods"][payload["payment_id"]]["amount"] = source_amount(cents(terms["method"]["amount"]) - terms["delta"])
                tx.update("profile", payload["owner_id"], value, profile["version"])
            self._fault("after_payment")
            receipt_id = uuid4().hex
            committed_at = self._now()
            require(committed_at < payload["expires_at"], "quote_expired")
            tx.insert("ledger", receipt_id, {"receipt_id": receipt_id, "reservation_id": payload["reservation_id"], "payment_id": payload["payment_id"], "signed_amount_cents": terms["delta"], "currency": payload["currency"], "external_payment_executed": False}, owner_id=payload["owner_id"])
            self._fault("after_ledger")
            receipt = {"receipt_id": receipt_id, "quote_id": quote_id, "request_id": payload["request_id"], "reservation_id": payload["reservation_id"], "owner_id": payload["owner_id"], "signed_delta_cents": terms["delta"], "payment_id": payload["payment_id"], "status": "committed", "committed_at": committed_at, "replayed": False}
            tx.insert("receipt", receipt_id, receipt, owner_id=payload["owner_id"])
            tx.add_operation(idempotency_key, actor.user_id, quote_id, digest, receipt_id)
            quote = deepcopy(row["data"])
            quote.update(status="committed", receipt_id=receipt_id)
            tx.update("quote", quote_id, quote, row["version"])
            request = deepcopy(request_row["data"])
            request.update(state="closed", receipt_id=receipt_id)
            tx.update("request", payload["request_id"], request, request_row["version"])
            tx.audit("booking_committed", {"request_id": payload["request_id"], "quote_id": quote_id, "receipt_id": receipt_id, "signed_delta_cents": terms["delta"]})
            self._fault("before_commit")
        self._fault("after_commit")
        return receipt

    def _receipt_access(self, tx, member, receipt_id):
        row = tx.get("receipt", identifier(receipt_id))
        require(row is not None and (row["owner_id"] == member["owner_id"] or member["role"] == "operator"), "access_denied", 403)
        return row["data"]

    @guarded
    def get_receipt(self, actor, receipt_id):
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {"traveler", "operator"})
            return self._receipt_access(tx, member, receipt_id)

    @guarded
    def receipt_for_quote(self, actor, quote_id):
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {"traveler", "operator"})
            quote = self._quote(tx, member, quote_id)["data"]
            receipt = self._receipt_access(tx, member, quote["receipt_id"]) if quote.get("receipt_id") else None
            return {"status": "committed" if receipt else "pending", "receipt": receipt}

    @guarded
    def policy_evidence(self, actor):
        with self.repository.transaction(self.workspace) as tx:
            self._member(tx, actor, {"traveler", "operator"})
            return {"policy_version": POLICY_VERSION, "source_sha256": POLICY_SHA256, "items": self._evidence(self._policy(tx), cabin=True)}
