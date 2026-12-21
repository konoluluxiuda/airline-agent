"""Actual PostgreSQL queue/lease/graph contracts; explicit A11 config only.

This suite is run by airline_postgres_probe.py, never by the SQLite regression.
Workers use local fixtures. Private DSNs/claim tokens stay in private IPC/state.
"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import secrets
import sys
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests'))
import test_airline_agent_runtime as facts
from support_workbench.airline.agent_runtime import RagFeedbackFixture
from support_workbench.airline.agent_store import AgentStoreError
from support_workbench.airline.contracts import Actor, AirlineError
from support_workbench.airline.policy_index import PolicyIndex
from support_workbench.airline.repository import PostgresRepository, StorageConflict
from support_workbench.airline.service import AirlineService
from support_workbench.airline_postgres import PostgresQueueStore, PostgresQueuedAgentController
from support_workbench.airline_queue_runtime import run_once


def configuration():
    value = os.environ.get('AIRLINE_A11_CONFIG')
    if not value:
        raise RuntimeError('explicit_a11_private_config_required')
    path = Path(value)
    info = path.lstat()
    if (not path.is_absolute() or path.is_symlink() or not path.is_file()
            or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1):
        raise RuntimeError('private_a11_config_required')
    return json.loads(path.read_text())


def process_job(config, schema, mode, gate, pipe):
    try:
        store = PostgresQueueStore(json.loads(Path(config).read_text())['dsn'], schema)
        if mode == 'claim':
            pipe.send({'ready': True})
        gate.wait(10)
        claim = store.claim('pg-queue-test', 'process-' + str(os.getpid()),
                            lease_seconds=10 if mode == 'claim' else 1)
        if mode in {'model', 'tool'} and claim:
            with store.bound(claim):
                store.reserve(claim['workspace'], claim['actor_id'], claim['run_id'], mode)
        pipe.send(claim)
        pipe.close()
        if mode != 'claim':
            os._exit(17)
    except BaseException:
        pipe.send({'error': 'child_failed'})
        pipe.close()


class PostgreSQLQueue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = configuration()
        facts.AirlineAgentRuntime.setUpClass.__func__(cls)

    def setUp(self):
        self.dsn = self.config['dsn']
        self.schema = 'airline_q_test_' + uuid4().hex
        self.store = PostgresQueueStore(self.dsn, self.schema, create=True)
        self.addCleanup(self.drop, self.schema)
        self.scope = ('pg-queue-test', 'owner')
        self.controllers = []
        self.addCleanup(self.close_controllers)

    def drop(self, schema):
        with psycopg.connect(self.dsn) as connection:
            connection.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(schema)))

    def close_controllers(self):
        for controller in self.controllers:
            controller.close(wait=True)

    def start(self, request='request', revision=1, key=None, store=None):
        return (store or self.store).start(*self.scope, request, revision, key or uuid4().hex)

    def get(self, run, store=None):
        return (store or self.store).get(*self.scope, run['run_id'])

    def reject(self, code, operation):
        with self.assertRaises(AgentStoreError) as raised:
            operation()
        self.assertEqual(raised.exception.code, code)
        self.assertEqual(str(raised.exception), code)

    def query(self, statement, parameters=()):
        with psycopg.connect(self.dsn) as connection:
            connection.execute(sql.SQL('SET LOCAL search_path TO {}, pg_catalog').format(sql.Identifier(self.schema)))
            return connection.execute(statement, parameters or None).fetchall()

    def expire(self, claim):
        began = time.monotonic()
        # Consult the database clock; host wall clock is not lease authority.
        while True:
            with psycopg.connect(self.dsn) as connection:
                now = float(connection.execute('SELECT extract(epoch FROM clock_timestamp())').fetchone()[0])
            if now >= claim['lease_until'] + .02:
                return time.monotonic() - began
            time.sleep(min(.025, max(.001, claim['lease_until'] - now)))

    def child(self, mode, gate=None):
        ctx = multiprocessing.get_context('spawn')
        gate = gate or ctx.Event()
        parent, child = ctx.Pipe(duplex=False)
        process = ctx.Process(target=process_job,
            args=(os.environ['AIRLINE_A11_CONFIG'], self.schema, mode, gate, child))
        process.start()
        child.close()
        def cleanup():
            if process.is_alive():
                process.kill()
            process.join(5)
            parent.close()
        self.addCleanup(cleanup)
        return process, parent, gate

    def test_atomic_idempotent_enqueue_reopen_owner_workspace_and_fifo(self):
        first = self.start(key='idempotent')
        second = self.start('second')
        opened = PostgresQueueStore(self.dsn, self.schema)
        self.assertEqual(self.start(key='idempotent', store=opened)['run_id'], first['run_id'])
        self.assertFalse(self.start(key='idempotent')['created'])
        self.assertEqual(first['counters']['models'], 0)
        self.assertEqual(first['counters']['tools'], 0)
        self.reject('access_denied', lambda: self.store.get(self.scope[0], 'other', first['run_id']))
        self.reject('access_denied', lambda: self.store.get('other-workspace', 'owner', first['run_id']))
        self.assertEqual(opened.claim(self.scope[0], 'one')['run_id'], first['run_id'])
        self.assertEqual(opened.claim(self.scope[0], 'two')['run_id'], second['run_id'])
        self.assertIsNone(opened.claim(self.scope[0], 'three'))
        self.assertNotIn('token', self.get(first)['queue'])

    def test_capacity_rejection_rolls_back_request_run_event_and_job(self):
        import support_workbench.airline_queue as queue
        with patch.object(queue, 'CAPACITY', 1):
            self.start()
            self.reject('queue_full', lambda: self.start('overflow', key='overflow'))
        for table in ('airline_agent_requests', 'airline_agent_runs', 'airline_agent_events', 'airline_queue_jobs'):
            self.assertEqual(self.query('SELECT count(*) FROM ' + table)[0][0], 1)
        self.assertIsNone(self.store.lookup_start(*self.scope, 'overflow', 1, 'overflow'))

    def test_two_spawned_consumers_claim_one_job_once(self):
        run = self.start()
        gate = multiprocessing.get_context('spawn').Event()
        children = [self.child('claim', gate) for _ in range(2)]
        for _, pipe, _ in children:
            self.assertTrue(pipe.poll(12))
            self.assertEqual(pipe.recv(), {'ready': True})
        gate.set()
        outcomes = []
        for process, pipe, _ in children:
            self.assertTrue(pipe.poll(12))
            outcomes.append(pipe.recv())
            process.join(5)
            self.assertEqual(process.exitcode, 0)
        claimed = [x for x in outcomes if x is not None]
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]['run_id'], run['run_id'])
        self.assertEqual(self.get(run)['queue']['attempts'], 1)

    def test_actual_hard_exit_preserves_reserved_model_and_tool_without_replay(self):
        for mode in ('zero', 'model', 'tool'):
            with self.subTest(mode=mode):
                run = self.start(mode)
                process, pipe, gate = self.child(mode)
                gate.set()
                self.assertTrue(pipe.poll(12))
                claim = pipe.recv()
                self.assertIn('token', claim)
                process.join(5)
                self.assertEqual(process.exitcode, 17)
                self.expire(claim)
                counts = self.store.reap(self.scope[0])
                result = self.get(run)
                self.assertEqual(result['deadline_at'], run['deadline_at'])
                if mode == 'zero':
                    self.assertEqual(counts['requeued'], 1)
                    new = self.store.claim(self.scope[0], 'new-zero')
                    self.assertEqual(new['generation'], 2)
                    self.assertEqual(result['counters']['models'], 0)
                    self.store.cancel(*self.scope, run['run_id'])
                else:
                    self.assertEqual(counts['unknown'], 1)
                    self.assertEqual(result['state'], 'unknown')
                    self.assertEqual(result['dispatches'][0]['state'], 'reserved_unknown')
                    self.assertEqual(result['counters'][mode + 's'], 1)
                    self.assertIsNone(self.store.claim(self.scope[0], 'no-replay'))

    def test_expired_owner_cannot_heartbeat_dispatch_deliver_or_guard_new_owner(self):
        run = self.start()
        old = self.store.claim(self.scope[0], 'old', lease_seconds=1)
        self.expire(old)
        self.reject('lease_lost', lambda: self.store.heartbeat(old))
        new = self.store.claim(self.scope[0], 'new')
        self.assertEqual(new['generation'], 2)
        with self.store.bound(old):
            self.reject('lease_lost', lambda: self.store.reserve(*self.scope, run['run_id'], 'model'))
            self.reject('lease_lost', lambda: self.store.complete(*self.scope, run['run_id'], 'missing', {}))
            self.reject('lease_lost', lambda: self.store.finish(*self.scope, run['run_id'], 'completed', {}, []))
            def guarded():
                with self.store.effect_guard():
                    self.fail('old owner entered business guard')
            self.reject('lease_lost', guarded)
        with self.store.bound(new):
            dispatch = self.store.reserve(*self.scope, run['run_id'], 'model')
            self.store.complete(*self.scope, run['run_id'], dispatch, {})
        self.assertEqual(self.get(run)['queue']['generation'], 2)

    def test_waiting_for_transaction_lock_uses_fresh_database_time(self):
        run = self.start()
        claim = self.store.claim(self.scope[0], 'clock', lease_seconds=1)
        entered = threading.Event()
        def delayed_heartbeat():
            entered.set()
            try:
                self.store.heartbeat(claim)
                return 'incorrectly-renewed'
            except AgentStoreError as error:
                return error.code
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.store._transaction():
                future = pool.submit(delayed_heartbeat)
                self.assertTrue(entered.wait(2))
                time.sleep(1.1)
                self.assertFalse(future.done())
            self.assertEqual(future.result(4), 'lease_lost')
        self.assertEqual(self.get(run)['queue']['lease_until'], claim['lease_until'])

    def test_host_wall_clock_skew_cannot_expire_or_extend_database_lease(self):
        with patch('time.time', return_value=1.0):
            run = self.start()
            claim = self.store.claim(self.scope[0], 'skewed-host', lease_seconds=1)
        with psycopg.connect(self.dsn) as connection:
            database_now = float(connection.execute('SELECT extract(epoch FROM clock_timestamp())').fetchone()[0])
        self.assertLess(abs(run['started_at'] - database_now), 3)
        self.expire(claim)
        with patch('time.time', return_value=1.0):
            self.reject('lease_lost', lambda: self.store.heartbeat(claim))
        self.assertEqual(self.get(run)['queue']['lease_until'], claim['lease_until'])

    def test_request_budgets_survive_revisions_and_new_connections(self):
        for kind, per_run, total in (('model', 4, 12), ('tool', 6, 18)):
            with self.subTest(kind=kind):
                for revision in (1, 2, 3):
                    run = self.start(kind, revision)
                    claim = self.store.claim(self.scope[0], kind, lease_seconds=10)
                    with self.store.bound(claim):
                        for _ in range(per_run):
                            dispatch = self.store.reserve(*self.scope, run['run_id'], kind)
                            self.store.complete(*self.scope, run['run_id'], dispatch, {})
                        self.store.finish(*self.scope, run['run_id'], 'completed', {}, [])
                self.store = PostgresQueueStore(self.dsn, self.schema)
                run = self.start(kind, 4)
                claim = self.store.claim(self.scope[0], kind)
                with self.store.bound(claim):
                    self.reject('request_' + kind + '_budget',
                        lambda: self.store.reserve(*self.scope, run['run_id'], kind))
                self.assertEqual(self.get(run)['counters']['total_' + kind + 's'], total)
                self.assertEqual(self.get(run)['state'], 'limit')

    def test_cancel_discards_late_feedback_and_never_uncharges(self):
        run = self.start()
        claim = self.store.claim(self.scope[0], 'cancel')
        with self.store.bound(claim):
            dispatch = self.store.reserve(*self.scope, run['run_id'], 'model')
            self.store.cancel(*self.scope, run['run_id'])
            self.reject('run_not_active', lambda: self.store.complete(*self.scope, run['run_id'], dispatch, {}))
        saved = self.get(run)
        self.assertEqual(saved['state'], 'cancelled')
        self.assertEqual(saved['queue']['state'], 'cancelled')
        self.assertEqual(saved['model_calls'], 1)
        self.assertEqual(saved['dispatches'][0]['discard_count'], 1)
        self.assertIsNone(saved['action'])

    def test_unknown_tool_blocks_same_revision_but_next_revision_retains_charge(self):
        run = self.start()
        claim = self.store.claim(self.scope[0], 'pending-tool', lease_seconds=1)
        with self.store.bound(claim):
            self.store.reserve(*self.scope, run['run_id'], 'tool')
        self.expire(claim)
        self.store.reap(self.scope[0])
        self.reject('unresolved_tool_dispatch', lambda: self.start(key='different-key'))
        revised = self.start(revision=2)
        self.assertEqual(revised['request_tool_calls'], 1)
        self.assertEqual(revised['tool_calls'], 0)

    def test_completed_dispatch_loss_is_failed_and_deadline_is_never_reset(self):
        run = self.start()
        claim = self.store.claim(self.scope[0], 'completed-tool', lease_seconds=1)
        with self.store.bound(claim):
            dispatch = self.store.reserve(*self.scope, run['run_id'], 'tool')
            self.store.complete(*self.scope, run['run_id'], dispatch, {})
        self.expire(claim)
        self.store.reap(self.scope[0])
        self.assertEqual(self.get(run)['state'], 'failed')
        self.assertIsNone(self.store.claim(self.scope[0], 'no-graph-replay'))
        expired = self.start('deadline')
        self.query("UPDATE airline_agent_runs SET deadline_at=extract(epoch FROM clock_timestamp())-1 WHERE run_id=%s RETURNING run_id", (expired['run_id'],))
        self.assertIsNone(self.store.claim(self.scope[0], 'expired'))
        self.assertEqual(self.get(expired)['state'], 'limit')

    def test_existing_schema_and_runtime_corruption_fail_closed_without_reset(self):
        self.start()
        with psycopg.connect(self.dsn) as connection:
            connection.execute(sql.SQL('DROP INDEX {}.airline_queue_ready').format(sql.Identifier(self.schema)))
        self.reject('store_schema_mismatch', lambda: PostgresQueueStore(self.dsn, self.schema))
        # Existing objects are not a fresh ledger even with explicit creation.
        self.reject('store_schema_exists', lambda: PostgresQueueStore(self.dsn, self.schema, create=True))
        self.drop(self.schema)
        self.reject('store_schema_missing', lambda: self.store.stats(self.scope[0]))
        self.reject('store_schema_missing', lambda: PostgresQueueStore(self.dsn, self.schema))

    def test_database_role_cannot_read_server_files_or_escalate(self):
        with psycopg.connect(self.dsn) as connection:
            role = connection.execute('SELECT rolsuper,rolcreaterole,rolcreatedb FROM pg_roles WHERE rolname=current_user').fetchone()
            self.assertEqual(role, (False, False, False))
        for statement in ("SELECT pg_read_file('/etc/passwd')", 'CREATE ROLE airline_forbidden SUPERUSER'):
            with self.subTest(statement=statement), psycopg.connect(self.dsn) as connection:
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    connection.execute(statement)

    def business(self):
        schema = 'airline_graph_' + uuid4().hex
        self.addCleanup(self.drop, schema)
        self.repository = PostgresRepository(self.dsn, schema)
        self.service = AirlineService(self.repository)
        self.service.seed_snapshot(deepcopy(self.snapshot), self.policy, self.members)
        controller = PostgresQueuedAgentController(self.service, self.store,
            model_factory=RagFeedbackFixture, policy_index=PolicyIndex.load())
        self.controllers.append(controller)
        return controller

    def business_snapshot(self):
        with self.repository.transaction(self.service.workspace) as tx:
            return {kind: tx.list(kind) for kind in ('profile', 'reservation', 'flight', 'confirmation', 'receipt', 'ledger', 'policy')}

    def test_actual_graph_policy_flight_quote_feedback_with_postgres_business_and_queue(self):
        controller = self.business()
        owner = Actor('owner')
        request = self.service.create_request(owner, '0BMOWC',
                    'flight change policy 2024-05-16 HAT008 economy gift_card_1617909')
        before = self.business_snapshot()
        run = controller.start(owner, request['request_id'], 1, 'pg-graph')
        self.assertEqual(run['queue']['state'], 'queued')
        self.assertEqual(run['model_calls'], 0)
        summary = run_once(controller, 'pg-actual-graph')
        saved = controller.get(owner, run['run_id'])
        self.assertEqual(summary['state'], 'proposal_ready')
        self.assertEqual(saved['counters'], {'models': 4, 'tools': 4, 'total_models': 4, 'total_tools': 4})
        self.assertEqual(before, self.business_snapshot())
        quote = self.service.get_quote(owner, saved['action']['quote_id'])
        self.assertEqual(quote['proposal']['delta_cents'], 4200)
        self.assertTrue(saved['action']['host_policy_evidence']['parents'])
        self.assertIsNone(run_once(controller, 'no-duplicate'))
        with self.repository.transaction(self.service.workspace) as tx:
            self.assertEqual([x['event'] for x in tx.events()], ['proposal_created'])
        self.assertEqual(controller.capabilities()['queue_backend'], 'postgresql-schema-advisory-lock')

    def test_business_commit_before_missing_tool_feedback_stays_unknown_and_queryable(self):
        controller = self.business()
        owner = Actor('owner')
        request = self.service.create_request(owner, '0BMOWC', 'explicit target')
        run = controller.start(owner, request['request_id'], 1, 'quote-gap')
        claim = self.store.claim(self.service.workspace, 'quote-gap', lease_seconds=1)
        before = self.business_snapshot()
        with self.store.bound(claim):
            self.store.reserve(self.service.workspace, 'owner', run['run_id'], 'tool')
            # Two independent PG transactions: quote commits; no completion is
            # recorded. This deliberately does NOT claim cross-store atomicity.
            with self.store.effect_guard():
                quote = self.service.quote_change(owner, request['request_id'], 1,
                    'HAT008', '2024-05-16', 'economy', 'gift_card_1617909')
        self.expire(claim)
        self.store.reap(self.service.workspace)
        saved = self.store.get(self.service.workspace, 'owner', run['run_id'])
        self.assertEqual(saved['state'], 'unknown')
        self.assertEqual(saved['tool_calls'], 1)
        self.assertEqual(self.service.get_quote(owner, quote['quote_id'])['digest'], quote['digest'])
        self.assertEqual(before, self.business_snapshot())
        self.assertIsNone(self.store.claim(self.service.workspace, 'no-replay'))

    def test_http_owner_viewer_and_revocation_gates_on_postgres(self):
        from fastapi.testclient import TestClient
        from support_workbench.airline.api import create_app
        controller = self.business()
        tokens = {name: secrets.token_urlsafe(24) for name in ('owner', 'other', 'viewer')}
        app = create_app(self.service, {hashlib.sha256(value.encode()).hexdigest(): name for name,value in tokens.items()}, agent=controller)
        headers = lambda name: {'Authorization': 'Bearer ' + tokens[name]}
        with TestClient(app) as client:
            self.assertEqual(client.get('/session').status_code, 401)
            request = client.post('/requests', json={'reservation_id': '0BMOWC', 'text': 'flight change policy'}, headers=headers('owner'))
            self.assertEqual(request.status_code, 200)
            rid = request.json()['request_id']
            endpoint = '/requests/' + rid + '/agent-runs'
            self.assertEqual(client.post(endpoint, json={'revision':1,'start_key':'viewer'}, headers=headers('viewer')).status_code, 403)
            self.assertEqual(client.post(endpoint, json={'revision':1,'start_key':'other'}, headers=headers('other')).status_code, 403)
            run = client.post(endpoint, json={'revision':1,'start_key':'owner'}, headers=headers('owner')).json()
            self.assertEqual(client.get('/agent-runs/' + run['run_id'], headers=headers('other')).status_code, 403)
            with self.repository.transaction(self.service.workspace, write=True) as tx:
                tx.put_member('owner', 'traveler', self.members['owner']['owner_id'], active=False)
            summary = run_once(controller, 'revoked')
            self.assertEqual(summary['state'], 'cancelled')
            persisted = self.store.get(self.service.workspace, 'owner', run['run_id'])
            self.assertEqual(persisted['model_calls'], 0)
            self.assertEqual(persisted['tool_calls'], 0)
            self.assertEqual(client.get('/agent-runs/' + run['run_id'], headers=headers('owner')).status_code, 403)


if __name__ == '__main__':
    unittest.main()
