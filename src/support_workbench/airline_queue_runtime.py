"""A9 local durable-queue fixture controller and lease-bound graph worker.

The API persists work but never dispatches a graph. Separate local workers use
the same SQLite queue ledger. This is not a multi-machine queue or a provider
integration, and a lost execution is fenced rather than automatically replayed.
"""
from __future__ import annotations

from copy import deepcopy
import threading

from .airline.agent_runtime import AgentController, FeedbackFixture
from .airline.agent_store import AgentStoreError
from .airline.contracts import Actor


class LeaseGuardedService:
    """Hold the queue lease write guard only during a short quote transaction.

    Read methods delegate unchanged. Neither model calls nor graph execution
    belong inside effect_guard. Confirmation/submission are not Agent tools.
    """

    def __init__(self, service, store):
        self._service, self._store = service, store

    def __getattr__(self, name):
        return getattr(self._service, name)

    def quote_change(self, *args, **kwargs):
        with self._store.effect_guard():
            return self._service.quote_change(*args, **kwargs)


class QueuedAgentController(AgentController):
    """Reuse bounded graph/budgets/delivery while making start enqueue-only."""

    def __init__(self, service, store, *, model_factory=FeedbackFixture,
                 graph_runner=None, policy_index=None):
        self._queue_graph_runner = graph_runner
        self._worker_slot = threading.BoundedSemaphore(1)
        super().__init__(LeaseGuardedService(service, store), store,
                         model_factory=model_factory,
                         graph_runner=self._run_leased_graph,
                         policy_index=policy_index)

    def capabilities(self):
        result = super().capabilities()
        result.update(
            execution_mode='durable-queue', queue_backend='sqlite-local-multiprocess',
            api_dispatches_graph=False, automatic_lost_work_retry=False,
            max_local_concurrency=1,
            concurrency_scope='one claimed run per controller; one controller per CLI worker process',
            distributed_acceptance='local SQLite processes only; not multi-machine',
        )
        return result

    def start(self, actor, request_id, revision, start_key):
        self._scope(actor, request_id, revision, open_request=True)
        try:
            run = self.store.start(self.service.workspace, actor.user_id,
                                   request_id, revision, start_key)
            # A response racing revocation/revision must pass the old live gate.
            return self._deliver(actor, run)
        except AgentStoreError as error:
            raise self._store_error(error) from None

    def _run_leased_graph(self, messages, definitions, model_call, tool_call):
        claim = self.store.current_claim()
        if claim is None:
            raise AgentStoreError('lease_lost')

        def bound_model(*args, **kwargs):
            with self.store.bound(claim):
                return model_call(*args, **kwargs)

        def bound_tool(*args, **kwargs):
            # LangGraph ToolNode may use a different thread. Explicit binding
            # propagates the host lease; threadlocal alone would lose it.
            with self.store.bound(claim):
                return tool_call(*args, **kwargs)

        runner = self._queue_graph_runner
        if runner is None:
            from .airline.agent_graph import run_graph
            runner = run_graph
        return runner(messages, definitions, bound_model, bound_tool)

    def close(self, *, wait=False):
        # API shutdown does not own queued jobs or another worker's active run.
        with self._lock:
            self._closed = True
        self._executor.shutdown(wait=wait, cancel_futures=False)


def run_once(controller, worker_id, lease_seconds=10):
    """Claim at most one run and execute its actual graph under a renewable lease.

    QueueStore owns all lease checks and terminal writes. No acknowledgement,
    replay or global startup recovery is added here. Public output excludes the
    claim token and actor identity. Heartbeat failure cannot authorize a write:
    every reserve/complete/finish and quote guard rechecks the database lease.
    """
    if not controller._worker_slot.acquire(blocking=False):
        raise AgentStoreError('worker_busy')
    try:
        with controller._lock:
            if controller._closed:
                raise AgentStoreError('agent_unavailable')
        store, workspace = controller.store, controller.service.workspace
        claim = store.claim(workspace, worker_id, lease_seconds=lease_seconds)
        if claim is None:
            return None
        actor = Actor(claim['actor_id'])
        stopped = threading.Event()
        interval = max(.01, min(float(lease_seconds) / 3, 1.0))

        def heartbeat():
            renewed = deepcopy(claim)
            while not stopped.wait(interval):
                try:
                    renewed = store.heartbeat(renewed, lease_seconds=lease_seconds)
                except Exception:
                    # No raw exception/body logging and no heartbeat retry. The
                    # authoritative lease gates fence a late execution response.
                    return

        pulse = threading.Thread(target=heartbeat, name='airline-queue-heartbeat', daemon=True)
        pulse.start()
        try:
            with store.bound(claim):
                run = store.get(workspace, actor.user_id, claim['run_id'])
                controller._execute(actor, run)
        finally:
            stopped.set()
            pulse.join(timeout=3)
        run = store.get(workspace, actor.user_id, claim['run_id'])
        queue = {key: deepcopy(run['queue'][key]) for key in
                 ('state', 'generation', 'attempts', 'lease_until') if key in run.get('queue', {})}
        return {'run_id': run['run_id'], 'state': run['state'], 'queue': queue}
    finally:
        controller._worker_slot.release()
