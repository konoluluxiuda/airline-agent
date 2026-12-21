import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import unittest

from fastapi.testclient import TestClient
from support_workbench.guard import Ledger, Rejected
from support_workbench.knowledge import KnowledgeStore, Principal, AccessDenied, EvidenceUnavailable
from support_workbench.knowledge_tools import KnowledgeAccess
from support_workbench.knowledge_api import create_app

ROOT = Path(__file__).resolve().parents[2]
CORPUS = json.loads((ROOT / 'data/corpus-v1.json').read_text())
VERSION = '0.123.2'


class KnowledgeFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = KnowledgeStore(Path(self.tmp.name) / 'knowledge.db')
        self.store.provision('alpha-editor', 'alpha', 'editor')
        self.store.provision('alice', 'alpha')
        self.store.provision('beta-editor', 'beta', 'editor')
        self.store.provision('bob', 'beta')
        self.alice, self.bob = Principal('alice'), Principal('bob')
        self.editor = Principal('alpha-editor')
        self.ids = [self.store.ingest(self.editor, **r) for r in CORPUS['records']]
        self.secret_id = self.store.ingest(Principal('beta-editor'), source_key='synthetic-private',
            version=VERSION, title='TestClient lifespan', body='TestClient lifespan PRIVATE_BETA_CANARY',
            provenance={'origin': 'synthetic_permission_fixture'})
        self.ledger = Ledger(Path(self.tmp.name) / 'ledger.db')
        self.run_index = 0

    def access(self, principal=None):
        self.run_index += 1
        rid = f'r{self.run_index}'
        workspace = 'beta' if principal == self.bob else 'alpha'
        self.ledger.create(rid, workspace)
        self.ledger.start(rid, workspace, rid, 1)
        return KnowledgeAccess(self.store, principal or self.alice, VERSION, self.ledger, rid, workspace)


class KnowledgeSecurity(KnowledgeFixture):
    def test_real_corpus_includes_expanded_and_sources_pinned(self):
        self.assertEqual(len(CORPUS['records']), 4)
        for row in CORPUS['records']:
            self.assertNotIn('{*', row['body'])
            self.assertEqual(row['provenance']['origin'], 'official_snapshot')
            for part in row['provenance']['parts']:
                raw = (ROOT / 'reference/fastapi' / part['path']).read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), part['sha256'])
        record = self.store.read(self.alice, evidence_id=self.ids[0], version=VERSION)
        self.assertIn('with TestClient(app)', record['text'])

    def test_scope_search_read_and_unknown_indistinguishable(self):
        alpha = self.store.search(self.alice, query='TestClient lifespan', version=VERSION)
        beta = self.store.search(self.bob, query='TestClient lifespan', version=VERSION)
        self.assertEqual([x['evidence_id'] for x in alpha['hits']], [self.ids[0]])
        self.assertEqual([x['evidence_id'] for x in beta['hits']], [self.secret_id])
        for eid in (self.secret_id, 'does-not-exist'):
            with self.assertRaisesRegex(EvidenceUnavailable, '^evidence_unavailable$'):
                self.store.read(self.alice, evidence_id=eid, version=VERSION)
        self.assertNotIn('PRIVATE_BETA_CANARY', json.dumps(alpha))

    def test_version_filter_never_falls_back(self):
        result = self.store.search(self.alice, query='TestClient', version='0.135.1')
        self.assertEqual(result['hits'], [])
        with self.assertRaises(EvidenceUnavailable):
            self.store.read(self.alice, evidence_id=self.ids[0], version='0.135.1')

    def test_member_revocation_after_warm_read(self):
        self.store.read(self.alice, evidence_id=self.ids[0], version=VERSION)
        self.store.revoke_member('alice')
        with self.assertRaises(AccessDenied):
            self.store.search(self.alice, query='TestClient', version=VERSION)
        with self.assertRaises(AccessDenied):
            self.store.read(self.alice, evidence_id=self.ids[0], version=VERSION)

    def test_reader_cannot_ingest_or_withdraw(self):
        with self.assertRaises(AccessDenied):
            self.store.ingest(self.alice, **CORPUS['records'][0])
        with self.assertRaises(AccessDenied):
            self.store.withdraw(self.alice, self.ids[0])

    def test_dedupe_and_atomic_replacement(self):
        first = CORPUS['records'][0]
        self.assertEqual(self.store.ingest(self.editor, **first), self.ids[0])
        replacement = self.store.ingest(self.editor, **{**first, 'body': 'replacementmarker new text', 'provenance': {'origin': 'synthetic_replacement_fixture'}})
        self.assertNotEqual(replacement, self.ids[0])
        with self.assertRaises(EvidenceUnavailable):
            self.store.read(self.alice, evidence_id=self.ids[0], version=VERSION)
        self.assertEqual(self.store.search(self.alice, query='replacementmarker', version=VERSION)['hits'][0]['evidence_id'], replacement)
        self.assertEqual(self.store.search(self.alice, query='TestClient', version=VERSION)['hits'], [])

    def test_withdrawal_blocks_read_search_and_final_delivery(self):
        access = self.access()
        found = access.search(query='TestClient lifespan', version=VERSION)['hits'][0]
        response = {'text': 'Use TestClient context.', 'citations': [found['evidence_id']]}
        access.check_delivery(response)
        self.store.withdraw(self.editor, found['evidence_id'])
        self.assertEqual(self.store.search(self.alice, query='TestClient lifespan', version=VERSION)['hits'], [])
        with self.assertRaises(EvidenceUnavailable):
            access.check_delivery(response)
        self.assertEqual(access.execute('read_evidence', {'evidence_id': found['evidence_id']})['status'], 'unavailable')

    def test_unknown_and_unobserved_citations_rejected(self):
        access = self.access()
        for eid in ('invented', self.secret_id, self.ids[0]):
            with self.assertRaises(EvidenceUnavailable):
                access.check_delivery({'text': 'claim', 'citations': [eid]})
        with self.assertRaises(EvidenceUnavailable):
            access.check_delivery({'text': 'claim', 'citations': []})

    def test_tool_scope_and_version_injection(self):
        access = self.access()
        rejected = access.execute('search_knowledge', {'query': 'TestClient', 'version': VERSION, 'workspace': 'beta'})
        self.assertEqual(rejected['status'], 'rejected')
        wrong = access.execute('search_knowledge', {'query': 'TestClient', 'version': '0.135.1'})
        self.assertEqual(wrong['reason'], 'version_mismatch')
        private = access.execute('read_evidence', {'evidence_id': self.secret_id})
        self.assertEqual(private, {'status': 'unavailable'})
        self.assertEqual(access.execute('shell', {'command': 'anything'})['status'], 'rejected')

    def test_fts_operator_text_is_literal_and_cannot_escape_scope(self):
        literal = self.store.search(self.alice, query='or', version=VERSION)
        operator_text = self.store.search(self.alice, query='" OR *', version=VERSION)
        self.assertEqual(operator_text, literal)
        self.assertNotIn('PRIVATE_BETA_CANARY', json.dumps(operator_text))
        for query in ("x' OR 1=1 --", 'PRIVATE_BETA_CANARY'):
            response = self.store.search(self.alice, query=query, version=VERSION)
            self.assertEqual(response['hits'], [])

    def test_tool_budget_exhaustion(self):
        access = self.access()
        for _ in range(6):
            self.assertEqual(access.search(query='TestClient', version=VERSION)['status'], 'ok')
        self.assertEqual(access.search(query='TestClient', version=VERSION), {'status': 'rejected', 'reason': 'budget'})

    def test_database_reopen_preserves_evidence_identity(self):
        reopened = KnowledgeStore(self.store.path)
        hit = reopened.search(self.alice, query='TestClient lifespan', version=VERSION)['hits'][0]
        self.assertEqual(hit['evidence_id'], self.ids[0])
        self.assertEqual(hit['sha256'], hashlib.sha256(CORPUS['records'][0]['body'].encode()).hexdigest())

    def test_stale_request_cannot_deliver_known_citation(self):
        access = self.access()
        hit = access.search(query='TestClient lifespan', version=VERSION)['hits'][0]
        self.ledger.supplement(access.host_run_id, 'alpha', 1)
        with self.assertRaisesRegex(Rejected, 'stale_revision'):
            access.check_delivery({'text': 'old result', 'citations': [hit['evidence_id']]})

    def test_large_excerpt_marks_truncation_and_full_read_is_explicit(self):
        body = 'longmarker ' + 'x' * 8000
        eid = self.store.ingest(self.editor, source_key='long-fixture', version=VERSION,
            title='longmarker', body=body, provenance={'origin': 'synthetic_size_fixture'})
        hit = self.store.search(self.alice, query='longmarker', version=VERSION)['hits'][0]
        self.assertTrue(hit['truncated'])
        self.assertEqual(len(hit['text']), 6000)
        full = self.store.read(self.alice, evidence_id=eid, version=VERSION, full=True)
        self.assertFalse(full['truncated'])
        self.assertEqual(full['text'], body)

    def test_http_auth_search_read_and_direct_download(self):
        alpha_token, beta_token = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        app = create_app(self.store, {hashlib.sha256(alpha_token.encode()).hexdigest(): 'alice',
            hashlib.sha256(beta_token.encode()).hexdigest(): 'bob'})
        ha, hb = {'Authorization': 'Bearer ' + alpha_token}, {'Authorization': 'Bearer ' + beta_token}
        with TestClient(app) as client:
            url = f'/evidence/{self.ids[0]}/download?version={VERSION}'
            self.assertEqual(client.get(url).status_code, 401)
            good = client.get(url, headers=ha)
            self.assertEqual(good.status_code, 200)
            self.assertIn('with TestClient(app)', good.text)
            self.assertEqual(good.headers['cache-control'], 'no-store')
            for endpoint in (url, f'/evidence/{self.ids[0]}?version={VERSION}'):
                denied = client.get(endpoint, headers={**hb, 'X-Workspace': 'alpha', 'X-Role': 'editor'})
                self.assertEqual(denied.status_code, 404)
                self.assertNotIn('TestClient', denied.text)
            self.assertEqual(client.post('/search', headers=ha,
                json={'query': 'TestClient', 'version': VERSION, 'workspace': 'beta'}).status_code, 422)
            self.store.withdraw(self.editor, self.ids[0])
            self.assertEqual(client.get(url, headers=ha).status_code, 404)
            self.store.revoke_member('bob')
            self.assertEqual(client.post('/search', headers=hb, json={'query': 'TestClient', 'version': VERSION}).status_code, 403)


if __name__ == '__main__':
    unittest.main()
