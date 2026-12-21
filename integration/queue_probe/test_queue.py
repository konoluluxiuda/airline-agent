import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'integration/postgres_probe'), str(ROOT / 'integration/workflow_probe')]
import test_postgres as pg
import test_workflow as contracts
from support_workbench.guard import Rejected
from support_workbench.knowledge import AccessDenied, Principal
from support_workbench.postgres import PostgresDatabase
from support_workbench.tasks import QueuedWorkflow, TaskQueue


class QueueContracts(pg.PostgresFixture, contracts.WorkflowFixture):
    def open_workflow(self):
        return QueuedWorkflow(PostgresDatabase(self.path))

    def setUp(self):
        super().setUp()
        self.queue = TaskQueue(self.w.ledger.database)

    def enqueue(self, request=None, revision=1):
        return self.queue.enqueue(self.support, request or self.request, revision)

    def expire(self, claim):
        with self.w.ledger.transaction() as db:
            db.execute('UPDATE task SET lease_until=0 WHERE id=?', (claim['task_id'],))

    def worker(self, scenario=None, timeout=58):
        if scenario:
            args = [sys.executable, str(ROOT / 'integration/queue_probe/fault_worker.py'), scenario, str(self.path), str(timeout)]
        else:
            args = [sys.executable, str(ROOT / 'scripts/local_worker.py'), '--fixture', '--once', '--postgres-config', str(self.path)]
        child = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        def clean():
            if child.poll() is None:
                child.kill(); child.wait(5)
            child.stdout.close(); child.stderr.close()
        self.addCleanup(clean)
        return child

    def started(self, process):
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            self.assertTrue(selector.select(10), 'worker did not report a claimed attempt')
            row = json.loads(process.stdout.readline())
        self.assertEqual(row['event'], 'attempt_started')
        return row

    def wait_reserved(self, run_id):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            with self.w.ledger.transaction() as db:
                if db.execute('SELECT count(*) FROM dispatch WHERE run_id=?', (run_id,)).fetchone()[0]:
                    return
            time.sleep(0.05)
        self.fail('fault child did not reserve a dispatch')

    def assert_child_stopped(self, pid):
        until = time.monotonic() + 3
        while time.monotonic() < until:
            stat = Path(f'/proc/{pid}/stat')
            if not stat.exists() or stat.read_text().split(') ')[1].startswith('Z'):
                return
            time.sleep(0.05)
        self.fail('orphan child remains running')

    def test_request_creation_and_enqueue_roll_back_together(self):
        with self.w.ledger.transaction() as db:
            before = db.execute('SELECT count(*) FROM request').fetchone()[0]
        with patch('support_workbench.tasks.event', side_effect=RuntimeError('enqueue_fault')):
            with self.assertRaisesRegex(RuntimeError, 'enqueue_fault'):
                self.queue.create_and_enqueue(self.support, 'atomic', '0.123.2')
        with self.w.ledger.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM request').fetchone()[0], before)
            self.assertEqual(db.execute('SELECT count(*) FROM task').fetchone()[0], 0)

    def test_duplicate_enqueue_and_parallel_claim_only_one_owner(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(lambda _: self.enqueue(), range(4)))
            claims = list(pool.map(lambda i: self.queue.claim('worker-' + str(i)), range(4)))
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(sum(c is not None for c in claims), 1)
        self.assertEqual(self.queue.get(self.support, ids[0])['attempts'], 1)

    def test_queue_limit_atomic_rejection_and_two_active_slots(self):
        ids = [self.queue.create_and_enqueue(self.support, f'q{i}', '0.123.2') for i in range(20)]
        with self.assertRaisesRegex(Rejected, 'queue_full'):
            self.queue.create_and_enqueue(self.support, 'overflow', '0.123.2')
        with self.w.ledger.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM request').fetchone()[0], 21)
        one, two = self.queue.claim('one'), self.queue.claim('two')
        self.assertTrue(one and two)
        self.assertIsNone(self.queue.claim('third'))
        for _ in range(2):
            self.queue.create_and_enqueue(self.support, 'fill freed slot', '0.123.2')
        self.expire(one)
        self.queue.recover_one()
        self.assertEqual(self.queue.get(self.support, one['task_id'])['state'], 'failed')
        with self.w.ledger.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM task WHERE state='queued'").fetchone()[0], 20)

    def test_reclaim_before_dispatch_fences_old_owner_everywhere(self):
        task = self.enqueue()
        old = self.queue.claim('old')
        old_workflow = QueuedWorkflow(PostgresDatabase(self.path), old)
        self.expire(old)
        self.assertTrue(self.queue.recover_one())
        fresh = self.queue.claim('new')
        self.assertEqual(fresh['task_id'], task)
        self.assertGreater(fresh['owner_version'], old['owner_version'])
        self.assertNotEqual(fresh['run_id'], old['run_id'])
        operations = [lambda: old_workflow.ledger.reserve(old['run_id'], 'alpha', 'late', 'models'),
                      lambda: old_workflow.ledger.receipt(old['run_id'], 'alpha', 'late', {}),
                      lambda: old_workflow.publish(self.support, old['run_id'], {'action': 'clarify', 'question': 'late'}),
                      lambda: old_workflow.terminate(self.support, old['run_id'], 'failed', 'late'),
                      lambda: self.queue.heartbeat(old)]
        for operation in operations:
            with self.assertRaises(Rejected):
                operation()
        self.assertEqual(self.w.get(self.support, self.request)['current_run'], fresh['run_id'])

    def test_any_dispatch_prevents_automatic_requeue_and_preserves_budget(self):
        task = self.enqueue()
        claim = self.queue.claim('one')
        fenced = QueuedWorkflow(PostgresDatabase(self.path), claim)
        fenced.ledger.reserve(claim['run_id'], 'alpha', 'unknown', 'models')
        self.expire(claim); self.queue.recover_one()
        self.assertEqual(self.queue.get(self.support, task)['state'], 'failed')
        self.assertIsNone(self.queue.claim('two'))
        self.assertEqual(self.w.get(self.support, self.request)['models'], 1)
        retry = self.enqueue()
        self.assertNotEqual(retry, task)
        self.assertEqual(self.w.get(self.support, self.request)['models'], 1)

    def test_safe_recovery_has_three_attempt_limit(self):
        task = self.enqueue()
        for i in range(3):
            claim = self.queue.claim(str(i)); self.assertIsNotNone(claim)
            self.expire(claim); self.queue.recover_one()
        self.assertEqual(self.queue.get(self.support, task)['state'], 'failed')
        self.assertIsNone(self.queue.claim('fourth'))
        self.assertEqual(self.w.get(self.support, self.request)['models'], 0)

    def test_cancel_running_and_supplement_queued_block_late_publish(self):
        task = self.enqueue(); claim = self.queue.claim('one')
        fenced = QueuedWorkflow(PostgresDatabase(self.path), claim)
        self.queue.cancel(self.support, task)
        with self.assertRaises(Rejected):
            fenced.publish(self.support, claim['run_id'], {'action': 'clarify', 'question': 'late'})
        newer = self.enqueue()
        self.w.supplement(self.support, self.request, 1, 'new revision')
        self.assertEqual(self.queue.get(self.support, newer)['state'], 'cancelled')
        self.assertEqual(self.w.get(self.support, self.request)['state'], 'open')
        with self.assertRaisesRegex(Rejected, 'stale_revision'):
            self.enqueue(revision=1)
        self.assertTrue(self.enqueue(revision=2))

    def test_revoked_identity_is_cancelled_before_claim(self):
        task = self.enqueue()
        self.w.knowledge.revoke_member('support')
        self.assertIsNone(self.queue.claim('one'))
        self.assertEqual(self.queue.get(self.reviewer, task)['state'], 'cancelled')
        self.assertEqual(self.w.get(self.reviewer, self.request)['models'], 0)

    def test_revocation_after_claim_blocks_budget_reservation(self):
        task = self.enqueue(); claim = self.queue.claim('one')
        bound = QueuedWorkflow(PostgresDatabase(self.path), claim)
        self.w.knowledge.revoke_member('support')
        with self.assertRaisesRegex(Rejected, 'worker_identity_revoked'):
            bound.ledger.reserve(claim['run_id'], 'alpha', 'after-revocation', 'models')
        self.expire(claim); self.queue.recover_one()
        self.assertEqual(self.queue.get(self.reviewer, task)['state'], 'cancelled')
        self.assertEqual(self.w.get(self.reviewer, self.request)['models'], 0)

    def test_completed_tool_receipt_is_also_not_automatically_replayed(self):
        task = self.enqueue(); claim = self.queue.claim('one')
        bound = QueuedWorkflow(PostgresDatabase(self.path), claim)
        response = bound.access(self.support, claim['run_id']).search(query='TestClient lifespan', version='0.123.2')
        self.assertEqual(response['status'], 'ok')
        self.expire(claim); self.queue.recover_one()
        self.assertEqual(self.queue.get(self.support, task)['state'], 'failed')
        self.assertIsNone(self.queue.claim('replacement'))
        state = self.w.get(self.support, self.request)
        self.assertEqual((state['models'], state['tools']), (0, 1))

    def test_supplement_during_running_attempt_fences_old_result(self):
        task = self.enqueue(); claim = self.queue.claim('one')
        bound = QueuedWorkflow(PostgresDatabase(self.path), claim)
        self.w.supplement(self.support, self.request, 1, 'Changed input')
        self.assertEqual(self.queue.get(self.support, task)['state'], 'cancelled')
        with self.assertRaises(Rejected):
            bound.publish(self.support, claim['run_id'], {'action': 'clarify', 'question': 'old'})
        state = self.w.get(self.support, self.request)
        self.assertEqual((state['revision'], state['state'], len(state['messages'])), (2, 'open', 2))

    def test_unfenced_queue_ledger_cannot_dispatch_or_publish(self):
        self.enqueue(); claim = self.queue.claim('one')
        with self.assertRaisesRegex(Rejected, 'worker_claim_required'):
            self.w.ledger.reserve(claim['run_id'], 'alpha', 'unbound', 'models')
        with self.assertRaisesRegex(Rejected, 'worker_claim_required'):
            self.w.publish(self.support, claim['run_id'], {'action': 'clarify', 'question': 'unbound'})

    def test_http_queue_auth_scoping_and_refresh_do_not_start_models(self):
        from fastapi.testclient import TestClient
        from support_workbench.workflow_api import create_app
        tokens = {hashlib.sha256(u.encode()).hexdigest(): u for u in ['support', 'outsider']}
        app = create_app(self.w, tokens, task_queue=self.queue)
        h = {'Authorization': 'Bearer support'}
        with TestClient(app) as client:
            self.assertEqual(client.post('/queued-requests', json={'text': 'x', 'version': '0.123.2'}).status_code, 401)
            created = client.post('/queued-requests', headers=h, json={'text': 'x', 'version': '0.123.2'})
            self.assertEqual(created.status_code, 202)
            tid, rid = created.json()['task_id'], created.json()['request_id']
            self.assertEqual(client.get('/tasks/' + tid, headers={'Authorization': 'Bearer outsider'}).status_code, 403)
            for _ in range(2):
                self.assertEqual(client.get('/tasks/' + tid, headers=h).json()['state'], 'queued')
            duplicate = client.post('/requests/' + rid + '/tasks', headers=h, json={'revision': 1})
            self.assertEqual(duplicate.json()['id'], tid)
            self.assertEqual(client.post('/requests/' + rid + '/tasks', headers=h, json={'revision': 1, 'owner': 'forged'}).status_code, 422)
            self.assertEqual(client.post('/tasks/' + tid + '/cancel', headers=h).json()['state'], 'cancelled')
        self.assertEqual(self.w.get(self.support, rid)['models'], 0)

    def test_two_real_worker_processes_execute_original_loop_and_confirm(self):
        other = self.w.create(self.support, 'Lifespan test missing state', '0.123.2')['id']
        for request in (self.request, other):
            self.w.supplement(self.support, request, 1, 'FastAPI 0.123.2, TestClient lifespan.')
            self.enqueue(request, revision=2)
        workers = [self.worker(), self.worker()]
        records = [self.started(p) for p in workers]
        self.assertEqual(len({r['owner'] for r in records}), 2)
        self.assertEqual(len({r['task_id'] for r in records}), 2)
        for process in workers:
            out, err = process.communicate(timeout=25)
            self.assertEqual(process.returncode, 0, err)
            records.extend(json.loads(line) for line in out.splitlines())
        final = []
        for request in (self.request, other):
            state = self.w.get(self.support, request)
            self.assertEqual(state['state'], 'draft', state)
            self.assertEqual((state['models'], state['tools']), (3, 2))
            self.assertIsNone(state['ticket'])
            self.confirm(state, key=request)
            final.append(self.w.get(self.reviewer, request))
        (contracts.OUT / 'two-workers.json').write_text(json.dumps({'real_model_calls': 0, 'fixture_only': True,
            'workers': records, 'requests': final}, ensure_ascii=False, indent=2))

    def test_killed_coordinator_before_dispatch_child_dies_and_task_is_reclaimed(self):
        task = self.enqueue(); process = self.worker('before')
        started = self.started(process)
        process.kill(); process.wait(5)
        self.assert_child_stopped(started['child_pid'])
        self.expire({'task_id': task}); self.queue.recover_one()
        fresh = self.queue.claim('replacement')
        self.assertEqual(fresh['owner_version'], 2)
        self.assertEqual(self.w.get(self.support, self.request)['models'], 0)

    def test_killed_coordinator_after_dispatch_never_replays_model(self):
        task = self.enqueue(); process = self.worker('after')
        started = self.started(process); self.wait_reserved(started['run_id'])
        process.kill(); process.wait(5)
        self.assert_child_stopped(started['child_pid'])
        self.expire({'task_id': task}); self.queue.recover_one()
        self.assertIsNone(self.queue.claim('replacement'))
        self.assertEqual(self.queue.get(self.support, task)['state'], 'failed')
        self.assertEqual(self.w.get(self.support, self.request)['models'], 1)

    def test_uncooperative_child_is_killed_with_bounded_timeout(self):
        task = self.enqueue(); process = self.worker('after', timeout=3)
        started = self.started(process); self.wait_reserved(started['run_id'])
        out, err = process.communicate(timeout=8)
        self.assertEqual(process.returncode, 0, err)
        end = json.loads(out.splitlines()[-1])
        self.assertEqual(end['reason'], 'worker_timeout')
        self.assertEqual(end['child_exit_code'], -9)
        self.assert_child_stopped(started['child_pid'])
        self.assertEqual(self.queue.get(self.support, task)['state'], 'failed')
        self.assertEqual(self.w.get(self.support, self.request)['models'], 1)

    def test_heartbeat_and_task_success_are_atomic_with_business_publish(self):
        task = self.enqueue(); claim = self.queue.claim('one')
        prior = self.queue.get(self.support, task)['lease_until']
        self.assertEqual(self.queue.heartbeat(claim), 'running')
        self.assertGreater(self.queue.get(self.support, task)['lease_until'], prior)
        bound = QueuedWorkflow(PostgresDatabase(self.path), claim)
        with patch('support_workbench.tasks.close_task', side_effect=RuntimeError('finish_fault')):
            with self.assertRaisesRegex(RuntimeError, 'finish_fault'):
                bound.publish(self.support, claim['run_id'], {'action': 'clarify', 'question': 'version?'})
        self.assertEqual(self.queue.get(self.support, task)['state'], 'running')
        self.assertEqual(len(self.w.get(self.support, self.request)['messages']), 1)
        bound.publish(self.support, claim['run_id'], {'action': 'clarify', 'question': 'version?'})
        self.assertEqual(self.queue.get(self.support, task)['state'], 'succeeded')
        self.assertEqual(self.w.get(self.support, self.request)['state'], 'needs_info')

    def test_upgrade_from_v1_keeps_existing_request(self):
        with self.w.ledger.transaction() as db:
            db.execute('DROP TABLE import_attempt, import_submission, import_document, import_job')
            db.execute('DROP TABLE task_event, task_attempt, task')
            db.execute('DELETE FROM schema_migration WHERE version>1')
        PostgresDatabase(self.path).migrate()
        self.assertEqual(self.open_workflow().get(self.support, self.request)['id'], self.request)
        self.assertTrue(self.enqueue())


if __name__ == '__main__':
    unittest.main()
