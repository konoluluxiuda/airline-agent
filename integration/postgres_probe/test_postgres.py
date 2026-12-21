import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'integration/workflow_probe'))
import test_workflow as contracts
from support_workbench.guard import Rejected
from support_workbench.knowledge import AccessDenied, EvidenceUnavailable, Principal
from support_workbench.postgres import PostgresDatabase, PostgresWorkflow


class PostgresFixture:
    def storage_target(self):
        original = Path(os.environ['SUPPORT_TEST_POSTGRES_CONFIG'])
        config = json.loads(original.read_text())
        config['schema'] = 'support_test_' + uuid4().hex
        target = original.parent / (config['schema'] + '.json')
        with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
            json.dump(config, f)
        self.addCleanup(target.unlink)
        PostgresDatabase(target).migrate()
        return target

    def open_workflow(self):
        return PostgresWorkflow(PostgresDatabase(self.path))

    def compete(self, tasks, *, exit_codes=None):
        children = [subprocess.Popen([sys.executable, str(ROOT / 'integration/postgres_probe/pg_worker.py'), str(self.path)],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in tasks]
        try:
            # Each process is ready before any request is released.
            for p in children:
                self.assertEqual(p.stdout.readline().strip(), 'ready')
            for p, task in zip(children, tasks):
                p.stdin.write(json.dumps(task) + '\n'); p.stdin.flush()
            results = []
            for index, p in enumerate(children):
                out, err = p.communicate(timeout=15)
                expected = (exit_codes or [0] * len(children))[index]
                self.assertEqual(p.returncode, expected, err)
                results.append(json.loads(out) if out.strip() else None)
            return results
        finally:
            for p in children:
                if p.poll() is None:
                    p.kill(); p.wait()
                for stream in (p.stdin, p.stdout, p.stderr):
                    stream.close()


class PostgresBusiness(PostgresFixture, contracts.BusinessContracts):
    def test_process_exit_keeps_receipts_and_requires_explicit_fresh_attempt(self):
        self.compete([{'operation': 'crash', 'request_id': self.request}], exit_codes=[17])
        reopened = self.open_workflow()
        state = reopened.get(self.support, self.request)
        self.assertEqual((state['models'], state['tools'], state['state']), (1, 1, 'running'))
        reopened.terminate(self.support, state['current_run'], 'cancelled', 'explicit_recovery')
        fresh = reopened.start(self.support, self.request, 1)
        with self.assertRaises(EvidenceUnavailable):
            reopened.publish(self.support, fresh['run_id'], {'action': 'draft', 'text': 'Unseen', 'citations': self.ids[:1]})
        with reopened.ledger.transaction() as db:
            self.assertEqual([r[0] for r in db.execute('SELECT status FROM dispatch ORDER BY rowid')],
                             ['completed', 'reserved_unknown'])


class PostgresRuntime(PostgresFixture, contracts.RuntimeAndHTTP):
    pass


class PostgresStorage(PostgresFixture, contracts.WorkflowFixture):
    def test_reopened_database_adapters_share_delivery_transaction(self):
        from support_workbench.knowledge_tools import KnowledgeAccess
        from support_workbench.postgres import PostgresKnowledgeStore
        attempt, body = self.prepare()
        store = PostgresKnowledgeStore(PostgresDatabase(self.path))
        access = KnowledgeAccess(store, self.support, '0.123.2', self.w.ledger, attempt['run_id'], 'alpha')
        access.search(query='TestClient lifespan', version='0.123.2')
        self.assertEqual(access.check_delivery(body), body)

    def test_audit_storage_failure_does_not_repeat_business_or_keep_run_handle(self):
        from support_workbench.postgres import Connection
        from support_workbench.workflow_runtime import WorkflowRuntime
        from fixture import FakeLLM, answer
        original = Connection.execute
        def fail_audit(db, query, parameters=()):
            if 'INSERT INTO runtime_audit' in query:
                raise Rejected('storage_unavailable_outcome_may_be_unknown')
            return original(db, query, parameters)
        fake = FakeLLM(lambda *_: answer('{"action":"clarify","question":"Which test setup?"}'))
        runtime = WorkflowRuntime(self.w, lambda: fake)
        with patch.object(Connection, 'execute', fail_audit):
            returned = runtime.execute(self.support, self.request, 1)
        self.assertEqual(returned['state'], 'needs_info')
        self.assertEqual(runtime.audit_failures, 1)
        self.assertEqual(runtime._runs, {})
        state = self.open_workflow().get(self.support, self.request)
        self.assertEqual((state['state'], state['models'], len(state['runs'])), ('needs_info', 1, 1))
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(len(state['messages']), 2)

    def test_fixed_rag_and_agent_share_postgres_evidence_and_budget_gateway(self):
        sys.path.insert(0, str(ROOT / 'integration/knowledge_probe'))
        from test_shared_runtime import feedback_policy
        from fixture import FakeLLM
        from support_workbench.onyx_bridge import BudgetedLLM, fixed_with_model, knowledge_tools
        from onyx.agents.runtime import Agent
        from onyx.llm.interfaces import GenerationContext
        from onyx.llm.models import UserMessage
        from onyx.tracing.flows import LLMFlow
        pairs = []
        for request in (self.request, self.w.create(self.support, 'Comparison fixture', '0.123.2')['id']):
            attempt = self.w.start(self.support, request, 1)
            access = self.w.access(self.support, attempt['run_id'])
            fake = FakeLLM(feedback_policy)
            model = BudgetedLLM(fake, self.w.ledger, attempt['run_id'], 'alpha')
            pairs.append((access, fake, model))
        fixed_access, fixed_fake, fixed_model = pairs[0]
        agent_access, agent_fake, agent_model = pairs[1]
        fixed = fixed_with_model('TestClient lifespan', fixed_access, fixed_model)
        run = Agent(agent_model, generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
                    tools=knowledge_tools(agent_access)).start(max_steps=4, messages=[
                        UserMessage(content=json.dumps({'question': 'TestClient lifespan', 'version': '0.123.2'}))])
        try:
            result = agent_access.check_delivery(json.loads(run.result(5).output.text))
            self.assertEqual(result, fixed)
            self.assertEqual(agent_access.receipts[0]['result'], fixed_access.receipts[0]['result'])
            self.assertEqual((len(fixed_fake.requests), len(agent_fake.requests)), (1, 3))
            with self.w.ledger.transaction() as db:
                counts = [dict(r) for r in db.execute('SELECT models,tools FROM run ORDER BY rowid')]
            self.assertEqual(counts, [{'models': 1, 'tools': 1}, {'models': 3, 'tools': 2}])
            (contracts.OUT / 'postgres-shared-comparison.json').write_text(json.dumps({
                'fixture_only': True, 'real_model_calls': 0, 'fixed': fixed, 'agent': result,
                'counts': counts, 'retriever': fixed_access.receipts[0]['result']['retriever'],
                'quality_comparison': 'not_measured'}, ensure_ascii=False, indent=2))
        finally:
            run.cancel(); self.assertTrue(run.wait_for_idle(5))

    def test_storage_unavailable_returns_safe_503_without_model_or_retry(self):
        import hashlib
        from fastapi.testclient import TestClient
        from support_workbench.workflow_api import create_app
        config = json.loads(self.path.read_text())
        empty = self.path.parent / ('empty_' + uuid4().hex)
        empty.mkdir()
        self.addCleanup(empty.rmdir)
        config['host'] = str(empty)
        target = self.path.parent / ('unavailable_' + uuid4().hex + '.json')
        with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
            json.dump(config, f)
        self.addCleanup(target.unlink)
        app = create_app(PostgresWorkflow(PostgresDatabase(target)),
                         {hashlib.sha256(b'fixture-token').hexdigest(): 'support'})
        with TestClient(app) as client:
            response = client.get('/session', headers={'Authorization': 'Bearer fixture-token'})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()['detail'], 'storage_unavailable_outcome_may_be_unknown')
        self.assertNotIn(config['password'], response.text)
        self.assertNotIn(str(empty), response.text)
        self.assertEqual(self.w.get(self.support, self.request)['models'], 0)

    def test_workspace_lock_timeout_is_bounded_and_preserves_facts(self):
        entered, release = threading.Event(), threading.Event()
        def hold():
            with self.w.ledger.transaction(workspace='alpha'):
                entered.set(); release.wait(4)
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            holder = pool.submit(hold)
            try:
                self.assertTrue(entered.wait(2))
                started = time.monotonic()
                with self.assertRaisesRegex(Rejected, 'storage_busy_no_automatic_retry'):
                    self.w.start(self.support, self.request, 1)
                self.assertLess(time.monotonic() - started, 3.5)
            finally:
                release.set()
            holder.result(2)
        self.assertEqual(self.w.get(self.support, self.request)['runs'], [])

    def test_cross_process_budget_reservations_never_exceed_four(self):
        attempt = self.w.start(self.support, self.request, 1)
        results = self.compete([{'operation': 'reserve', 'run_id': attempt['run_id'], 'dispatch_id': str(i)} for i in range(8)])
        self.assertEqual(sum(r['status'] == 'reserved' for r in results), 4)
        self.assertEqual({r['reason'] for r in results if r['status'] == 'rejected'}, {'budget'})
        self.assertEqual(self.w.get(self.support, self.request)['models'], 4)
        with self.w.ledger.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM dispatch').fetchone()[0], 4)

    def test_cross_process_eight_confirmations_create_one_ticket(self):
        state = self.draft()
        draft = state['draft']
        args = {'request_id': self.request, 'revision': 1, 'number': 1, 'digest': draft['digest']}
        results = self.compete([{'operation': 'confirm', 'arguments': {**args, 'idempotency_key': 'same-key'}} for _ in range(8)])
        self.assertEqual(len({r['ticket_id'] for r in results}), 1)
        with self.w.ledger.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM ticket').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM confirmation').fetchone()[0], 1)

    def test_confirmation_and_event_roll_back_together(self):
        state = self.draft()
        with patch.object(self.w, '_event', side_effect=RuntimeError('injected_before_commit')):
            with self.assertRaisesRegex(RuntimeError, 'injected_before_commit'):
                self.confirm(state)
        restored = self.open_workflow().get(self.support, self.request)
        self.assertEqual(restored['state'], 'draft')
        self.assertIsNone(restored['ticket'])
        with self.w.ledger.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM confirmation').fetchone()[0], 0)
        self.assertIn('ticket_id', self.confirm(restored))

    def test_workspace_lock_does_not_block_other_workspace(self):
        entered, release = threading.Event(), threading.Event()
        def hold():
            with self.w.ledger.transaction(workspace='alpha'):
                entered.set(); release.wait(4)
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            holder = pool.submit(hold)
            try:
                self.assertTrue(entered.wait(2))
                blocked = pool.submit(self.w.get, self.support, self.request)
                other = pool.submit(self.w.create, self.outsider, 'Other workspace', '0.123.2')
                self.assertEqual(other.result(1)['workspace'], 'beta')
                self.assertFalse(blocked.done())
            finally:
                release.set()
            holder.result(2); blocked.result(2)

    def test_membership_revocation_waits_for_delivery_transaction_then_denies(self):
        entered, release = threading.Event(), threading.Event()
        def hold():
            with self.w.ledger.transaction() as db:
                self.w._request(db, self.support, self.request)
                entered.set(); release.wait(4)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            holder = pool.submit(hold)
            try:
                self.assertTrue(entered.wait(2))
                revoked = pool.submit(self.w.knowledge.revoke_member, 'support')
                time.sleep(0.1)
                self.assertFalse(revoked.done())
            finally:
                release.set()
            holder.result(2); revoked.result(2)
        with self.assertRaises(AccessDenied):
            self.w.get(self.support, self.request)

    def test_delivery_gate_uses_same_transaction_and_withdrawal_blocks(self):
        attempt, body = self.prepare()
        access = self.w.access(self.support, attempt['run_id'])
        access.search(query='TestClient lifespan', version='0.123.2')
        self.assertEqual(access.check_delivery(body), body)
        self.w.knowledge.withdraw(self.editor, body['citations'][0])
        with self.assertRaises(EvidenceUnavailable):
            access.check_delivery(body)

    def test_postgres_constraints_and_role_are_real(self):
        import psycopg
        attempt = self.w.start(self.support, self.request, 1)
        with self.w.ledger.transaction() as db:
            role = db.execute('SELECT rolsuper,rolcreatedb,rolcreaterole FROM pg_roles WHERE rolname=current_user').fetchone()
            self.assertFalse(any(role.values()))
        with self.assertRaises(psycopg.errors.UniqueViolation):
            with self.w.ledger.transaction() as db:
                db.execute("INSERT INTO run(id,request_id,revision,state,deadline) VALUES(?, ?,1,'running',?)",
                           ('duplicate', self.request, time.time() + 60))
        self.assertEqual(self.w.get(self.support, self.request)['current_run'], attempt['run_id'])

    def test_migration_is_repeatable_and_modified_history_rejected(self):
        database = PostgresDatabase(self.path)
        database.migrate()
        self.assertEqual(self.open_workflow().get(self.support, self.request)['id'], self.request)
        with database.transaction() as db:
            db.execute('UPDATE schema_migration SET sha256=?', ('changed',))
        with self.assertRaisesRegex(Rejected, 'migration_history_mismatch'):
            database.migrate()

    def test_postgres_replacement_and_literal_query_filter(self):
        corpus = json.loads((ROOT / 'data/corpus-v1.json').read_text())['records'][0]
        self.assertEqual(self.w.knowledge.ingest(self.editor, **corpus), self.ids[0])
        new = self.w.knowledge.ingest(self.editor, **{**corpus, 'body': 'replacementmarker changed'})
        with self.assertRaises(EvidenceUnavailable):
            self.w.knowledge.read(self.support, evidence_id=self.ids[0], version='0.123.2')
        hits = self.w.knowledge.search(self.support, query='replacementmarker', version='0.123.2')['hits']
        self.assertEqual([h['evidence_id'] for h in hits], [new])
        self.assertEqual(self.w.knowledge.search(self.outsider, query='replacementmarker', version='0.123.2')['hits'], [])
        self.assertEqual(self.w.knowledge.search(self.support, query="' OR 1=1 --", version='0.123.2')['hits'], [])

    def test_parse_ingest_rechecks_same_workspace_after_parsing(self):
        from support_workbench.parsing import parse_and_ingest
        store = self.w.knowledge
        with store.connection() as db:
            before = db.execute('SELECT COUNT(*) FROM evidence').fetchone()[0]
            original = store._member(db, self.editor, write=True)['workspace']
        for mutation in (lambda: store.provision(self.editor.user_id, 'moved', 'editor'),
                         lambda: store.revoke_member(self.editor.user_id),
                         lambda: store.provision(self.editor.user_id, original, 'reader')):
            store.provision(self.editor.user_id, original, 'editor')
            def fake_parse(*args, **kwargs):
                mutation()
                return {'body': 'parse fixture', 'parser': 'fixture-only'}
            with patch('support_workbench.parsing.parse_document', side_effect=fake_parse):
                with self.assertRaises(AccessDenied):
                    parse_and_ingest(store, self.editor, content=b'fixture', filename='x.txt',
                                     source_key='parse-fixture', version='1', title='Parse fixture')
            with store.connection() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM evidence').fetchone()[0], before)

    def test_parse_ingest_commits_index_and_provenance_with_current_permission(self):
        from support_workbench.parsing import parse_and_ingest
        store = self.w.knowledge
        result = {'body': 'parsedmarker fixture', 'raw_sha256': 'fixture-digest', 'parser': 'fixture-only'}
        with patch('support_workbench.parsing.parse_document', return_value=result):
            eid = parse_and_ingest(store, self.editor, content=b'fixture', filename='x.md',
                                   source_key='parse-fixture', version='1', title='Parse fixture')
        found = store.search(self.support, query='parsedmarker', version='1')['hits']
        self.assertEqual([h['evidence_id'] for h in found], [eid])
        self.assertEqual(found[0]['provenance']['raw_sha256'], 'fixture-digest')
        self.assertEqual(store.search(self.outsider, query='parsedmarker', version='1')['hits'], [])


if __name__ == '__main__':
    unittest.main()
