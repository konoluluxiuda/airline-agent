import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from fastapi.testclient import TestClient
from support_workbench.guard import Rejected
from support_workbench.knowledge import AccessDenied, EvidenceUnavailable, Principal
from support_workbench.workflow import Workflow
from support_workbench.workflow_api import create_app
from support_workbench.workflow_runtime import WorkflowRuntime

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'integration/onyx_probe'))
from fixture import FakeLLM, answer, call
from onyx.llm.models import ToolResultMessage

OUT = Path(os.environ['PROBE_OUTPUT'])
VERSION = '0.123.2'


from business_policy import policy

class WorkflowFixture(unittest.TestCase):
    def storage_target(self):
        return Path(self.tmp.name) / 'workbench.sqlite'

    def open_workflow(self):
        return Workflow(self.path)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = self.storage_target()
        self.w = self.open_workflow()
        for user, workspace, role in [('support', 'alpha', 'support'), ('reviewer', 'alpha', 'reviewer'), ('outsider', 'beta', 'reviewer')]:
            self.w.knowledge.provision(user, workspace)
            self.w.provision_role(Principal(user), role)
        self.w.knowledge.provision('editor', 'alpha', 'editor')
        self.support, self.reviewer, self.outsider = map(Principal, ['support', 'reviewer', 'outsider'])
        self.editor = Principal('editor')
        corpus = json.loads((ROOT / 'data/corpus-v1.json').read_text())
        self.ids = [self.w.knowledge.ingest(self.editor, **r) for r in corpus['records']]
        self.request = self.w.create(self.support, 'My startup state is missing in tests.', VERSION)['id']

    def prepare(self, request_id=None, revision=1):
        request_id = request_id or self.request
        attempt = self.w.start(self.support, request_id, revision)
        access = self.w.access(self.support, attempt['run_id'])
        found = access.search(query='TestClient lifespan', version=VERSION)['hits'][0]
        body = {'text': 'Use TestClient as a context manager.', 'citations': [found['evidence_id']]}
        return attempt, body

    def draft(self, request_id=None):
        attempt, body = self.prepare(request_id)
        return self.w.publish(self.support, attempt['run_id'], {'action': 'draft', **body})

    def confirm(self, state, key='confirmation-1', principal=None):
        d = state['draft']
        return self.w.confirm(principal or self.reviewer, state['id'], state['revision'], d['number'], d['digest'], key)


class BusinessContracts(WorkflowFixture):
    def test_clarification_ends_run_and_reopen_keeps_budget_and_messages(self):
        a = self.w.start(self.support, self.request, 1)
        self.w.ledger.reserve(a['run_id'], 'alpha', 'model-1', 'models')
        state = self.w.publish(self.support, a['run_id'], {'action': 'clarify', 'question': 'Version?'} )
        self.assertEqual(state['state'], 'needs_info')
        self.assertEqual(state['runs'][0]['state'], 'needs_info')
        reopened = self.open_workflow()
        self.assertEqual(reopened.get(self.support, self.request)['models'], 1)
        with self.assertRaisesRegex(Rejected, 'request_not_ready'):
            reopened.start(self.support, self.request, 1)
        self.w.supplement(self.support, self.request, 1, 'FastAPI 0.123.2')
        next_run = reopened.start(self.support, self.request, 2)
        self.assertEqual(len(next_run['context']['messages']), 3)
        self.assertEqual(reopened.get(self.support, self.request)['models'], 1)
        with self.w.ledger.transaction() as db:
            self.assertEqual(db.execute('SELECT status FROM dispatch').fetchone()[0], 'reserved_unknown')

    def test_supplement_fences_old_receipts_and_results(self):
        a, body = self.prepare()
        self.w.supplement(self.support, self.request, 1, 'Actually a new version', '0.135.1')
        newer = self.w.start(self.support, self.request, 2)
        with self.assertRaisesRegex(Rejected, 'stale_revision'):
            self.w.publish(self.support, a['run_id'], {'action': 'draft', **body})
        self.w.terminate(self.support, a['run_id'], 'failed', 'late_failure')
        state = self.w.get(self.support, self.request)
        self.assertEqual(state['current_run'], newer['run_id'])
        self.assertEqual(state['state'], 'running')
        self.assertIsNone(state['draft'])

    def test_only_one_concurrent_attempt(self):
        def start(_):
            try:
                return self.w.start(self.support, self.request, 1)
            except Rejected:
                return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(start, range(4)))
        self.assertEqual(sum(x is not None for x in results), 1)

    def test_draft_edit_invalidates_old_confirmation_and_preserves_history(self):
        old = self.draft()
        new = self.w.edit_draft(self.support, self.request, 1, 1,
                               {'text': 'Reviewed: run lifespan with the TestClient context.', 'citations': old['draft']['citations']})
        self.assertNotEqual(old['draft']['digest'], new['draft']['digest'])
        with self.assertRaisesRegex(Rejected, 'stale_draft'):
            self.confirm(old)
        with self.assertRaisesRegex(Rejected, 'stale_draft'):
            self.w.edit_draft(self.support, self.request, 1, 1, {'text': 'lost edit', 'citations': self.ids[:1]})
        self.confirm(new)
        with self.w.ledger.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM draft').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT reviewer FROM ticket').fetchone()[0], 'reviewer')

    def test_concurrent_confirmation_and_changed_keys_create_one_ticket(self):
        state = self.draft()
        def confirm(i):
            # Independent connections, same key and different key retries.
            return self.confirm(state, key='repeat' if i < 4 else str(i))
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(confirm, range(8)))
        self.assertEqual(len({r['ticket_id'] for r in results}), 1)
        reopened = self.open_workflow()
        persisted = reopened.get(self.reviewer, self.request)
        self.assertEqual(persisted['ticket']['id'], results[0]['ticket_id'])
        with self.w.ledger.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM ticket').fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM workflow_event WHERE kind='ticket_confirmed'").fetchone()[0], 1)

    def test_same_key_different_payload_conflicts(self):
        first = self.draft()
        self.confirm(first, 'shared')
        other = self.w.create(self.support, 'Another lifecycle problem.', VERSION)['id']
        second = self.draft(other)
        with self.assertRaisesRegex(Rejected, 'idempotency_conflict'):
            self.confirm(second, 'shared')
        self.assertIsNone(self.w.get(self.support, other)['ticket'])

    def test_confirmation_serializes_with_edit(self):
        state = self.draft()
        gate = threading.Barrier(2)
        def confirm():
            gate.wait()
            try:
                return ('confirmed', self.confirm(state))
            except Rejected:
                return ('rejected', None)
        def edit():
            gate.wait()
            try:
                return ('edited', self.w.edit_draft(self.support, self.request, 1, 1,
                    {'text': 'Human update', 'citations': state['draft']['citations']}))
            except Rejected:
                return ('rejected', None)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.submit(confirm), pool.submit(edit)
            results = [a.result(), b.result()]
        self.assertEqual(sum(x[0] == 'rejected' for x in results), 1)
        final = self.w.get(self.support, self.request)
        self.assertIn((final['state'], final['draft']['number']), [('confirmed', 1), ('draft', 2)])

    def test_review_role_workspace_and_model_action_cannot_bypass(self):
        a, body = self.prepare()
        with self.assertRaisesRegex(Rejected, 'invalid_action'):
            self.w.publish(self.support, a['run_id'], {'action': 'confirm', **body})
        state = self.w.publish(self.support, a['run_id'], {'action': 'draft', **body})
        for principal in (self.support, self.outsider, self.editor):
            with self.assertRaises(AccessDenied):
                self.confirm(state, principal=principal)
        with self.assertRaises(AccessDenied):
            self.w.get(self.outsider, self.request)
        self.assertIsNone(state['ticket'])

    def test_unseen_citations_and_revision_changes_invalidate_draft(self):
        a = self.w.start(self.support, self.request, 1)
        with self.assertRaises(EvidenceUnavailable):
            self.w.publish(self.support, a['run_id'], {'action': 'draft', 'text': 'Guess', 'citations': self.ids[:1]})
        self.w.access(self.support, a['run_id']).search(query='TestClient lifespan', version=VERSION)
        state = self.w.publish(self.support, a['run_id'], {'action': 'draft', 'text': 'Supported', 'citations': self.ids[:1]})
        self.w.supplement(self.support, self.request, 1, 'Changed request')
        with self.assertRaisesRegex(Rejected, 'stale_revision'):
            self.confirm(state)
        self.assertIsNone(self.w.get(self.support, self.request)['draft'])

    def test_withdrawal_hides_draft_and_blocks_confirmation(self):
        state = self.draft()
        self.w.knowledge.withdraw(self.editor, state['draft']['citations'][0])
        with self.assertRaises(EvidenceUnavailable):
            self.confirm(state)
        hidden = self.w.get(self.support, self.request)['draft']
        self.assertFalse(hidden['available'])
        self.assertNotIn('text', hidden)

    def test_reassignment_cannot_switch_a_running_tool_workspace(self):
        a = self.w.start(self.support, self.request, 1)
        access = self.w.access(self.support, a['run_id'])
        self.w.knowledge.provision('support', 'beta')
        result = access.search(query='TestClient', version=VERSION)
        self.assertEqual(result, {'status': 'unavailable'})
        with self.assertRaises(AccessDenied):
            self.w.authorize_run(self.support, a['run_id'])

    def test_expired_attempt_is_closed_without_replaying_unknown_dispatch(self):
        a = self.w.start(self.support, self.request, 1)
        self.w.ledger.reserve(a['run_id'], 'alpha', 'uncertain', 'models')
        with self.w.ledger.transaction() as db:
            db.execute('UPDATE run SET deadline=? WHERE id=?', (time.time() - 1, a['run_id']))
        reopened = self.open_workflow()
        state = reopened.get(self.support, self.request)
        self.assertEqual(state['state'], 'failed')
        self.assertEqual(state['models'], 1)
        self.assertEqual(len(state['runs']), 1)
        new = reopened.start(self.support, self.request, 1)
        with self.assertRaises(Rejected):
            self.w.publish(self.support, a['run_id'], {'action': 'clarify', 'question': 'Late'})
        self.assertNotEqual(a['run_id'], new['run_id'])
        with self.w.ledger.transaction() as db:
            self.assertEqual(db.execute('SELECT status FROM dispatch').fetchone()[0], 'reserved_unknown')

    def test_cumulative_budget_cannot_reset_on_clarification(self):
        for revision in range(1, 4):
            a = self.w.start(self.support, self.request, revision)
            for i in range(4):
                self.w.ledger.reserve(a['run_id'], 'alpha', str(i), 'models')
            self.w.publish(self.support, a['run_id'], {'action': 'clarify', 'question': 'More details?'})
            self.w.supplement(self.support, self.request, revision, 'Detail')
        with self.assertRaisesRegex(Rejected, 'request_budget'):
            self.w.start(self.support, self.request, 4)
        self.assertEqual(self.w.get(self.support, self.request)['models'], 12)

    def test_process_exit_keeps_receipts_and_requires_explicit_fresh_attempt(self):
        child = '''
import os, sys
from support_workbench.workflow import Workflow
from support_workbench.knowledge import Principal
w = Workflow(sys.argv[1]); user = Principal('support')
a = w.start(user, sys.argv[2], 1)
w.access(user, a['run_id']).search(query='TestClient lifespan', version='0.123.2')
w.ledger.reserve(a['run_id'], 'alpha', 'uncertain-provider-receipt', 'models')
os._exit(17)
'''
        result = subprocess.run([sys.executable, '-c', child, str(self.path), self.request],
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 17, result.stderr)
        reopened = Workflow(self.path)
        state = reopened.get(self.support, self.request)
        self.assertEqual((state['models'], state['tools']), (1, 1))
        self.assertEqual(state['state'], 'running')  # A process exit is not automatic retry permission.
        reopened.terminate(self.support, state['current_run'], 'cancelled', 'explicit_recovery')
        new = reopened.start(self.support, self.request, 1)
        with self.assertRaises(EvidenceUnavailable):
            reopened.publish(self.support, new['run_id'], {'action': 'draft', 'text': 'Unseen in this attempt', 'citations': self.ids[:1]})
        with reopened.ledger.transaction() as db:
            statuses = [r[0] for r in db.execute('SELECT status FROM dispatch ORDER BY rowid')]
        self.assertEqual(statuses, ['completed', 'reserved_unknown'])


class RuntimeAndHTTP(WorkflowFixture):
    def test_full_http_clarify_resume_edit_confirm_and_refresh(self):
        transports = []
        def factory():
            fake = FakeLLM(policy); transports.append(fake); return fake
        runtime = WorkflowRuntime(self.w, factory)
        tokens = {u: secrets.token_urlsafe(24) for u in ['support', 'reviewer', 'outsider']}
        headers = {u: {'Authorization': 'Bearer ' + t} for u, t in tokens.items()}
        app = create_app(self.w, {hashlib.sha256(t.encode()).hexdigest(): u for u, t in tokens.items()}, runtime)
        with TestClient(app) as client:
            url = '/requests/' + self.request
            self.assertEqual(client.get(url).status_code, 401)
            self.assertEqual(client.get(url, headers=headers['outsider']).status_code, 403)
            first = client.post(url + '/runs', headers=headers['support'], json={'revision': 1})
            self.assertEqual(first.status_code, 200, first.text)
            self.assertEqual(first.json()['state'], 'needs_info')
            refreshed = client.get(url, headers=headers['support']).json()
            self.assertEqual(refreshed['messages'][-1]['kind'], 'clarify')
            self.assertEqual(len(transports), 1)
            client.post(url + '/supplements', headers=headers['support'], json={'revision': 1, 'text': 'FastAPI 0.123.2, TestClient lifespan.'}).raise_for_status()
            second = client.post(url + '/runs', headers=headers['support'], json={'revision': 2})
            self.assertEqual(second.status_code, 200, second.text)
            state = second.json()
            self.assertEqual(state['state'], 'draft', state)
            self.assertEqual((state['models'], state['tools']), (4, 2))
            self.assertIsNone(state['ticket'])
            edited = client.put(url + '/draft', headers=headers['support'], json={'revision': 2, 'number': 1,
                'text': 'Human reviewed: use TestClient in a with block.', 'citations': state['draft']['citations']}).json()
            approval = {'revision': 2, 'number': 2, 'digest': edited['draft']['digest'], 'idempotency_key': 'http-retry'}
            denied = client.post(url + '/confirm', headers={**headers['support'], 'X-Role': 'reviewer'}, json=approval)
            self.assertEqual(denied.status_code, 403)
            one = client.post(url + '/confirm', headers=headers['reviewer'], json=approval)
            two = client.post(url + '/confirm', headers=headers['reviewer'], json=approval)
            self.assertEqual(one.status_code, 200, one.text)
            self.assertEqual(one.json(), two.json())
            self.assertEqual(one.headers['cache-control'], 'no-store')
            self.assertEqual(client.post('/requests', headers=headers['support'], json={'text': 'x', 'version': VERSION, 'workspace': 'beta'}).status_code, 422)
            restored = self.open_workflow().get(self.reviewer, self.request)
            self.assertEqual(restored['ticket']['id'], one.json()['ticket_id'])
            self.assertEqual(restored['draft']['author'], 'support')
            self.assertEqual(len(transports), 2)
            with self.w.ledger.transaction() as db:
                audits = [dict(r) for r in db.execute('SELECT * FROM runtime_audit ORDER BY rowid')]
            (OUT / 'business-flow.json').write_text(json.dumps({'fixture_only': True, 'real_model_calls': 0,
                'final': restored, 'requests': [f.requests for f in transports], 'runtime_audit': audits}, ensure_ascii=False, indent=2))

    def test_default_http_runtime_disabled_and_revocation_denied(self):
        token = secrets.token_urlsafe(24)
        app = create_app(self.w, {hashlib.sha256(token.encode()).hexdigest(): 'support'})
        h = {'Authorization': 'Bearer ' + token}
        with TestClient(app) as c:
            self.assertEqual(c.post('/requests/' + self.request + '/runs', headers=h, json={'revision': 1}).status_code, 503)
            self.w.knowledge.revoke_member('support')
            self.assertEqual(c.get('/requests/' + self.request, headers=h).status_code, 403)
        self.assertEqual(self.w.get(self.reviewer, self.request)['models'], 0)

    def test_transport_failure_and_bad_action_end_without_auto_retry(self):
        def fail(*_):
            raise RuntimeError('private_provider_error_should_not_be_in_events')
        fake = FakeLLM(fail)
        state = WorkflowRuntime(self.w, lambda: fake).execute(self.support, self.request, 1)
        self.assertEqual(state['state'], 'failed')
        self.assertEqual(len(fake.requests), 1)
        self.assertNotIn('private_provider_error', json.dumps(state['events']))
        with self.w.ledger.transaction() as db:
            self.assertEqual(db.execute('SELECT status FROM dispatch').fetchone()[0], 'reserved_unknown')
        bad = FakeLLM(lambda *_: answer('{"action":"confirm"}'))
        state = WorkflowRuntime(self.w, lambda: bad).execute(self.support, self.request, 1)
        self.assertEqual(state['state'], 'failed')
        self.assertEqual(state['models'], 2)
        self.assertIsNone(state['ticket'])

    def test_native_loop_limit_persists_and_does_not_publish(self):
        fake = FakeLLM(lambda *_: call(args={'query': 'nohit', 'version': VERSION}, call_id=secrets.token_hex(4)))
        state = WorkflowRuntime(self.w, lambda: fake).execute(self.support, self.request, 1)
        self.assertEqual(state['state'], 'limit')
        self.assertEqual(len(fake.requests), 4)
        self.assertIsNone(state['draft'])

    def test_cancel_inflight_native_run_blocks_late_delivery(self):
        entered, release = threading.Event(), threading.Event()
        def blocked(*_):
            entered.set()
            if not release.wait(5):
                raise RuntimeError('test release timeout')
            return answer('{"action":"clarify","question":"late output"}')
        runtime = WorkflowRuntime(self.w, lambda: FakeLLM(blocked))
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(runtime.execute, self.support, self.request, 1)
            try:
                self.assertTrue(entered.wait(5))
                run_id = self.w.get(self.support, self.request)['current_run']
                runtime.cancel(self.support, run_id)
            finally:
                release.set()
            state = future.result(5)
        self.assertEqual(state['state'], 'cancelled')
        self.assertEqual(len(state['messages']), 1)
        self.assertEqual(state['models'], 1)

    def test_timeout_fences_uncooperative_transport_before_fresh_attempt(self):
        entered, release = threading.Event(), threading.Event()
        def blocked(*_):
            entered.set()
            release.wait(8)
            return answer('{"action":"clarify","question":"late output"}')
        runtime = WorkflowRuntime(self.w, lambda: FakeLLM(blocked))
        native = None
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(runtime.execute, self.support, self.request, 1, timeout=0.2)
            try:
                self.assertTrue(entered.wait(5))
                # Wait for the host to register its handle, without depending on scheduling order.
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    with runtime._lock:
                        native = next(iter(runtime._runs.values()), None)
                    if native is not None:
                        break
                    time.sleep(0.005)
                self.assertIsNotNone(native)
                state = future.result(5)
                self.assertEqual(state['state'], 'failed')
                self.assertEqual(state['models'], 1)
                fresh = self.w.start(self.support, self.request, 1)
            finally:
                release.set()
                if native is not None:
                    self.assertTrue(native.wait_for_idle(5))
        restored = self.w.get(self.support, self.request)
        self.assertEqual(restored['current_run'], fresh['run_id'])
        self.assertEqual(restored['state'], 'running')
        self.assertEqual(len(restored['messages']), 1)

    def test_zero_hit_feedback_can_revise_query_within_four_dispatches(self):
        def revise(request, _):
            results = [m for m in request.messages if isinstance(m, ToolResultMessage)]
            if not results:
                return call(args={'query': 'synthetic_no_hits_marker', 'version': VERSION}, call_id='empty-search')
            response = json.loads(results[-1].text)
            if response.get('status') == 'empty':
                return call(args={'query': 'TestClient lifespan', 'version': VERSION}, call_id='revised-search')
            if 'hits' in response:
                return call('read_evidence', {'evidence_id': response['hits'][0]['evidence_id']}, call_id='read')
            return answer(json.dumps({'action': 'draft', 'text': 'Use the TestClient context manager.',
                                      'citations': [response['evidence']['evidence_id']]}))
        fake = FakeLLM(revise)
        state = WorkflowRuntime(self.w, lambda: fake).execute(self.support, self.request, 1)
        self.assertEqual(state['state'], 'draft')
        self.assertEqual((state['models'], state['tools']), (4, 3))
        (OUT / 'query-revision.json').write_text(json.dumps({'fixture_only': True, 'real_model_calls': 0,
            'state': state, 'requests': fake.requests}, ensure_ascii=False, indent=2))

    def test_insufficient_evidence_finishes_without_draft_or_ticket(self):
        self.w.supplement(self.support, self.request, 1, 'Different version', '0.135.1')
        state = WorkflowRuntime(self.w, lambda: FakeLLM(policy)).execute(self.support, self.request, 2)
        self.assertEqual(state['state'], 'insufficient_evidence')
        self.assertEqual((state['models'], state['tools']), (2, 1))
        self.assertIsNone(state['draft'])
        self.assertIsNone(state['ticket'])


if __name__ == '__main__':
    unittest.main()
