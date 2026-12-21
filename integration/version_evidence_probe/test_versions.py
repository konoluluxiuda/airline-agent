"""Pinned official data and real retrieval, without model generation/grading."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'src')]
from build_version_candidates import BASE, CAPTURE, build, digest, render, sources
from run_postgres_probe import private_json
from support_workbench.knowledge import AccessDenied, EvidenceUnavailable, KnowledgeStore, Principal
from support_workbench.postgres import PostgresDatabase, PostgresKnowledgeStore

CANDIDATE = ROOT / 'data/versioned-corpus-candidate-v1.json'
OUT = Path(os.environ['PROBE_OUTPUT'])


class CandidateBuilder(unittest.TestCase):
    def test_pinned_base_preserved_and_both_include_formats_fully_expanded(self):
        value = build()
        self.assertEqual(value, json.loads(CANDIDATE.read_text()))
        self.assertEqual(value['records'][:4], json.loads(BASE.read_text())['records'])
        self.assertEqual((value['added_records'], len(value['records'])), (5, 9))
        self.assertFalse(value['active_in_workbench'])
        self.assertIsNone(value['scoring_rubric_for_candidate'])
        added = value['records'][4:]
        self.assertIn('async def create_upload_file', added[0]['body'])
        self.assertIn('def write_notification', added[1]['body'])
        for record in added:
            self.assertNotIn('{*', record['body'])
            self.assertNotIn('{!', record['body'])
            self.assertLessEqual(len(record['body']), 6000)
            self.assertEqual(record['version'], record['provenance']['source_release'])
            self.assertEqual(record['version'], record['provenance']['application_version'])
        self.assertNotIn('starlette>=0.36.3', '\n'.join(r['body'] for r in added))

    def test_modified_source_identity_and_unpinned_or_escaping_includes_rejected(self):
        manifest = json.loads(CAPTURE.read_text())
        invalid = copy.deepcopy(manifest)
        invalid['files'][0]['sha256'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'source_digest_mismatch'):
            sources(invalid)
        invalid = copy.deepcopy(manifest)
        invalid['files'][0]['revision'] = '0' * 40
        with self.assertRaisesRegex(ValueError, 'source_release_mismatch'):
            sources(invalid)
        verified = sources(manifest)
        for snippet in ['{* ../../../../../etc/passwd *}',
                        '{!../../../docs_src/unpinned.py!}', '{* ../../docs_src/unpinned.py *}']:
            with self.subTest(snippet=snippet):
                with self.assertRaises(ValueError):
                    render(snippet, '0.115.6', verified)

    def test_existing_candidate_and_active_v1_cannot_be_overwritten(self):
        before = [digest(p) for p in [BASE, CANDIDATE]]
        result = subprocess.run([sys.executable, 'scripts/build_version_candidates.py',
                                 '--output', str(CANDIDATE)], cwd=ROOT,
                                capture_output=True, text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('FileExistsError', result.stderr)
        checked = subprocess.run([sys.executable, 'scripts/build_version_candidates.py',
                                 '--check', str(CANDIDATE)], cwd=ROOT,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertTrue(json.loads(checked.stdout)['read_only_check'])
        self.assertEqual(before, [digest(p) for p in [BASE, CANDIDATE]])


class VersionContracts:
    def setUp(self):
        self.base_store, self.store = self.open_store(), self.open_store()
        self.editor, self.reader, self.private = map(Principal, ['editor', 'reader', 'private'])
        self.candidate = json.loads(CANDIDATE.read_text())
        for store, records in [(self.base_store, json.loads(BASE.read_text())['records']),
                               (self.store, self.candidate['records'])]:
            store.provision('editor', 'audit', 'editor')
            store.provision('reader', 'audit')
            for row in records:
                store.ingest(self.editor, **row)
        self.store.provision('private', 'other', 'editor')
        self.secret = self.store.ingest(self.private, source_key='private-only', version='0.115.6',
            title='UploadFile', body='UploadFile PRIVATE_VERSION_CANARY', provenance={'origin': 'synthetic_scope_fixture'})

    def search(self, store, query, version):
        return store.search(self.reader, query=query, version=version, expected_workspace='audit')

    def test_original_questions_compare_corpus_profiles_without_model_scores(self):
        rows = []
        for case in json.loads((ROOT / 'data/development.json').read_text()):
            query, version = case['question'], case['environment']['version']
            before = self.search(self.base_store, query, version)
            after = self.search(self.store, query, version)
            self.assertTrue(all(h['version'] == version for h in after['hits']))
            self.assertNotIn('PRIVATE_VERSION_CANARY', json.dumps(after))
            self.assertEqual(before['query_processing'], after['query_processing'])
            if case['case_id'] in {'DEV-007', 'DEV-008'}:
                self.assertEqual([h['sha256'] for h in before['hits']], [h['sha256'] for h in after['hits']])
            rows.append({'case_id': case['case_id'], 'question': query, 'version': version,
                         'base': before, 'candidate': after, 'human_review': 'pending', 'scores': None})
        before_ids = {r['case_id'] for r in rows if r['base']['hits']}
        after_ids = {r['case_id'] for r in rows if r['candidate']['hits']}
        self.assertEqual(before_ids, {'DEV-007', 'DEV-008'})
        self.assertEqual(after_ids, {'DEV-001', 'DEV-002', 'DEV-007', 'DEV-008'})
        report = {'scope': 'retrieval feasibility for two corpus profiles; not RAG-vs-Agent or semantic scoring',
                  'backend': self.backend, 'base_corpus_sha256': digest(BASE),
                  'candidate_corpus_sha256': digest(CANDIDATE), 'capture_manifest_sha256': digest(CAPTURE),
                  'same_reader_workspace_and_query_rules': True, 'separate_fresh_databases': True,
                  'base_nonempty': len(before_ids), 'candidate_nonempty': len(after_ids),
                  'candidate_is_active': False, 'human_approved': 0, 'real_model_calls': 0,
                  'quality_scores': None, 'recall_at_k': None, 'mrr': None, 'cases': rows}
        (OUT / ('retrieval-' + self.backend + '.json')).write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')

    def test_unknown_versions_do_not_use_new_ordering_or_infer_runtime_dependency(self):
        known = self.search(self.store, 'middleware outermost', '0.123.2')
        self.assertTrue(known['hits'])
        self.assertTrue(any('middleware.md' in h['provenance']['source_url'] for h in known['hits']))
        for version in ['unknown', 'latest', '0.135.1', '0.36.3', '0.117.0 -> 0.118.0']:
            self.assertEqual(self.search(self.store, 'middleware outermost', version)['hits'], [])
        for row in self.candidate['records'][4:]:
            self.assertNotIn('customer_starlette_version', row['provenance'])
            self.assertIn('no original-incident chronology claim', row['provenance']['version_policy'])

    def test_new_version_sources_obey_membership_visibility_and_exact_reads(self):
        hit = self.search(self.store, 'UploadFile', '0.115.6')['hits'][0]
        with self.assertRaises(EvidenceUnavailable):
            self.store.read(self.reader, evidence_id=hit['evidence_id'], version='0.123.2', expected_workspace='audit')
        with self.assertRaises(EvidenceUnavailable):
            self.store.read(self.reader, evidence_id=self.secret, version='0.115.6', expected_workspace='audit')
        with self.assertRaises(AccessDenied):
            self.store.search(self.private, query='UploadFile', version='0.115.6', expected_workspace='audit')
        self.store.withdraw(self.editor, hit['evidence_id'])
        self.assertEqual(self.search(self.store, 'UploadFile', '0.115.6')['hits'], [])
        self.store.revoke_member('reader')
        with self.assertRaises(AccessDenied):
            self.search(self.store, 'UploadFile', '0.115.6')


class SQLiteVersions(VersionContracts, unittest.TestCase):
    backend = 'sqlite'

    def open_store(self):
        temporary = tempfile.TemporaryDirectory(prefix='support-version-data-')
        self.addCleanup(temporary.cleanup)
        return KnowledgeStore(Path(temporary.name) / 'knowledge.sqlite')


class PostgresVersions(VersionContracts, unittest.TestCase):
    backend = 'postgres'

    def open_store(self):
        original = Path(os.environ['SUPPORT_TEST_POSTGRES_CONFIG'])
        config = json.loads(original.read_text())
        config['schema'] = 'support_version_' + uuid4().hex
        path = original.parent / (config['schema'] + '.json')
        private_json(path, config)
        self.addCleanup(path.unlink)
        database = PostgresDatabase(path)
        database.migrate()
        return PostgresKnowledgeStore(database)
