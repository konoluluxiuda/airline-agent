"""Persistent handoff for an authenticated traveler and an assigned operator."""

import re

from .manual_review_store import ReviewTaskStore
from .service import canonical_digest, flight_key, guarded, identifier, require


_PAGE_SIZE = 20
REVIEW_OUTCOMES = ("needs_airline_confirmation", "manual_followup_required")


class ManualReviewMixin:
    @staticmethod
    def _review_projection(row, actor):
        value = row["data"]
        return {
            "task_id": row["id"],
            "version": row["version"],
            "claimed_by_me": value["claimed_by"] == actor.user_id,
            **{key: item for key, item in value.items() if key != "claimed_by"},
        }

    @staticmethod
    def _review_task(store, member, task_id):
        row = store.get(identifier(task_id))
        require(row is not None and (member["role"] == "operator" or member["owner_id"] == row["owner_id"]),
                "access_denied", 403)
        return row

    def _review_evidence(self, tx, reservation):
        policy = self._policy(tx)["data"]
        order = reservation["data"]
        segments = order["flights"]
        first_flight = None
        if segments:
            first = segments[0]
            current = tx.get("flight", flight_key(first["flight_number"], first["date"]))
            first_flight = {"flight_number": first["flight_number"], "date": first["date"],
                            "status": current["data"]["status"] if current is not None else None}
        return {
            "reservation_status": order.get("status", "booked"), "cabin": order["cabin"],
            "segment_count": len(segments), "first_flight": first_flight,
            "policy_version": policy["policy_version"], "policy_sha256": policy["sha256"],
        }

    def _open_review_task(self, tx, store, task_id, reservation, details):
        row = store.insert(task_id, {
            "reservation_id": reservation["id"], "reservation_version": reservation["version"],
            "evidence": self._review_evidence(tx, reservation),
            "status": "open", "created_at": self._now(), "claimed_by": None, "claimed_at": None,
            "resolved_at": None, "outcome": None, "summary": None,
            **details,
        }, owner_id=reservation["owner_id"])
        event = {"task_id": task_id, "reservation_id": reservation["id"],
                 "reservation_version": reservation["version"], "review_code": details["review_code"]}
        if "quote_id" in details:
            event["quote_id"] = details["quote_id"]
        tx.audit("review_task_created", event)
        return row

    @guarded
    def create_review_task(self, actor, reservation_id, reservation_version, reason=None):
        require(type(reservation_version) is int and reservation_version > 0, "invalid_argument", 422)
        with self.repository.transaction(self.workspace, write=True) as tx:
            member = self._member(tx, actor, {"traveler"})
            reservation = self._reservation(tx, member, reservation_id)
            source = "traveler_requested" if reason is None else "cancellation_review"
            task_id = canonical_digest(["review_task", reservation["owner_id"], reservation_id,
                                        reservation_version, source, reason])[:32]
            store = ReviewTaskStore(tx)
            existing = store.get(task_id)
            if existing is not None:
                return self._review_projection(existing, actor)

            require(reservation["version"] == reservation_version, "stale_state")
            review_code = "traveler_requested"
            if reason is not None:
                preview = self._cancellation_preview(tx, reservation, reason)
                require(preview["status"] == "needs_review", "review_not_required")
                review_code = preview["code"]
            row = self._open_review_task(tx, store, task_id, reservation, {
                "source": source, "reason": reason, "review_code": review_code,
            })
            return self._review_projection(row, actor)

    @guarded
    def request_receipt_review(self, actor, quote_id):
        with self.repository.transaction(self.workspace, write=True) as tx:
            member = self._member(tx, actor, {"traveler", "operator"})
            row = self._quote(tx, member, quote_id)
            quote = row["data"]
            proposal = quote["proposal"]
            reservation_id = proposal["reservation_id"]
            if quote.get("receipt_id") or quote["status"] == "committed":
                receipt = tx.get("receipt", quote["receipt_id"]) if quote.get("receipt_id") else None
                require(receipt is not None and receipt["owner_id"] == row["owner_id"]
                        and receipt["data"]["quote_id"] == quote_id
                        and receipt["data"]["reservation_id"] == reservation_id
                        and receipt["data"]["status"] == "committed", "storage_unavailable", 503)
                return {"status": "committed", "receipt": receipt["data"], "task": None}

            confirmation = tx.get("confirmation", quote_id)
            require(confirmation is not None and confirmation["owner_id"] == row["owner_id"]
                    and confirmation["data"]["quote_id"] == quote_id
                    and confirmation["data"]["digest"] == quote["digest"]
                    and confirmation["data"]["status"] == "confirmed", "confirmation_required")
            reservation = self._reservation(tx, member, reservation_id, operator=True)
            require(reservation["owner_id"] == row["owner_id"] == proposal["owner_id"],
                    "storage_unavailable", 503)

            task_id = canonical_digest(["receipt_review", quote_id])[:32]
            store = ReviewTaskStore(tx)
            task = store.get(task_id)
            if task is None:
                task = self._open_review_task(tx, store, task_id, reservation, {
                    "source": "receipt_review", "reason": None, "review_code": "receipt_pending",
                    "quote_id": quote_id, "quote_status": self._quote_for_display(tx, row)["status"],
                    "quote_reservation_version": proposal["read_versions"]["reservation"],
                })
            return {"status": "pending_review", "receipt": None, "task": self._review_projection(task, actor)}

    @guarded
    def list_review_tasks(self, actor, after_id=None):
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {"traveler", "operator"})
            owner_id = member["owner_id"] if member["role"] == "traveler" else None
            rows = ReviewTaskStore(tx).list(owner_id=owner_id, limit=_PAGE_SIZE + 1, after_id=after_id)
            items = rows[:_PAGE_SIZE]
            next_after_id = items[-1]["id"] if len(rows) > _PAGE_SIZE else None
            return {"items": [self._review_projection(row, actor) for row in items],
                    "next_after_id": next_after_id}

    @guarded
    def get_review_task(self, actor, task_id):
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {"traveler", "operator"})
            return self._review_projection(self._review_task(ReviewTaskStore(tx), member, task_id), actor)

    @guarded
    def claim_review_task(self, actor, task_id, version):
        require(type(version) is int and version > 0, "invalid_argument", 422)
        with self.repository.transaction(self.workspace, write=True) as tx:
            member = self._member(tx, actor, {"operator"})
            store = ReviewTaskStore(tx)
            row = self._review_task(store, member, task_id)
            value = row["data"]
            if value["claimed_by"] == actor.user_id and version <= row["version"]:
                return self._review_projection(row, actor)
            require(value["claimed_by"] in {None, actor.user_id}, "review_claimed_by_other")
            require(value["status"] == "open" and row["version"] == version, "stale_state")
            updated = store.update(task_id, {**value, "status": "claimed", "claimed_by": actor.user_id,
                                             "claimed_at": self._now()}, version)
            tx.audit("review_task_claimed", {"task_id": task_id, "version": updated["version"]})
            return self._review_projection(updated, actor)

    @guarded
    def request_notice(self, actor, task_id, version):
        require(type(version) is int and version > 0, "invalid_argument", 422)
        with self.repository.transaction(self.workspace, write=True) as tx:
            member = self._member(tx, actor, {"operator"})
            store = ReviewTaskStore(tx)
            row = self._review_task(store, member, task_id)
            task = row["data"]
            require(task["source"] != "receipt_review" and task["claimed_by"] == actor.user_id,
                    "access_denied", 403)
            if task["status"] == "awaiting_traveler" and version == row["version"] - 1:
                return self._review_projection(row, actor)
            require(task["status"] == "claimed" and version == row["version"], "stale_state")
            updated = store.update(task_id, {**task, "status": "awaiting_traveler"}, version)
            tx.audit("review_notice_requested", {"task_id": task_id, "version": updated["version"]})
            return self._review_projection(updated, actor)

    @guarded
    def supply_notice(self, actor, task_id, version, notice_code):
        require(type(version) is int and version > 0 and (
            notice_code is None or isinstance(notice_code, str)
            and re.fullmatch(r"SIM-[A-Z0-9-]{2,32}", notice_code)), "invalid_argument", 422)
        with self.repository.transaction(self.workspace, write=True) as tx:
            member = self._member(tx, actor, {"traveler"})
            store = ReviewTaskStore(tx)
            row = self._review_task(store, member, task_id)
            task = row["data"]
            history = task.get("traveler_notices", [])
            if history and history[-1]["requested_version"] == version:
                require(history[-1]["notice_code"] == notice_code, "stale_state")
                return self._review_projection(row, actor)
            require(task["status"] == "awaiting_traveler" and version == row["version"], "stale_state")
            item = {"requested_version": version, "notice_code": notice_code, "supplied_at": self._now()}
            updated = store.update(task_id, {**task, "status": "claimed", "traveler_notices": [*history, item]}, version)
            tx.audit("review_notice_supplied", {"task_id": task_id, "version": updated["version"]})
            return self._review_projection(updated, actor)

    @guarded
    def resolve_review_task(self, actor, task_id, version, outcome, summary):
        require(type(version) is int and version > 0 and outcome in REVIEW_OUTCOMES, "invalid_argument", 422)
        require(isinstance(summary, str) and 0 < len(summary.strip()) <= 400
                and all(char in "\n\t" or (ord(char) >= 32 and ord(char) != 127) for char in summary),
                "invalid_argument", 422)
        summary = summary.strip()
        with self.repository.transaction(self.workspace, write=True) as tx:
            member = self._member(tx, actor, {"operator"})
            store = ReviewTaskStore(tx)
            row = self._review_task(store, member, task_id)
            value = row["data"]
            require(value["status"] not in {"open", "awaiting_traveler"}, "review_not_claimed")
            require(value["claimed_by"] == actor.user_id, "review_claimed_by_other")
            if value["status"] == "resolved":
                require(version in {row["version"], row["version"] - 1}, "stale_state")
                require(value["outcome"] == outcome and value["summary"] == summary, "review_already_resolved")
                return self._review_projection(row, actor)
            require(row["version"] == version, "stale_state")
            updated = store.update(task_id, {
                **value, "status": "resolved", "resolved_at": self._now(), "outcome": outcome, "summary": summary,
            }, version)
            tx.audit("review_task_resolved", {"task_id": task_id, "version": updated["version"], "outcome": outcome})
            return self._review_projection(updated, actor)
