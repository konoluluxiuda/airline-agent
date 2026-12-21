"""A9 independent queue/worker acceptance with disposable public-source state.

No provider, network, formal runtime or credential is used. Process tests use
OS pipes and a pre-created temporary SQLite queue, not a network broker.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from importlib.util import find_spec
import builtins
import io
import multiprocessing
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'tests'))
from support_workbench.airline.agent_store import AgentStore, AgentStoreError
from support_workbench.airline.contracts import Actor, AirlineError
from support_workbench.airline_queue import QueueStore
import support_workbench.airline_queue as queue_module


@contextmanager
def offline_only():
    original_builtin, original_io = builtins.open, io.open
    def guard(file):
        if isinstance(file, int): return
        path = Path(os.fsdecode(os.fspath(file))).resolve()
        if ('runtime' in path.parts or path.name in {'credentials.json', 'deepseek.key', '.env'}
                or path.name.startswith('.env.') or path.suffix == '.key'):
            raise AssertionError('queue_test_forbidden_formal_state_or_key')
    def opened(original, file, *args, **kwargs):
        guard(file)
        return original(file, *args, **kwargs)
    with patch.object(builtins, 'open', lambda f, *a, **k: opened(original_builtin, f, *a, **k)), \
         patch.object(io, 'open', lambda f, *a, **k: opened(original_io, f, *a, **k)), \
         patch.object(socket, 'socket', side_effect=AssertionError('queue_test_network_forbidden')), \
         patch.object(socket, 'create_connection', side_effect=AssertionError('queue_test_network_forbidden')), \
         patch.dict(os.environ, {'LANGCHAIN_TRACING_V2': 'false', 'LANGSMITH_TRACING': 'false', 'LANGCHAIN_TRACING': 'false'}):
        yield


def claim_process(path, worker, gate, pipe):
    """Spawn target: only a synthetic temporary DB and local pipe are passed."""
    try:
        with offline_only():
            store = QueueStore(path, clock=lambda: 1000.0)
            pipe.send({'ready': True})
            if not gate.wait(8): raise RuntimeError('process_gate_timeout')
            pipe.send({'claim': store.claim('queue-test', worker, lease_seconds=10)})
    except BaseException as error:
        pipe.send({'error': getattr(error, 'code', type(error).__name__)})
    finally:
        pipe.close()


def crash_process(path, kind, pipe):
    """Commit a claim/optional reservation, then really exit without cleanup."""
    try:
        with offline_only():
            store = QueueStore(path, clock=lambda: 1000.0)
            claim = store.claim('queue-test', 'crashing-worker', lease_seconds=10)
            dispatch = None
            if kind is not None:
                with store.bound(claim):
                    dispatch = store.reserve('queue-test', 'traveler-test', claim['run_id'], kind)
            pipe.send({'claim': claim, 'dispatch': dispatch})
            os._exit(17)
    except BaseException as error:
        pipe.send({'error': getattr(error, 'code', type(error).__name__)})
        os._exit(18)


class AirlineQueueStore(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='airline-queue-test-')
        self.addCleanup(self.temp.cleanup)
        self.offline = offline_only()
        self.offline.__enter__()
        self.addCleanup(self.offline.__exit__, None, None, None)
        self.path = Path(self.temp.name) / 'queue.sqlite3'
        self.now = [1000.0]
        self.store = QueueStore(self.path, clock=lambda: self.now[0])
        self.workspace, self.actor = 'queue-test', 'traveler-test'

    def start(self, request='request', revision=1, key='start', store=None):
        return (store or self.store).start(self.workspace, self.actor, request, revision, key)

    def get(self, run, store=None):
        return (store or self.store).get(self.workspace, self.actor, run['run_id'])

    def claim(self, worker='worker', store=None):
        return (store or self.store).claim(self.workspace, worker, lease_seconds=10)

    def reserve(self, run, kind='model'):
        return self.store.reserve(self.workspace, self.actor, run['run_id'], kind)

    def complete(self, run, dispatch):
        return self.store.complete(self.workspace, self.actor, run['run_id'], dispatch, {'ok': True})

    def finish(self, run):
        return self.store.finish(self.workspace, self.actor, run['run_id'], 'completed',
                                 {'type': 'answer', 'message': 'fixture complete'}, [])

    def rejected(self, operation, codes=None):
        with self.assertRaises(AgentStoreError) as raised:
            operation()
        if codes is not None: self.assertIn(raised.exception.code, codes)
        return raised.exception.code

    def test_atomic_enqueue_same_key_and_reopen_preserve_one_job(self):
        first = self.start()
        replay = self.start()
        self.assertTrue(first['created'])
        self.assertFalse(replay['created'])
        self.assertEqual(first['run_id'], replay['run_id'])
        self.assertEqual(first['queue']['state'], 'queued')
        self.assertNotIn('token', first['queue'])
        self.assertEqual(self.store.stats(self.workspace)['states'], {'queued': 1})
        reopened = QueueStore(self.path, clock=lambda: self.now[0])
        claimed = self.claim(store=reopened)
        self.assertEqual(claimed['run_id'], first['run_id'])
        self.assertEqual(self.get(first, reopened)['queue']['state'], 'leased')
        self.assertIsNone(self.claim('other', reopened))

    def test_queue_capacity_failure_rolls_back_new_run_request_and_event(self):
        with patch.object(queue_module, 'CAPACITY', 1):
            first = self.start()
            self.rejected(lambda: self.start(request='second', key='second'), {'queue_full'})
            self.assertIsNone(self.store.current(self.workspace, self.actor, 'second', 1))
            self.assertIsNone(self.store.lookup_start(self.workspace, self.actor, 'second', 1, 'second'))
            self.assertEqual(self.store.stats(self.workspace)['states'], {'queued': 1})
            raw = sqlite3.connect(self.path)
            try:
                for table in ('airline_agent_runs', 'airline_agent_requests', 'airline_queue_jobs'):
                    self.assertEqual(raw.execute('SELECT count(*) FROM ' + table).fetchone()[0], 1)
            finally: raw.close()
            self.assertEqual(self.get(first)['counters']['models'], 0)

    def test_two_spawned_processes_claim_one_run_exactly_once(self):
        run = self.start()
        context = multiprocessing.get_context('spawn')
        gate = context.Event()
        processes, readers = [], []
        try:
            for number in range(2):
                reader, writer = context.Pipe(duplex=False)
                process = context.Process(target=claim_process, args=(str(self.path), 'worker-' + str(number), gate, writer))
                process.start()
                writer.close()
                processes.append(process)
                readers.append(reader)
            for reader in readers:
                self.assertTrue(reader.poll(8))
                self.assertEqual(reader.recv(), {'ready': True})
            gate.set()
            results = []
            for reader in readers:
                self.assertTrue(reader.poll(8))
                results.append(reader.recv())
            for process in processes:
                process.join(8)
                self.assertEqual(process.exitcode, 0)
            self.assertTrue(all('claim' in result for result in results), results)
            winners = [result['claim'] for result in results if result['claim'] is not None]
            self.assertEqual(len(winners), 1)
            self.assertEqual(winners[0]['run_id'], run['run_id'])
            self.assertEqual(self.get(run)['queue']['attempts'], 1)
        finally:
            gate.set()
            for process in processes:
                if process.is_alive(): process.terminate()
                process.join(3)
            for reader in readers: reader.close()

    def test_expired_untouched_run_requeues_with_new_epoch_not_new_deadline(self):
        run = self.start()
        old = self.claim()
        self.now[0] += 11
        self.assertEqual(self.store.reap(self.workspace)['requeued'], 1)
        new = self.claim('replacement')
        self.assertEqual(new['run_id'], old['run_id'])
        self.assertGreater(new['generation'], old['generation'])
        self.assertNotEqual(new['token'], old['token'])
        self.assertEqual(self.get(run)['deadline_at'], run['deadline_at'])
        self.assertEqual(self.get(run)['counters']['models'], 0)

    def test_real_process_death_only_reclaims_zero_dispatch_without_resetting_facts(self):
        context = multiprocessing.get_context('spawn')
        for kind in (None, 'model', 'tool'):
            with self.subTest(dispatch_kind=kind):
                now = [1000.0]
                path = Path(self.temp.name) / ('death-' + str(kind) + '.sqlite3')
                store = QueueStore(path, clock=lambda: now[0])
                run = self.start(store=store)
                reader, writer = context.Pipe(duplex=False)
                process = context.Process(target=crash_process, args=(str(path), kind, writer))
                try:
                    process.start()
                    writer.close()
                    self.assertTrue(reader.poll(8))
                    committed = reader.recv()
                    self.assertIn('claim', committed, committed)
                    process.join(8)
                    self.assertEqual(process.exitcode, 17)
                    # Only lease time is simulated. The child actually died
                    # through os._exit, leaving no application cleanup path.
                    now[0] += 11
                    reopened = QueueStore(path, clock=lambda: now[0])
                    reaped = reopened.reap(self.workspace)
                    saved = self.get(run, reopened)
                    self.assertEqual(saved['deadline_at'], run['deadline_at'])
                    if kind is None:
                        self.assertEqual(reaped['requeued'], 1)
                        again = self.claim('replacement', reopened)
                        self.assertEqual(again['run_id'], run['run_id'])
                        self.assertGreater(again['generation'], committed['claim']['generation'])
                        self.assertEqual(saved['counters'], {'models': 0, 'tools': 0, 'total_models': 0, 'total_tools': 0})
                    else:
                        self.assertEqual(reaped['unknown'], 1)
                        self.assertEqual(saved['state'], 'unknown')
                        self.assertIsNone(self.claim('replacement', reopened))
                        self.assertEqual(len(saved['dispatches']), 1)
                        self.assertEqual(saved['dispatches'][0]['state'], 'reserved_unknown')
                        self.assertEqual(saved['counters'][kind + 's'], 1)
                        self.assertEqual(saved['counters']['total_' + kind + 's'], 1)
                        if kind == 'tool':
                            self.rejected(lambda: self.start(key='unsafe-after-death', store=reopened), {'unresolved_tool_dispatch'})
                            revised = self.start(revision=2, key='revised-after-death', store=reopened)
                            self.assertEqual(revised['revision'], 2)
                            self.assertEqual(revised['counters']['total_tools'], 1)
                finally:
                    if process.is_alive(): process.terminate()
                    process.join(3)
                    reader.close()

    def test_old_epoch_cannot_reserve_complete_finish_or_kill_new_owner(self):
        run = self.start()
        old = self.claim()
        self.now[0] += 11
        self.store.reap(self.workspace)
        new = self.claim('replacement')
        with self.store.bound(new): dispatch = self.reserve(run)
        for action in (lambda: self.reserve(run), lambda: self.complete(run, dispatch), lambda: self.finish(run)):
            with self.subTest(action=action), self.store.bound(old): self.rejected(action, {'lease_lost'})
        current = self.get(run)
        self.assertEqual(current['state'], 'running')
        self.assertEqual(current['queue']['generation'], new['generation'])
        self.assertEqual(current['counters']['models'], 1)
        with self.store.bound(new):
            self.complete(run, dispatch)
            self.finish(run)
        self.assertEqual(self.get(run)['state'], 'completed')

    def test_unbound_and_forged_token_cannot_dispatch(self):
        run = self.start()
        claim = self.claim()
        self.rejected(lambda: self.reserve(run), {'worker_lease_required'})
        forged = claim | {'token': 'forged-token'}
        with self.store.bound(forged): self.rejected(lambda: self.reserve(run), {'lease_lost'})
        self.assertEqual(self.get(run)['counters']['models'], 0)

    def test_pending_dispatch_loss_is_unknown_completed_dispatch_loss_is_failed_neither_replays(self):
        for completed in (False, True):
            with self.subTest(completed=completed):
                run = self.start(request='request-' + str(completed), key='key-' + str(completed))
                claim = self.claim()
                with self.store.bound(claim):
                    dispatch = self.reserve(run)
                    if completed: self.complete(run, dispatch)
                self.now[0] += 11
                summary = self.store.reap(self.workspace)
                state = 'failed' if completed else 'unknown'
                self.assertEqual(summary[state], 1)
                self.assertEqual(self.get(run)['state'], state)
                self.assertIsNone(self.claim('replacement'))
                with self.store.bound(claim):
                    self.rejected(lambda: self.complete(run, dispatch), {'lease_lost', 'run_not_active'})
                self.assertEqual(self.get(run)['counters']['models'], 1)

    def test_pending_tool_blocks_same_revision_new_start_but_allows_new_revision(self):
        run = self.start()
        claim = self.claim()
        with self.store.bound(claim): self.reserve(run, 'tool')
        self.now[0] += 11
        self.store.reap(self.workspace)
        self.rejected(lambda: self.start(key='unsafe-replay'), {'unresolved_tool_dispatch'})
        self.assertIsNone(self.store.lookup_start(self.workspace, self.actor, 'request', 1, 'unsafe-replay'))
        next_run = self.start(revision=2, key='revised')
        self.assertEqual(next_run['revision'], 2)
        self.assertEqual(next_run['counters']['total_tools'], 1)

    def test_max_untouched_claims_and_original_deadline_are_finite(self):
        run = self.start()
        for number in range(3):
            self.assertIsNotNone(self.claim('worker-' + str(number)))
            self.now[0] += 11
            summary = self.store.reap(self.workspace)
            if number < 2: self.assertEqual(summary['requeued'], 1)
        self.assertEqual(self.get(run)['state'], 'failed')
        self.assertEqual(self.get(run)['queue']['attempts'], 3)
        self.assertIsNone(self.claim())
        second = self.start(request='deadline', key='deadline')
        self.now[0] = second['deadline_at']
        self.assertIsNone(self.claim())
        self.assertEqual(self.get(second)['state'], 'limit')

    def test_heartbeat_extends_database_lease_and_old_claim_snapshot_stays_usable(self):
        run = self.start()
        claim = self.claim()
        self.now[0] += 9
        refreshed = self.store.heartbeat(claim, lease_seconds=10)
        self.assertEqual(refreshed['token'], claim['token'])
        self.assertGreater(refreshed['lease_until'], claim['lease_until'])
        self.now[0] += 2
        self.assertEqual(self.store.reap(self.workspace)['requeued'], 0)
        with self.store.bound(claim): self.reserve(run)
        self.now[0] = refreshed['lease_until']
        self.rejected(lambda: self.store.heartbeat(claim), {'lease_lost'})

    def test_effect_guard_serializes_reaper_before_lost_quote_dispatch_is_fenced(self):
        run = self.start()
        claim = self.claim()
        with self.store.bound(claim): dispatch = self.reserve(run, 'tool')
        entered, finished = threading.Event(), threading.Event()
        other = QueueStore(self.path, clock=lambda: self.now[0])
        def reap():
            entered.set()
            try: return other.reap(self.workspace)
            finally: finished.set()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.store.bound(claim), self.store.effect_guard():
                self.now[0] += 11
                future = pool.submit(reap)
                self.assertTrue(entered.wait(2))
                self.assertFalse(finished.wait(.05), 'reaper crossed active quote guard')
            self.assertEqual(future.result(timeout=3)['unknown'], 1)
        self.assertEqual(self.get(run)['state'], 'unknown')
        with self.store.bound(claim): self.rejected(lambda: self.complete(run, dispatch), {'lease_lost', 'run_not_active'})

    def test_cancel_without_lease_works_for_queued_and_leased_jobs(self):
        for leased in (False, True):
            with self.subTest(leased=leased):
                run = self.start(request='request-' + str(leased), key='key-' + str(leased))
                if leased: self.claim()
                cancelled = self.store.cancel(self.workspace, self.actor, run['run_id'])
                self.assertEqual(cancelled['state'], 'cancelled')
                self.assertEqual(cancelled['queue']['state'], 'cancelled')
                self.assertIsNone(self.claim())

    def test_request_model_and_tool_budgets_survive_revisions_and_reopen(self):
        for kind, per_run, maximum in (('model', 4, 12), ('tool', 6, 18)):
            with self.subTest(kind=kind):
                for revision in (1, 2, 3):
                    run = self.start(request=kind, revision=revision, key=kind + str(revision))
                    claim = self.claim()
                    with self.store.bound(claim):
                        for _ in range(per_run): self.complete(run, self.reserve(run, kind))
                        self.finish(run)
                reopened = QueueStore(self.path, clock=lambda: self.now[0])
                run = self.start(request=kind, revision=4, key=kind + '4', store=reopened)
                claim = self.claim(store=reopened)
                with reopened.bound(claim):
                    self.rejected(lambda: reopened.reserve(self.workspace, self.actor, run['run_id'], kind), {'request_' + kind + '_budget'})
                saved = self.get(run, reopened)
                self.assertEqual(saved['state'], 'limit')
                self.assertEqual(saved['counters']['total_' + kind + 's'], maximum)
                self.assertEqual(saved['counters'][kind + 's'], 0)

    def test_legacy_schema_corruption_missing_runtime_file_and_recover_fail_closed(self):
        legacy = Path(self.temp.name) / 'legacy.sqlite3'
        AgentStore(legacy)
        self.rejected(lambda: QueueStore(legacy), {'store_schema_mismatch'})
        self.rejected(lambda: AgentStore(self.path), {'store_schema_mismatch'})
        self.rejected(lambda: self.store.recover(self.workspace), {'queue_reap_required'})
        raw = sqlite3.connect(self.path)
        try:
            raw.execute("UPDATE airline_queue_schema SET sha256='corrupt'")
            raw.commit()
        finally: raw.close()
        self.rejected(lambda: QueueStore(self.path), {'store_schema_mismatch'})
        self.path.unlink()
        self.rejected(lambda: self.store.stats(self.workspace), {'store_unavailable'})
        self.assertFalse(self.path.exists())


@unittest.skipUnless(find_spec('langchain') is not None, 'isolated airline graph environment required')
class AirlineQueueGraph(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import test_airline_agent_runtime as fixture
        with offline_only(): fixture.AirlineAgentRuntime.setUpClass.__func__(cls)
        cls.fixture = fixture

    def setUp(self):
        self.offline = offline_only()
        self.offline.__enter__()
        self.addCleanup(self.offline.__exit__, None, None, None)
        self.fixture.AirlineAgentRuntime.setUp(self)
        self.store = QueueStore(Path(self.temp.name) / 'queue.sqlite3', clock=lambda: self.now[0])
        from support_workbench.airline.policy_index import PolicyIndex
        from support_workbench.airline_queue_runtime import QueuedAgentController, run_once
        self.index, self.controller_type, self.run_once = PolicyIndex.load(), QueuedAgentController, run_once

    def close_controllers(self): self.fixture.AirlineAgentRuntime.close_controllers(self)
    def request(self, text=None): return self.fixture.AirlineAgentRuntime.request(self, text)
    def effects(self): return self.fixture.AirlineAgentRuntime.effects(self)

    def controller(self, factory=None, store=None):
        options = {'policy_index': self.index}
        if factory is not None: options['model_factory'] = factory
        controller = self.controller_type(self.service, store or self.store, **options)
        self.controllers.append(controller)
        return controller

    def test_start_persists_only_then_actual_graph_cross_thread_tools_quote_without_booking(self):
        from support_workbench.airline.agent_runtime import RagFeedbackFixture
        threads, models = [], []
        fixture = RagFeedbackFixture()
        def model(messages, definitions):
            models.append(1)
            return fixture(messages, definitions)
        original_quote = self.service.quote_change
        def quoted(*args, **kwargs):
            threads.append(threading.get_ident())
            self.assertIsNotNone(self.store.current_claim())
            return original_quote(*args, **kwargs)
        controller = self.controller(lambda: model)
        request = self.request('flight change policy 2024-05-16 HAT008 economy gift_card_1617909')
        before = self.effects()
        with patch.object(self.service, 'quote_change', quoted):
            run = controller.start(self.owner, request['request_id'], 1, 'queue-real-graph')
            self.assertEqual(run['queue']['state'], 'queued')
            self.assertEqual(run['counters']['models'], 0)
            self.assertEqual(run['counters']['tools'], 0)
            self.assertEqual(models, [])
            main_thread = threading.get_ident()
            summary = self.run_once(controller, 'worker-graph')
        saved = controller.get(self.owner, run['run_id'])
        self.assertEqual(summary['state'], 'proposal_ready')
        self.assertEqual(summary['queue']['state'], 'finished')
        self.assertNotIn('token', summary['queue'])
        self.assertNotIn('actor_id', summary)
        self.assertEqual(saved['counters']['models'], 4)
        self.assertEqual(saved['counters']['tools'], 4)
        self.assertEqual(len(models), 4)
        self.assertEqual(len(threads), 1)
        self.assertNotEqual(threads[0], main_thread)
        quote = self.service.get_quote(self.owner, saved['action']['quote_id'])
        self.assertEqual(quote['proposal']['delta_cents'], 4200)
        self.assertTrue(saved['action']['host_policy_evidence']['parents'])
        self.assertEqual(before, self.effects())
        self.assertEqual(controller.start(self.owner, request['request_id'], 1, 'queue-real-graph')['run_id'], run['run_id'])
        self.assertIsNone(self.run_once(controller, 'other-worker'))

    def test_queued_revoke_revision_and_cancel_prevent_first_model_dispatch(self):
        for reason in ('revoke', 'revision', 'cancel'):
            with self.subTest(reason=reason):
                calls = []
                controller = self.controller(lambda: lambda *_: calls.append(1) or {'type': 'answer', 'message': 'must not run'})
                request = self.request()
                run = controller.start(self.owner, request['request_id'], 1, 'queued-' + reason)
                if reason == 'revision': self.service.supplement(self.owner, request['request_id'], 1, 'new intent')
                if reason == 'cancel': controller.cancel(self.owner, run['run_id'])
                if reason == 'revoke':
                    with self.repo.transaction(self.service.workspace, write=True) as tx:
                        member = tx.member(self.owner.user_id)
                        tx.put_member(self.owner.user_id, member['role'], member['owner_id'], active=False)
                try:
                    self.run_once(controller, 'worker-' + reason)
                    saved = self.store.get(self.service.workspace, self.owner.user_id, run['run_id'])
                    self.assertEqual(saved['state'], 'cancelled')
                    self.assertEqual(saved['counters']['models'], 0)
                    self.assertEqual(saved['counters']['tools'], 0)
                    self.assertEqual(calls, [])
                finally:
                    if reason == 'revoke':
                        with self.repo.transaction(self.service.workspace, write=True) as tx:
                            tx.put_member(self.owner.user_id, member['role'], member['owner_id'], active=True)

    def test_cancel_and_lost_lease_fence_late_model_without_next_tool_or_delivery(self):
        for reason in ('cancel', 'lease'):
            with self.subTest(reason=reason):
                entered, release = threading.Event(), threading.Event()
                self.addCleanup(release.set)
                calls = []
                def model(*_):
                    calls.append(1)
                    entered.set()
                    self.assertTrue(release.wait(5))
                    return {'type': 'tool', 'name': 'quote_change', 'arguments': {
                        'target_flight_number': 'HAT008', 'target_date': '2024-05-16',
                        'cabin': 'economy', 'payment_id': 'gift_card_1617909'}}
                controller = self.controller(lambda: model)
                request = self.request()
                run = controller.start(self.owner, request['request_id'], 1, 'late-' + reason)
                before = self.effects()
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(self.run_once, controller, 'blocked-' + reason)
                    self.assertTrue(entered.wait(5))
                    if reason == 'cancel': controller.cancel(self.owner, run['run_id'])
                    else:
                        self.now[0] += 11
                        self.assertEqual(self.store.reap(self.service.workspace)['unknown'], 1)
                    release.set()
                    future.result(timeout=8)
                saved = controller.get(self.owner, run['run_id'])
                self.assertEqual(saved['state'], 'cancelled' if reason == 'cancel' else 'unknown')
                self.assertIsNone(saved['action'])
                self.assertEqual(saved['counters']['models'], 1)
                self.assertEqual(saved['counters']['tools'], 1)
                self.assertEqual(calls, [1])
                self.assertEqual(before, self.effects())
                self.assertIsNone(self.service.get_request(self.owner, request['request_id'])['quote_id'])
                self.assertIsNone(self.run_once(controller, 'replacement'))

    def test_worker_automatically_heartbeats_and_stops_pulse_on_terminal_run(self):
        from support_workbench.airline_queue_runtime import run_once
        store = QueueStore(Path(self.temp.name) / 'heartbeat.sqlite3', clock=time.monotonic)
        entered, release, pulsed = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(release.set)
        original = store.heartbeat
        def pulse(*args, **kwargs):
            result = original(*args, **kwargs)
            pulsed.set()
            return result
        def model(*_):
            entered.set()
            self.assertTrue(release.wait(5))
            return {'type': 'needs_info', 'message': 'Please provide the target date.'}
        controller = self.controller(lambda: model, store=store)
        request = self.request()
        run = controller.start(self.owner, request['request_id'], 1, 'auto-heartbeat')
        with patch.object(store, 'heartbeat', pulse), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(run_once, controller, 'heartbeat-worker', lease_seconds=1)
            self.assertTrue(entered.wait(5))
            self.assertTrue(pulsed.wait(3))
            release.set()
            self.assertEqual(future.result(timeout=8)['state'], 'needs_info')
        self.assertEqual(store.get(self.service.workspace, self.owner.user_id, run['run_id'])['queue']['state'], 'finished')

    def test_one_controller_rejects_second_worker_before_claim_and_releases_slot(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        calls = []
        def model(*_):
            calls.append(1)
            entered.set()
            self.assertTrue(release.wait(5))
            return {'type': 'needs_info', 'message': 'Please provide the target date.'}
        controller = self.controller(lambda: model)
        first_request, second_request = self.request(), self.request()
        first = controller.start(self.owner, first_request['request_id'], 1, 'slot-first')
        second = controller.start(self.owner, second_request['request_id'], 1, 'slot-second')
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.run_once, controller, 'first-worker')
            self.assertTrue(entered.wait(5))
            with self.assertRaises(AgentStoreError) as raised:
                self.run_once(controller, 'concurrent-worker')
            self.assertEqual(raised.exception.code, 'worker_busy')
            untouched = controller.get(self.owner, second['run_id'])
            self.assertEqual(untouched['queue']['state'], 'queued')
            self.assertEqual(untouched['queue']['attempts'], 0)
            self.assertEqual(untouched['counters']['models'], 0)
            release.set()
            self.assertEqual(future.result(timeout=8)['run_id'], first['run_id'])
        # Claim errors and empty queues must also release the acquired slot.
        with self.assertRaises(AgentStoreError) as raised:
            self.run_once(controller, '')
        self.assertEqual(raised.exception.code, 'invalid_argument')
        self.assertEqual(self.run_once(controller, 'second-worker')['run_id'], second['run_id'])
        self.assertIsNone(self.run_once(controller, 'empty-worker'))
        self.assertIsNone(self.run_once(controller, 'empty-worker-again'))
        self.assertEqual(calls, [1, 1])


if __name__ == '__main__': unittest.main()
