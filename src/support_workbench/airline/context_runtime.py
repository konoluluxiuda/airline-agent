"""Opt-in A3 adapters. The original host owns dispatch, scope and delivery."""
from collections import OrderedDict
from contextvars import ContextVar
from inspect import getclosurevars, signature
from threading import Lock

from fastapi import Depends
from pydantic import Field

from .agent_runtime import AgentController
from .api import StrictBody
from .contracts import Actor, AirlineError


_current_run = ContextVar('airline_budget_run')


class BudgetedAgentController(AgentController):
    def __init__(self, service, store, *, context_manager=None, graph_runner=None, **options):
        self.context_manager = context_manager
        self._snapshots = OrderedDict()
        self._snapshot_lock = Lock()
        self._runner = graph_runner
        super().__init__(service, store, graph_runner=(
            self._budgeted_graph if context_manager is not None else graph_runner
        ), **options)

    def _execute(self, actor, run):
        # Bind in the executor thread, independently for each concurrent run.
        token = _current_run.set(run['run_id'])
        try:
            return super()._execute(actor, run)
        finally:
            _current_run.reset(token)

    def _budgeted_graph(self, initial, definitions, model_call, tool_call):
        run_id = _current_run.get()
        runner = self._runner
        if runner is None:
            from .agent_graph import run_graph
            runner = run_graph

        def guarded_model(messages, definitions):
            view, stats = self.context_manager.prepare(messages, run_id=run_id)
            with self._snapshot_lock:
                self._snapshots[run_id] = stats
                self._snapshots.move_to_end(run_id)
                if len(self._snapshots) > 256:
                    self._snapshots.popitem(last=False)
            if stats['watermark'] == 'exceeded':
                raise AirlineError('agent_context_limit')
            return model_call(view, definitions)

        return runner(initial, definitions, guarded_model, tool_call)

    def _deliver(self, actor, run):
        result = super()._deliver(actor, run)
        if self.context_manager is None:
            return result
        if result.get('stale') or result.get('delivery_blocked'):
            return dict(result, context_telemetry=None, timeline=[])
        with self._snapshot_lock:
            stats = self._snapshots.get(result['run_id'])
        fields = ('dispatch_id', 'kind', 'state', 'reserved_at', 'completed_at')
        timeline = [{key: row[key] for key in fields} for row in result['dispatches']]
        return dict(result, context_telemetry=dict(stats) if stats else None, timeline=timeline)


class SessionCreate(StrictBody):
    reservation_id: str | None = Field(default=None, min_length=1, max_length=128)
    active_workflow: str | None = None


class SessionTurn(StrictBody):
    turn_id: str = Field(min_length=1, max_length=128)
    workflow: str
    ref_id: str | None = Field(default=None, max_length=256)
    user_text: str = Field(max_length=12000)
    summary_text: str = Field(default='', max_length=12000)
    slots: dict = Field(default_factory=dict)
    context_telemetry: dict = Field(default_factory=dict)


def mount_session_routes(app, *, session_hub):
    # create_app keeps its auth dependency and error translator local. Bind
    # to the existing /session endpoint at startup, with no fallback auth.
    endpoint = next(route.endpoint for route in app.routes if route.path == '/session')
    bindings = getclosurevars(endpoint).nonlocals
    actor = signature(endpoint).parameters['user'].default.dependency
    checked = bindings['checked']
    if bindings['service'] is not session_hub.service or not callable(actor) or not callable(checked):
        raise ValueError('session_host_mismatch')

    @app.post('/sessions')
    def create_session(body: SessionCreate, user: Actor = Depends(actor)):
        return checked(lambda: session_hub.create(user, **body.model_dump()))

    @app.get('/sessions/{thread_id}')
    def get_session(thread_id: str, user: Actor = Depends(actor)):
        return checked(lambda: session_hub.get(user, thread_id))

    @app.post('/sessions/{thread_id}/turns')
    def append_turn(thread_id: str, body: SessionTurn, user: Actor = Depends(actor)):
        return checked(lambda: session_hub.append(user, thread_id, **body.model_dump()))
