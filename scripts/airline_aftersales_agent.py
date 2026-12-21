"""Bound and persist one read-only aftersales graph run for a traveler."""

from collections.abc import Callable
from copy import deepcopy
import json
from threading import BoundedSemaphore
import time

from airline_aftersales import _CHANGE_REJECTIONS
from support_workbench.airline.aftersales_model import AftersalesFixture
from support_workbench.airline.aftersales_run_store import AftersalesRunStore, initialize_aftersales_runs
from support_workbench.airline.cancellation import _evidence
from support_workbench.airline.contracts import AirlineError
from support_workbench.airline.service import canonical_digest, guarded, require


MAX_MODELS, MAX_TOOLS, RUN_SECONDS = 5, 4, 12
_TARGET_FIELDS = ("target_date", "flight_number", "cabin")
_ALTERNATIVE_CODES = {"flight_unavailable", "insufficient_seats", "no_change"}
_STOP_CODES = {
    "aftersales_deadline", "aftersales_budget_exhausted", "aftersales_invalid_tool_arguments",
    "aftersales_tool_not_applicable", "aftersales_duplicate_tool", "aftersales_invalid_delivery",
    "illegal_tool", "invalid_action", "graph_step_limit",
}
_SYSTEM = (
    "Compare using the host-bound traveler's reservation. Choose one read-only tool at a time. "
    "Base decisions on actual feedback. Never invent a date, flight, cabin or cancellation reason. "
    "The host alone prepares a chosen quote, creates reviews, confirms or submits."
)
_STOP_MESSAGE = "本轮查询未完成。可以重新发起比较。"


def _stop(reason):
    return {"state": "stopped", "stop_reason": reason, "comparison": None, "alternatives": [],
            "action": {"type": "answer", "message": _STOP_MESSAGE}}


class _ReadOnlyTools:
    def __init__(self, service, actor, reservation_id, reservation_version, fields):
        self.service = service
        self.actor = actor
        self.reservation_id = reservation_id
        self.reservation_version = reservation_version
        self.fields = fields
        self.results = {}
        self._reads = {}

    def _observe(self, tx, kind, entity_id):
        row = tx.get(kind, entity_id)
        stamp = row["version"] if row else None
        key = kind, entity_id
        require(self._reads.setdefault(key, stamp) == stamp, "stale_state")

    def _change(self, tx, member, reservation, fields):
        date, number, cabin = (fields.get(key) for key in _TARGET_FIELDS)
        if date and number:
            self._observe(tx, "flight", f"{number}@{date}")
        try:
            return self.service._preview_change(tx, member, reservation, date, number, cabin)
        except AirlineError as error:
            if error.code in _CHANGE_REJECTIONS or (error.code == "invalid_argument" and fields.get("target_date")):
                return {"status": "rejected", "code": "invalid_date" if error.code == "invalid_argument" else error.code}
            raise

    def _alternatives(self, tx, member, reservation, day, cabin):
        order = reservation["data"]
        try:
            self.service._shape(order)
            self.service._day(day)
        except AirlineError as error:
            if error.code in _CHANGE_REJECTIONS or error.code == "invalid_argument":
                return {"status": "empty", "items": []}
            raise
        if order["cabin"] == "basic_economy" or cabin == "basic_economy":
            return {"status": "empty", "items": []}

        candidates, cursor = [], None
        for _ in range(20):
            page = tx.list("flight", after_id=cursor, limit=1000)
            for row in page:
                flight = row["data"]
                if (flight["date"], flight["origin"], flight["destination"]) != (
                    day, order["origin"], order["destination"],
                ):
                    continue
                estimate = self._change(tx, member, reservation, {
                    "target_date": day, "flight_number": flight["flight_number"], "cabin": cabin,
                })
                if estimate["status"] == "available":
                    candidates.append({key: estimate[key] for key in
                                       ("flight_number", "cabin", "available_seats", "delta_cents")} | {"date": day})
            if len(page) < 1000:
                break
            cursor = page[-1]["id"]
        else:
            raise AirlineError("search_capacity_exceeded", 503)
        candidates.sort(key=lambda row: (row["delta_cents"], row["flight_number"]))
        return {"status": "available" if candidates else "empty", "items": candidates[:3]}

    def call(self, name, args):
        require(name not in self.results, "aftersales_duplicate_tool")
        with self.service.repository.transaction(self.service.workspace) as tx:
            member = self.service._member(tx, self.actor, {"traveler"})
            row = self.service._reservation(tx, member, self.reservation_id)
            require(row["version"] == self.reservation_version, "stale_state")
            self._observe(tx, "policy", "active")
            self._observe(tx, "profile", row["owner_id"])
            for flight in row["data"]["flights"]:
                self._observe(tx, "flight", f'{flight["flight_number"]}@{flight["date"]}')
            result = self._invoke(tx, member, row, name, args)
        self.results[name] = result
        return result

    def _invoke(self, tx, member, row, name, args):
        if name == "check_cancellation":
            require(args == self._expected(("reason",)), "aftersales_invalid_tool_arguments")
            return self.service._cancellation_preview(tx, row, args.get("reason"))
        elif name == "preview_change":
            require(args == self._expected(_TARGET_FIELDS), "aftersales_invalid_tool_arguments")
            return self._change(tx, member, row, args)
        elif name == "find_alternatives":
            require(args == self._expected(("target_date", "cabin")) and "target_date" in args,
                    "aftersales_invalid_tool_arguments")
            change = self.results.get("preview_change", {})
            require(change.get("code") in _ALTERNATIVE_CODES or "flight_number" in change.get("missing", []),
                    "aftersales_tool_not_applicable")
            return self._alternatives(tx, member, row, args["target_date"], args.get("cabin"))
        elif name == "read_cancellation_policy":
            require(args == {}, "aftersales_invalid_tool_arguments")
            require(self.results.get("check_cancellation", {}).get("status") == "needs_review",
                    "aftersales_tool_not_applicable")
            return {"status": "available", "evidence": _evidence(self.service._policy(tx))}
        else:
            raise AirlineError("illegal_tool")

    def _expected(self, keys):
        return {key: self.fields[key] for key in keys if self.fields.get(key) is not None}

    def delivery(self, action):
        change, cancellation = self.results.get("preview_change"), self.results.get("check_cancellation")
        require(change is not None and cancellation is not None, "aftersales_invalid_delivery")
        needs_info = any(item["status"] == "needs_info" for item in (change, cancellation))
        require(action["type"] == ("needs_info" if needs_info else "answer"), "aftersales_invalid_delivery")
        evidence = self.results.get("read_cancellation_policy")
        if evidence:
            cancellation = {**cancellation, "evidence": evidence["evidence"]}
        return {
            "state": action["type"], "stop_reason": None, "action": action,
            "comparison": {
                "reservation_id": self.reservation_id, "reservation_version": self.reservation_version,
                "change": change, "cancellation": cancellation,
            },
            "alternatives": self.results.get("find_alternatives", {}).get("items", []),
        }

    def dependencies(self):
        return [[kind, entity_id, version] for (kind, entity_id), version in self._reads.items()]


class AftersalesAgent:
    run_seconds = RUN_SECONDS

    def __init__(self, service, *, model_factory: Callable = AftersalesFixture):
        self.service = service
        self.model_factory = model_factory
        self.slots = BoundedSemaphore(2)

    def _authorize_run(self, tx, actor, record):
        member = self.service._member(tx, actor, {"traveler"})
        require(record is not None, "aftersales_run_not_found", 404)
        require(record["owner_id"] == member["owner_id"]
                and record["data"]["actor_id"] == actor.user_id, "access_denied", 403)
        data = record["data"]
        reservation = self.service._reservation(tx, member, data["reservation_id"])
        require(reservation["version"] == data["reservation_version"], "stale_state")
        if data.get("read_versions"):
            self._check_dependencies(tx, data["read_versions"])
        return data

    @staticmethod
    def _check_dependencies(tx, versions):
        for kind, entity_id, version in versions:
            row = tx.get(kind, entity_id)
            require((row["version"] if row else None) == version, "stale_state")

    def _view(self, run_id, value):
        result = value["result"]
        if result is None:
            require(time.time() >= value["expires_at"], "aftersales_run_in_progress")
            result = {**_stop("aftersales_deadline"), "counters": None, "trace": []}
        return {"run_id": run_id, "fields": value["fields"], **result}

    @guarded
    def get(self, actor, run_id):
        with self.service.repository.transaction(self.service.workspace) as tx:
            value = self._authorize_run(tx, actor, AftersalesRunStore(tx).get(run_id))
            return self._view(run_id, value)

    @guarded
    def start(self, actor, reservation_id, run_id, fields):
        workspace = self.service.workspace
        slot_acquired = False
        try:
            with self.service.repository.transaction(workspace, write=True) as tx:
                member = self.service._member(tx, actor, {"traveler"})
                reservation = self.service._reservation(tx, member, reservation_id)
                store = AftersalesRunStore(tx)
                existing = store.get(run_id)
                if existing is not None:
                    current = self._authorize_run(tx, actor, existing)
                    require(current["reservation_id"] == reservation_id and current["fields"] == fields,
                            "idempotency_conflict")
                    return self._view(run_id, current)
                slot_acquired = self.slots.acquire(blocking=False)
                require(slot_acquired, "aftersales_busy", 429)
                value = {"actor_id": actor.user_id, "reservation_id": reservation_id, "fields": fields,
                         "reservation_version": reservation["version"], "expires_at": time.time() + self.run_seconds,
                         "result": None}
                store.insert(run_id, reservation["owner_id"], value)
            result, versions = self._run(actor, value)
            with self.service.repository.transaction(workspace, write=True) as tx:
                store = AftersalesRunStore(tx)
                record = store.get(run_id)
                self._authorize_run(tx, actor, record)
                if result["comparison"] is not None and time.time() >= record["data"]["expires_at"]:
                    result = {**result, **_stop("aftersales_deadline")}
                    versions = []
                self._check_dependencies(tx, versions)
                require(record["data"]["result"] is None, "stale_state")
                revised = {**record["data"], "result": result, "read_versions": versions}
                require(store.update(run_id, revised, record["version"]), "stale_state")
                return self._view(run_id, revised)
        finally:
            if slot_acquired:
                self.slots.release()

    def _run(self, actor, value):
        trace, counters = [], {"model_calls": 0, "tool_calls": 0}
        deadline = time.monotonic() + self.run_seconds

        def remaining():
            require(time.monotonic() < deadline and time.time() < value["expires_at"], "aftersales_deadline")

        def reserve(kind, limit):
            remaining()
            require(counters[kind] < limit, "aftersales_budget_exhausted")
            counters[kind] += 1

        try:
            from support_workbench.airline.aftersales_graph import run_aftersales_graph

            model = self.model_factory()
            tools = _ReadOnlyTools(self.service, actor, value["reservation_id"],
                                   value["reservation_version"], value["fields"])

            def model_call(messages, definitions):
                reserve("model_calls", MAX_MODELS)
                return model(deepcopy(messages), definitions)

            def tool_call(name, arguments, _call_id):
                reserve("tool_calls", MAX_TOOLS)
                result = tools.call(name, arguments)
                event = {"tool": name, "status": result["status"], "model_step": counters["model_calls"]}
                if result.get("code"):
                    event["code"] = result["code"]
                trace.append(event)
                return result

            request = [{"role": "system", "content": _SYSTEM},
                       {"role": "user", "content": json.dumps(value["fields"], sort_keys=True)}]
            output = run_aftersales_graph(request, model_call, tool_call)
            remaining()
            result, versions = tools.delivery(output["action"]), tools.dependencies()
        except Exception as error:
            code = getattr(error, "code", "")
            if code in {"stale_state", "access_denied"}:
                raise
            result = _stop(code if code in _STOP_CODES else "aftersales_run_failed")
            versions = []
        return {**result, "counters": counters, "trace": trace}, versions
