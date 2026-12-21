"""Dispatch bounded aftersales decisions through an explicitly configured adapter."""

from contextvars import ContextVar
from copy import deepcopy
from datetime import date
import json
import re
import time

from airline_aftersales_agent import (
    AftersalesAgent, MAX_MODELS, MAX_TOOLS, _ReadOnlyTools, _STOP_CODES, _stop,
)
from support_workbench.airline.aftersales_model import tool_definitions
from support_workbench.airline.aftersales_provider import AftersalesDeepSeekAdapter
from support_workbench.airline.aftersales_provider_dispatch import (
    advance_dispatch, initialize_aftersales_provider_runs, list_dispatches, reserve_dispatch,
)
from support_workbench.airline.aftersales_run_store import AftersalesRunStore
from support_workbench.airline.contracts import AirlineError
from support_workbench.airline.deepseek_provider import MODEL, ProviderError
from support_workbench.airline.provider_store import ProviderBudgetError
from support_workbench.airline.repository import StorageError
from support_workbench.airline.service import guarded, require


_FIELDS = ("target_date", "flight_number", "cabin", "reason")
_TOOL_NAMES = frozenset(item["name"] for item in tool_definitions())
_MISSING = {"target_date": "目标出发日期", "flight_number": "目标航班号", "cabin": "目标舱位", "reason": "取消原因"}
_STATUS = {"available", "empty", "needs_info", "needs_review", "rejected", "denied"}
_TOOL_CODES = {
    "unsupported_itinerary", "flight_unavailable", "insufficient_seats", "no_change",
    "outside_booking_window", "policy_denied", "reservation_cancelled", "unsupported_cabin", "invalid_date",
    "cancellation_flight_review", "cancellation_airline_review", "cancellation_insurance_review",
    "cancellation_payment_review", "cancellation_policy_denied",
}
_BUDGET_CAPS = {"provider_attempt_budget", "provider_cost_budget"}
_PROVIDER_STOPS = {
    "aftersales_provider_budget", "aftersales_provider_unknown", "aftersales_provider_rejected",
}
_SYSTEM = (
    "Compare change and cancellation for one host-bound order with the supplied tools. "
    "Obtain both options. Read cancellation evidence if cancellation needs review. "
    "When the requested flight is unavailable, full or unchanged, or flight number is missing, "
    "search alternatives if the user supplied a date. Ask for fields reported missing. "
    "Do not invent dates, flights, cabin, reason, amounts or booking outcomes. "
    "Return one action per step; answer or needs_info ends the run. "
    "The host will render all business facts and apply separate authorization to any action."
)
_STOP_MESSAGES = {
    "aftersales_provider_budget": "本轮分析已达到模拟模型调用或费用上限。",
    "aftersales_provider_unknown": "本轮模型结果未能确认，可按运行 ID 核对。",
    "aftersales_provider_rejected": "本轮模型答复未通过核验，请重新发起分析。",
}


def _validated_fields(value):
    require(type(value) is dict and set(value) <= set(_FIELDS), "invalid_argument", 422)
    fields = {key: value.get(key) for key in _FIELDS}
    day, flight, cabin, reason = (fields[key] for key in _FIELDS)
    if day is not None:
        require(type(day) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day) is not None,
                "invalid_argument", 422)
        try:
            date.fromisoformat(day)
        except ValueError:
            raise AirlineError("invalid_argument", 422) from None
    require(flight is None or (type(flight) is str and re.fullmatch(r"HAT[0-9]{3}", flight) is not None),
            "invalid_argument", 422)
    require(cabin is None or (type(cabin) is str and cabin in {"economy", "business", "basic_economy"}),
            "invalid_argument", 422)
    require(reason is None or (type(reason) is str and reason in {"change_of_plan", "airline_cancelled", "other"}),
            "invalid_argument", 422)
    return fields


def _feedback(name, result):
    """Only allowlisted labels and small counts are exposed to the provider."""
    require(name in _TOOL_NAMES and result["status"] in _STATUS, "aftersales_invalid_delivery")
    projected = {"status": result["status"]}
    if result.get("code") in _TOOL_CODES:
        projected["code"] = result["code"]
    if "missing" in result:
        projected["missing"] = [field for field in result["missing"] if field in _MISSING]
    if name == "find_alternatives":
        projected["alternative_count"] = len(result["items"])
    if name == "read_cancellation_policy":
        projected["evidence_count"] = len(result["evidence"])
    return projected


def _host_message(comparison):
    missing = [label for key, label in _MISSING.items()
               if any(key in comparison[option].get("missing", []) for option in ("change", "cancellation"))]
    review = comparison["cancellation"]["status"] == "needs_review"
    if missing:
        text = "请补充" + "、".join(missing) + "，我可以继续比较。"
    else:
        text = "已按当前订单的工具结果整理退改分析。"
    if review:
        text += "取消资格需要人工核实，可提交人工核验。"
    return text


def _require_followups(tools):
    change = tools.results.get("preview_change", {})
    cancel = tools.results.get("check_cancellation", {})
    if cancel.get("status") == "needs_review":
        require("read_cancellation_policy" in tools.results, "aftersales_invalid_delivery")
    alternative = (change.get("code") in {"flight_unavailable", "insufficient_seats", "no_change"}
                   or "flight_number" in change.get("missing", []))
    if alternative and tools.fields["target_date"]:
        require("find_alternatives" in tools.results, "aftersales_invalid_delivery")


class AftersalesProviderAgent(AftersalesAgent):
    """Reuse idempotency/ownership and tools while fencing simulated dispatches."""

    provider_mode = "mock_transport"
    adapter_type = AftersalesDeepSeekAdapter
    provider_step_seconds = 6.0

    def __init__(self, service, provider_store, *, adapter_factory):
        require(provider_store.workspace == service.workspace and callable(adapter_factory),
                "invalid_provider_configuration", 422)
        super().__init__(service)
        self.provider_store = provider_store
        self.adapter_factory = adapter_factory
        self._run_key = ContextVar("aftersales_provider_run")

    def _view(self, run_id, value):
        base = super()._view(run_id, value)
        actor = value["actor_id"]
        try:
            attempts = self.provider_store.attempts_for_run(actor, run_id)
            budget = self.provider_store.summary()
        except ProviderBudgetError:
            raise AirlineError("aftersales_provider_unknown", 503) from None
        with self.service.repository.transaction(self.service.workspace) as tx:
            dispatches = list_dispatches(tx, run_id)
        if value["result"] is None and any(row["state"] != "settled" for row in attempts):
            base.update(_stop("aftersales_provider_unknown"))
        reason = base.get("stop_reason")
        if reason in _STOP_MESSAGES:
            base["action"] = {"type": "answer", "message": _STOP_MESSAGES[reason]}
        attempt_fields = ("attempt_id", "dispatch_id", "state", "charged_microusd", "usage", "outcome", "reason")
        budget_fields = ("max_attempts", "attempts_reserved", "attempts_remaining", "max_cost_microusd",
                         "charged_microusd", "settled_estimate_microusd", "unresolved_reserved_microusd",
                         "remaining_microusd", "currency_unit")
        return {**base, "provider_mode": self.provider_mode,
                "provider_attempts": [{key: row[key] for key in attempt_fields} for row in attempts],
                "provider_dispatches": dispatches, "provider_budget": {key: budget[key] for key in budget_fields}}

    def start(self, actor, reservation_id, run_id, fields):
        fields = _validated_fields(fields)
        context = self._run_key.set(run_id)
        try:
            return super().start(actor, reservation_id, run_id, fields)
        finally:
            self._run_key.reset(context)

    def _active(self, tx, actor, run_id, tools):
        value = self._authorize_run(tx, actor, AftersalesRunStore(tx).get(run_id))
        require(value["result"] is None and time.time() < value["expires_at"], "aftersales_deadline")
        self._check_dependencies(tx, tools.dependencies())
        return value["expires_at"]

    def _advance(self, dispatch_id, expected, state, *, attempt_id=None):
        with self.service.repository.transaction(self.service.workspace, write=True) as tx:
            advance_dispatch(tx, dispatch_id, expected, state, attempt_id=attempt_id)

    def _reserve(self, actor, run_id, tools, step):
        with self.service.repository.transaction(self.service.workspace, write=True) as tx:
            self._active(tx, actor, run_id, tools)
            dispatch_id = reserve_dispatch(tx, run_id, step)
        try:
            attempt = self.provider_store.reserve(actor.user_id, run_id, run_id, dispatch_id)
        except ProviderBudgetError as error:
            known = error.code in _BUDGET_CAPS
            self._advance(dispatch_id, "pending", "blocked" if known else "unknown")
            raise AirlineError("aftersales_provider_budget" if known else "aftersales_provider_unknown") from None
        self._advance(dispatch_id, "pending", "reserved", attempt_id=attempt["attempt_id"])
        return dispatch_id, attempt["attempt_id"]

    def _record_rejection(self, attempt_id, error):
        if error.usage is None:
            self.provider_store.mark_unknown(attempt_id, error.code)
            return "unknown"
        settled = self.provider_store.complete(attempt_id, usage=error.usage, request_id=error.request_id,
                                               response_model=error.response_model, outcome=error.code)
        return "rejected" if settled["state"] == "settled" else "unknown"

    def _decision(self, adapter, actor, run_id, tools, step, messages, definitions, deadline):
        dispatch_id, attempt_id = self._reserve(actor, run_id, tools, step)
        try:
            with self.service.repository.transaction(self.service.workspace) as tx:
                expires = self._active(tx, actor, run_id, tools)
            remaining = min(expires - time.time(), deadline - time.monotonic())
            require(remaining > 0.05, "aftersales_deadline")
        except AirlineError as error:
            self.provider_store.mark_unknown(attempt_id, "provider_stopped_before_send")
            self._advance(dispatch_id, "reserved", "stopped")
            raise error
        try:
            response = adapter.invoke(messages, definitions, timeout_seconds=min(remaining, self.provider_step_seconds))
            settled = self.provider_store.complete(
                attempt_id, usage=response["usage"], request_id=response.get("request_id"),
                response_model=response.get("response_model"), outcome="received",
            )
            state = "received" if settled["state"] == "settled" else "unknown"
        except ProviderError as error:
            state = self._record_rejection(attempt_id, error)
        self._advance(dispatch_id, "reserved", state)
        if state != "received":
            raise AirlineError("aftersales_provider_" + state)
        return response["action"]

    @guarded
    def _run(self, actor, value, *, routing_calls=0):
        from support_workbench.airline.aftersales_graph import run_aftersales_graph

        # The parent scopes the result to this key. Read it from the value
        # supplied by the host rather than from an adapter or user message.
        run_id = self._run_key.get()
        counters, trace = {"model_calls": 0, "tool_calls": 0}, []
        deadline = time.monotonic() + max(0, value["expires_at"] - time.time())
        tools = _ReadOnlyTools(self.service, actor, value["reservation_id"],
                               value["reservation_version"], value["fields"])

        def check_active():
            require(time.monotonic() < deadline, "aftersales_deadline")
            with self.service.repository.transaction(self.service.workspace) as tx:
                self._active(tx, actor, run_id, tools)

        def model_call(messages, definitions):
            check_active()
            if routing_calls and counters["model_calls"] + routing_calls == MAX_MODELS:
                # A routed turn uses one existing dispatch slot. If the last
                # slot brought back all required facts, the host can finish
                # the read-only projection without paying for a sign-off.
                _require_followups(tools)
                required = {"preview_change", "check_cancellation"}
                if required <= tools.results.keys():
                    missing = any(tools.results[name]["status"] == "needs_info" for name in required)
                    return {"type": "needs_info" if missing else "answer", "message": "已取得试算结果。"}
            require(counters["model_calls"] + routing_calls < MAX_MODELS, "aftersales_budget_exhausted")
            counters["model_calls"] += 1
            return self._decision(adapter, actor, run_id, tools, counters["model_calls"] + routing_calls,
                                  deepcopy(messages), definitions, deadline)

        def tool_call(name, arguments, _call_id):
            check_active()
            require(counters["tool_calls"] < MAX_TOOLS, "aftersales_budget_exhausted")
            counters["tool_calls"] += 1
            result = _feedback(name, tools.call(name, arguments))
            trace.append({"tool": name, "model_step": counters["model_calls"], "status": result["status"]}
                         | ({"code": result["code"]} if "code" in result else {}))
            return result

        initial = [{"role": "system", "content": _SYSTEM},
                   {"role": "user", "content": json.dumps(value["fields"], sort_keys=True)}]
        try:
            adapter = self.adapter_factory()
            require(type(adapter) is self.adapter_type and adapter.model == MODEL
                    and adapter.max_output_tokens <= self.provider_store.max_output_tokens,
                    "aftersales_provider_rejected")
            output = run_aftersales_graph(initial, model_call, tool_call)
            check_active()
            _require_followups(tools)
            result = tools.delivery(output["action"])
            result["action"]["message"] = _host_message(result["comparison"])
        except Exception as error:
            code = getattr(error, "code", "")
            if code in {"stale_state", "access_denied"}:
                raise
            safe_code = (code if code in _STOP_CODES | _PROVIDER_STOPS else
                         "aftersales_provider_unknown" if isinstance(error, (ProviderBudgetError, StorageError)) else
                         "aftersales_run_failed")
            result = _stop(safe_code)
        versions = tools.dependencies() if result["comparison"] is not None else []
        return {**result, "counters": counters, "trace": trace}, versions
