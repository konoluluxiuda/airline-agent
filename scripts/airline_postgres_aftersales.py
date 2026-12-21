"""Queue the Chinese aftersales comparison and deliver its stored V2 result."""

from contextvars import ContextVar
from hashlib import sha256
import json
import threading
import time

import httpx

from airline_aftersales_agent import _ReadOnlyTools, _stop
from airline_discovery_agent import (
    DiscoveryFixtureAdapter, DiscoveryLiveAdapter, SettledInvalidDiscoveryAction, run_discovery,
)
from airline_aftersales_provider_host import AftersalesProviderAgent, _validated_fields
from support_workbench.airline.aftersales_model import AftersalesFixture, tool_definitions
from support_workbench.airline.aftersales_protocol_v2 import (
    AftersalesLiveProtocolV2Adapter, AftersalesProtocolV2Adapter, PROTOCOL_ID,
)
from support_workbench.airline.aftersales_run_store import AftersalesRunStore
from support_workbench.airline.agent_runtime import AgentController
from support_workbench.airline.agent_store import AgentStoreError, _reject
from support_workbench.airline.contracts import AirlineError
from support_workbench.airline.deepseek_provider import MODEL, ProviderError
from support_workbench.airline.provider_store import DEFAULT_MAX_OUTPUT_TOKENS, ProviderBudgetError, ProviderBudgetStore
from support_workbench.airline.service import guarded, require
from support_workbench.airline_postgres import PostgresQueueStore
from support_workbench.airline_postgres_state import (
    AFTERSALES_BUDGET_CONFIG, AFTERSALES_BUDGET_FILE, AFTERSALES_LIVE_BUDGET_CONFIG,
)
from support_workbench.airline_queue_runtime import run_once


_FEEDBACK = "HOST TOOL FEEDBACK DATA "
_QUEUE_MESSAGES = {
    "queued": "退改分析已排队，可稍后查询本轮结果。",
    "leased": "退改分析正在运行，可稍后查询本轮结果。",
    "unknown": "退改分析结果尚未确认。请按本轮编号核对。",
}
_LEASE_ERRORS = {"lease_lost", "run_not_active", "stale_revision"}
_RAW_STOP = {
    "clarify": "请说明是想比较改签和取消退款，还是查询具体航班。涉及改签时，请提供明确的目标条件。",
    "unsupported": "这条消息未形成退改比较。需要试算时，请说明想比较的改签和取消选项。",
}


def _fixture_adapter():
    fixture, calls = AftersalesFixture(), 0

    def reply(request):
        nonlocal calls
        messages = []
        for message in json.loads(request.content)["messages"]:
            if message["role"] == "user":
                messages.append(message)
            if message["role"] == "system" and message["content"].startswith(_FEEDBACK):
                payload = json.loads(message["content"].split("\n", 1)[1])
                messages.append({"role": "tool", "name": payload["tool"], "content": payload["result"]})
        action = fixture(messages, tool_definitions())
        calls += 1
        return httpx.Response(200, json={
            "id": f"aftersales-pg-fixture-{calls}", "object": "chat.completion", "model": MODEL,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(action)},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
                      "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 100},
        })

    return AftersalesProtocolV2Adapter(transport=httpx.MockTransport(reply))


class AftersalesQueueStore(PostgresQueueStore):
    """Add the immutable comparison payload to the existing enqueue transaction."""

    _input = ContextVar("aftersales_queue_input")

    def enqueue(self, workspace, actor_id, turn_id, inputs):
        token = self._input.set(inputs)
        try:
            return super().start(workspace, actor_id, turn_id, 1, turn_id)
        finally:
            self._input.reset(token)

    def _event(self, raw, run, event, at, data):
        super()._event(raw, run, event, at, data)
        if event == "run_started":
            super()._event(raw, run, "aftersales_input", at, self._input.get())

    def check_lease(self, claim):
        # Business operations can hold the workspace advisory lock here.
        # Use the committed queue snapshot, without taking the queue lock.
        # Reserve and finish still serialize under the authoritative queue gate.
        if claim is None:
            _reject("worker_lease_required")
        with self._connection() as raw:
            self._search_path(raw)
            run = self._run(raw, claim["workspace"], claim["actor_id"], claim["run_id"])
            at = float(raw.execute("SELECT extract(epoch FROM pg_catalog.clock_timestamp())").fetchone()[0])
            if run["state"] != "running" or at >= run["deadline_at"]:
                _reject("run_not_active")
            self._lease_row(raw, run, at, claim=claim)


def _run_owner(service, tx, actor, inputs):
    """Recheck membership for every read and additionally bind the order for aftersales."""
    member = service._member(tx, actor, {"traveler"})
    if inputs.get("search_flights") and inputs["reservation_id"] is None:
        require(inputs["reservation_version"] is None, "stale_state")
        require(inputs.get("schedule_owner") == member["owner_id"], "access_denied", 403)
    else:
        order = service._reservation(tx, member, inputs["reservation_id"])
        require(order["version"] == inputs["reservation_version"], "stale_state")
    return member["owner_id"]


class _LeasedAgent(AftersalesProviderAgent):
    discovery_factory = DiscoveryFixtureAdapter
    adapter_type = AftersalesProtocolV2Adapter
    provider_mode = "postgres-worker-v2-mock"

    def __init__(self, service, budget, queue, *, adapter_factory=_fixture_adapter):
        super().__init__(service, budget, adapter_factory=adapter_factory)
        self.queue = queue
        self.claim = ContextVar("aftersales_worker_claim")

    def _authorize_run(self, tx, actor, record):
        require(record is not None, "aftersales_run_not_found", 404)
        data = record["data"]
        require(data["actor_id"] == actor.user_id and
                record["owner_id"] == _run_owner(self.service, tx, actor, data), "access_denied", 403)
        self._check_dependencies(tx, data.get("read_versions", []))
        return data

    def _active(self, tx, actor, run_id, tools):
        # ToolNode may run on another thread. The graph context carries the
        # claim, and the fast check has no dependency on the store's threadlocal.
        self.queue.check_lease(self.claim.get())
        return super()._active(tx, actor, run_id, tools)

    @guarded
    def execute(self, actor, run_id, inputs, deadline_at):
        """Execute once with the reservation and version bound at enqueue."""
        claim = self.claim.set(self.queue.current_claim())
        run_key = self._run_key.set(run_id)
        try:
            workspace = self.service.workspace
            with self.queue.effect_guard(), self.service.repository.transaction(workspace, write=True) as tx:
                store = AftersalesRunStore(tx)
                owner = _run_owner(self.service, tx, actor, inputs)
                require(store.get(run_id) is None, "aftersales_dispatch_already_exists")
                value = {**inputs, "actor_id": actor.user_id, "result": None,
                         "expires_at": min(deadline_at, time.time() + self.run_seconds)}
                store.insert(run_id, owner, value)
            if inputs.get("search_flights"):
                result, versions = run_discovery(self, actor, value)
            else:
                result, versions = self._run(actor, value)
            with self.queue.effect_guard(), self.service.repository.transaction(workspace, write=True) as tx:
                store = AftersalesRunStore(tx)
                record = store.get(run_id)
                self._authorize_run(tx, actor, record)
                self._check_dependencies(tx, versions)
                if time.time() >= value["expires_at"] and (result["comparison"] is not None or result.get("flight_options") is not None):
                    result = {**_stop("aftersales_deadline"), "counters": result["counters"], "trace": result["trace"]}
                    versions = []
                revised = {**record["data"], "result": result, "read_versions": versions}
                require(store.update(run_id, revised, record["version"]), "stale_state")
            return result
        finally:
            self._run_key.reset(run_key)
            self.claim.reset(claim)


class _LeasedLiveAgent(_LeasedAgent):
    adapter_type = AftersalesLiveProtocolV2Adapter
    provider_mode = "postgres-worker-v2-live"
    run_seconds, provider_step_seconds = 60, 12.0

    def __init__(self, service, budget, queue, *, adapter_factory, intent_factory):
        super().__init__(service, budget, queue, adapter_factory=adapter_factory)
        self.intent_factory = intent_factory

    def _run(self, actor, value):
        if "text" not in value:
            return super()._run(actor, value)

        from airline_aftersales_raw_intent import UngroundedAftersalesIntent, decide_raw_turn

        tools = _ReadOnlyTools(self.service, actor, value["reservation_id"],
                               value["reservation_version"], value["fields"])
        run_id = self._run_key.get()
        deadline = time.monotonic() + max(0, value["expires_at"] - time.time())
        attempted = False

        def invoke(messages, definitions):
            nonlocal attempted
            attempted = True
            return self._decision(self.intent_factory(), actor, run_id, tools, 1, messages, definitions, deadline)

        try:
            decision = decide_raw_turn(invoke, value["text"], value["intent_context"])
        except ProviderError as error:
            return {**_stop("aftersales_provider_rejected"),
                    "intent_validation": (error.code if error.code in {
                        "provider_invalid_aftersales_intent", "provider_ungrounded_aftersales_intent",
                    } else "provider_invalid_aftersales_intent"),
                    **({"intent_field": error.field} if isinstance(error, UngroundedAftersalesIntent) else {}),
                    "counters": {"model_calls": int(attempted), "routing_calls": int(attempted), "tool_calls": 0},
                    "trace": []}, []
        except AirlineError as error:
            safe = {"aftersales_provider_budget", "aftersales_provider_unknown", "aftersales_deadline",
                    "aftersales_provider_rejected"}
            if error.code not in safe:
                raise
            return {**_stop(error.code),
                    "counters": {"model_calls": int(attempted), "routing_calls": int(attempted), "tool_calls": 0},
                    "trace": []}, []

        intent = decision["intent"]
        if intent != "compare":
            state = "needs_info" if intent == "clarify" else "answer"
            return {"state": state, "stop_reason": None, "raw_intent": intent, "comparison": None,
                    "alternatives": [], "action": {"type": state, "message": _RAW_STOP[intent]},
                    "counters": {"model_calls": 1, "routing_calls": 1, "tool_calls": 0}, "trace": []}, []
        fields = _validated_fields(decision["fields"])
        result, versions = super()._run(actor, {**value, "fields": fields}, routing_calls=1)
        counters = result["counters"]
        return {**result, "raw_intent": intent, "resolved_fields": fields,
                "counters": {**counters, "model_calls": counters["model_calls"] + 1, "routing_calls": 1}}, versions

    def _decision(self, adapter, actor, run_id, tools, step, messages, definitions, deadline):
        claim = self.claim.get()

        def settle(dispatch_state, response=None, error=None):
            # Keep the lease and the accounting decision ordered. The queue
            # lock is acquired before any business write, and never during I/O.
            with self.queue.bound(claim), self.queue.effect_guard():
                if dispatch_state == "stopped":
                    self.provider_store.mark_unknown(attempt_id, "provider_stopped_before_send")
                elif error is not None:
                    dispatch_state = self._record_rejection(attempt_id, error)
                else:
                    settled = self.provider_store.complete(
                        attempt_id, usage=response["usage"], request_id=response.get("request_id"),
                        response_model=response.get("response_model"), outcome="received",
                    )
                    dispatch_state = "received" if settled["state"] == "settled" else "unknown"
                self._advance(dispatch_id, "reserved", dispatch_state)
                return dispatch_state

        try:
            dispatch_id, attempt_id = self._reserve(actor, run_id, tools, step)
            try:
                with self.service.repository.transaction(self.service.workspace) as tx:
                    expires = self._active(tx, actor, run_id, tools)
                remaining = min(expires - time.time(), deadline - time.monotonic())
                require(remaining > 0.05, "aftersales_deadline")
            except AirlineError:
                settle("stopped")
                raise

            try:
                response = adapter.invoke(messages, definitions, timeout_seconds=min(remaining, self.provider_step_seconds))
            except ProviderError as error:
                state = settle("rejected", error=error)
                if (state == "rejected" and error.code == "provider_invalid_action"
                        and isinstance(adapter, (DiscoveryLiveAdapter, DiscoveryFixtureAdapter))):
                    raise SettledInvalidDiscoveryAction() from None
            else:
                state = settle("received", response=response)
        except AgentStoreError:
            # No live worker may use a response to release the reservation
            # or dispatch another action after losing its claim.
            raise AirlineError("aftersales_provider_unknown", 503) from None
        require(state == "received", "aftersales_provider_" + state)
        return response["action"]


class _QueueService:
    def __init__(self, workspace):
        self.workspace = workspace + "-aftersales"


class PostgresAftersales:
    """Serve actor-owned turns and run the provider host from an independent worker."""

    def __init__(self, service, store, agent, provider_mode, *, raw_input=False):
        self.business = service
        # The existing run_once expects service.workspace to scope queue jobs.
        self.service = _QueueService(service.workspace)
        self.store = store
        self._agent = agent
        self.provider_mode = provider_mode
        self.raw_input = raw_input
        self.flight_discovery = True
        self._worker_slot = threading.BoundedSemaphore(1)
        self._lock, self._closed = threading.Lock(), False

    @staticmethod
    def _inputs(run):
        entries = [event["data"] for event in run["events"] if event["event"] == "aftersales_input"]
        require(len(entries) == 1, "aftersales_input_unavailable", 503)
        return entries[0]

    def _reservation(self, tx, actor, reservation_id, *, version=None):
        member = self.business._member(tx, actor, {"traveler"})
        reservation = self.business._reservation(tx, member, reservation_id)
        require(version is None or reservation["version"] == version, "stale_state")
        return reservation

    def _project(self, actor, run):
        inputs = self._inputs(run)
        phase = run["queue"]["state"]
        with self.business.repository.transaction(self.business.workspace) as tx:
            owner = _run_owner(self.business, tx, actor, inputs)
            if phase == "finished" and run["state"] in {"completed", "needs_info"}:
                saved = AftersalesRunStore(tx).get(run["run_id"])
                require(saved is not None and saved["data"]["result"] is not None
                        and saved["owner_id"] == owner
                        and saved["data"]["actor_id"] == actor.user_id
                        and all(saved["data"][name] == value for name, value in inputs.items())
                        and saved["data"]["result"]["state"] == ("answer" if run["state"] == "completed" else "needs_info"),
                        "aftersales_result_unavailable", 503)
                AftersalesProviderAgent._check_dependencies(tx, saved["data"]["read_versions"])
                result = saved["data"]["result"]
            else:
                reason = (run["action"] or {}).get("stop_reason") or run["reason"] or "aftersales_run_in_progress"
                result = {**_stop(reason), "counters": None, "trace": []}
                if inputs.get("search_flights") and run["state"] == "failed":
                    diagnostics = (run["action"] or {}).get("discovery_diagnostics", {})
                    result.update(diagnostics)
                if (run["action"] or {}).get("intent_validation"):
                    result["intent_validation"] = run["action"]["intent_validation"]
                    if run["action"].get("intent_field"):
                        result["intent_field"] = run["action"]["intent_field"]
                if reason == "aftersales_provider_budget":
                    result["action"]["message"] = "退改分析调用额度已用完。"
                elif "text" in inputs and reason in {"stale_state", "aftersales_followup_unavailable"}:
                    result["action"]["message"] = "订单或上一轮结果已变化，请重新发送完整的退改比较需求。"
                elif "text" in inputs and reason == "aftersales_provider_rejected":
                    result["action"]["message"] = "未能从原话核对本次试算条件。请明确目标日期、航班、舱位及取消原因后再试。"
                if phase in _QUEUE_MESSAGES:
                    result["action"]["message"] = _QUEUE_MESSAGES[phase]
                    if phase != "unknown":
                        result.update(state="running" if phase == "leased" else phase, stop_reason=None)
        if inputs.get("search_flights") and not result.get("flight_options"):
            # Queue/stop projection allows the client to keep discovery separate
            # from comparative refund runs even after refreshing while waiting.
            result = {**result, "raw_intent": "discover",
                      "search_mode": "schedule" if inputs["reservation_id"] is None else "order"}
            if result.get("stop_reason") in {"aftersales_provider_rejected", "aftersales_run_failed",
                                             "aftersales_invalid_delivery", "aftersales_invalid_tool_arguments"}:
                result["action"] = {"type": "answer", "message": "本轮选航结果未通过核验。可调整选航条件后重试。"}
        fields = result.get("resolved_fields", inputs["fields"])
        return {**{key: value for key, value in result.items() if key != "resolved_fields"},
                "run_id": run["request_id"], "fields": fields,
                "queue": run["queue"], "protocol": "flight-discovery-v1" if inputs.get("search_flights") else PROTOCOL_ID,
                "provider_mode": self.provider_mode}

    def _enqueue(self, actor, turn_id, inputs, identity_fields):
        try:
            run = self.store.enqueue(self.service.workspace, actor.user_id, turn_id, inputs)
        except AgentStoreError as error:
            raise AgentController._store_error(error) from None
        previous = self._inputs(run)
        require(("text" in previous) == ("text" in inputs)
                and previous.get("search_flights", False) == inputs.get("search_flights", False)
                and all(previous.get(key) == inputs[key] for key in identity_fields), "idempotency_conflict")
        return self._project(actor, run)

    @guarded
    def start(self, actor, reservation_id, turn_id, fields):
        fields = _validated_fields(fields)
        with self.business.repository.transaction(self.business.workspace) as tx:
            reservation = self._reservation(tx, actor, reservation_id)
            inputs = {"reservation_id": reservation["id"], "reservation_version": reservation["version"],
                      "fields": fields}
        return self._enqueue(actor, turn_id, inputs, ("reservation_id", "fields"))

    @guarded
    def start_raw(self, actor, reservation_id, turn_id, text, previous_turn_key=None, *, search_flights=False):
        from airline_aftersales_raw_intent import sanitize_raw_text

        require(self.raw_input or search_flights, "aftersales_raw_input_unavailable", 422)
        require(type(text) is str and bool(text.strip()) and len(text) <= 1024
                and previous_turn_key != turn_id, "invalid_argument", 422)
        sanitized = sanitize_raw_text(text)
        require(len(sanitized) <= 1024, "invalid_argument", 422)
        fingerprint = sha256(text.encode()).hexdigest()
        identity = {"reservation_id": reservation_id, "text_sha256": fingerprint,
                    "previous_turn_key": previous_turn_key}
        # Ticket-independent queries are still private to this traveler and workspace.
        schedule = search_flights and reservation_id is None
        with self.business.repository.transaction(self.business.workspace) as tx:
            member = self.business._member(tx, actor, {"traveler"})
            order = None if schedule else self.business._reservation(tx, member, reservation_id)
        version = None if schedule else order["version"]
        try:
            existing = self.store.current(self.service.workspace, actor.user_id, turn_id, 1)
        except AgentStoreError as error:
            raise AgentController._store_error(error) from None
        if existing is not None:
            previous = self._inputs(existing)
            require("text" in previous and bool(previous.get("search_flights")) == search_flights
                    and all(previous.get(key) == value for key, value in identity.items()),
                    "idempotency_conflict")
            return self._project(actor, existing)

        context = {} if schedule else {"cabin": order["data"]["cabin"]}
        prior_criteria = {}
        if previous_turn_key:
            previous = self.get(actor, previous_turn_key)
            source = self._followup_result(previous, reservation_id, version, search_flights)
            if search_flights:
                prior_criteria = source["criteria"]
            else:
                context.update(fields=previous["fields"], missing=[
                    field for key in ("change", "cancellation") for field in source[key].get("missing", [])
                ])
        inputs = {**identity, "reservation_version": version, "fields": _validated_fields({}),
                  "text": sanitized, "intent_context": context}
        if schedule:
            inputs["schedule_owner"] = member["owner_id"]
        if search_flights:
            inputs.update(search_flights=True, previous_criteria=prior_criteria,
                          party_size=None if schedule else len(order["data"]["passengers"]))
        return self._enqueue(actor, turn_id, inputs, identity)

    @staticmethod
    def _followup_result(previous, reservation_id, version, discovery):
        source = previous.get("flight_options" if discovery else "comparison")
        states = {"answer", "needs_info"} if discovery else {"needs_info"}
        require(previous["state"] in states and source is not None
                and source["reservation_id"] == reservation_id and source["reservation_version"] == version,
                "aftersales_followup_unavailable")
        return source

    @guarded
    def get(self, actor, turn_id):
        with self.business.repository.transaction(self.business.workspace) as tx:
            self.business._member(tx, actor, {"traveler"})
        try:
            run = self.store.current(self.service.workspace, actor.user_id, turn_id, 1)
        except AgentStoreError as error:
            raise AgentController._store_error(error) from None
        require(run is not None, "aftersales_run_not_found", 404)
        return self._project(actor, run)

    def run_once(self, worker_id, *, lease_seconds=10):
        require(self._agent is not None, "aftersales_worker_required")
        job = run_once(self, worker_id, lease_seconds=lease_seconds)
        if job is not None:
            # The browser knows its own turn key. Worker output contains the
            # internal execution key plus queue state, with no input or actor.
            job["protocol"] = PROTOCOL_ID
        return job

    def _execute(self, actor, run):
        workspace, run_id = self.service.workspace, run["run_id"]
        args = (workspace, actor.user_id, run_id)
        try:
            inputs = self._inputs(run)
            dispatch = self.store.reserve(*args, "model")
            try:
                if inputs.get("previous_turn_key"):
                    previous = self.get(actor, inputs["previous_turn_key"])
                    self._followup_result(previous, inputs["reservation_id"], inputs["reservation_version"],
                                          inputs.get("search_flights", False))
                result = self._agent.execute(actor, run_id, inputs, run["deadline_at"])
            except AirlineError as error:
                if error.code == "storage_unavailable":
                    self.store.finish(*args, "unknown", None, [])
                    return
                self.store.complete(*args, dispatch, {"state": "cancelled"})
                self.store.finish(*args, "cancelled", {"stop_reason": error.code}, [])
                return
            if result["stop_reason"] == "aftersales_provider_unknown":
                self.store.finish(*args, "unknown", {"stop_reason": result["stop_reason"]}, [])
                return
            state = {"answer": "completed", "needs_info": "needs_info"}.get(result["state"], "failed")
            summary = {"state": result["state"], "stop_reason": result["stop_reason"]}
            if inputs.get("search_flights") and state == "failed":
                # The stopped projection carries labels and counts, never partial offers or model text.
                summary["discovery_diagnostics"] = {k: result[k] for k in ("trace", "counters", "rejected_tool")
                                                    if k in result}
            if result.get("intent_validation"):
                summary["intent_validation"] = result["intent_validation"]
                if result.get("intent_field"):
                    summary["intent_field"] = result["intent_field"]
            self.store.complete(*args, dispatch, summary)
            self.store.finish(*args, state, summary, [])
        except AgentStoreError as error:
            if error.code not in _LEASE_ERRORS:
                raise


def build_aftersales(state, service, *, worker=False, api_key=None):
    live = state.metadata.get("aftersales_provider") == "deepseek-v2"
    require((live and worker) == (api_key is not None), "aftersales_provider_configuration_invalid", 503)
    if api_key is not None:
        try:
            AftersalesLiveProtocolV2Adapter(api_key)
        except ProviderError:
            raise AirlineError("aftersales_provider_configuration_invalid", 503) from None
    config = state.config
    store = AftersalesQueueStore(config["dsn"], config["queue_schema"])
    budget = ProviderBudgetStore.__new__(ProviderBudgetStore)
    limits = AFTERSALES_LIVE_BUDGET_CONFIG if live else AFTERSALES_BUDGET_CONFIG
    try:
        budget._configure(state.path / AFTERSALES_BUDGET_FILE, state.workspace, model=MODEL,
                          max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS, **limits)
        budget.summary()  # Runtime opens existing ledger only.
    except ProviderBudgetError:
        raise AirlineError("aftersales_provider_unavailable", 503) from None
    agent_class = _LeasedLiveAgent if live else _LeasedAgent
    agent = None
    if worker:
        if live:
            from airline_aftersales_intent_provider import AftersalesIntentAdapter

            agent = agent_class(service, budget, store,
                                adapter_factory=lambda: AftersalesLiveProtocolV2Adapter(api_key),
                                intent_factory=lambda: AftersalesIntentAdapter(api_key))
            agent.discovery_factory = lambda: DiscoveryLiveAdapter(api_key)
        else:
            agent = agent_class(service, budget, store)
    return PostgresAftersales(service, store, agent, agent_class.provider_mode,
                             raw_input=live and state.metadata.get("demo_account_picker") is True)
