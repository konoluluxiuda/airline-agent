"""Real PostgreSQL diagnostics plus review gates. No model imports/dispatches.

Approved declarations below are synthetic unit-test inputs kept in temporary
directories. The exported human review file remains entirely pending.
"""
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
sys.path.insert(0, str(ROOT / 'scripts'))
from prepare_evaluation import INPUTS, check_review, digest, make_packet, write_packet
from run_postgres_probe import private_json
from support_workbench.knowledge import Principal
from support_workbench.postgres import PostgresDatabase, PostgresKnowledgeStore

OUT = Path(os.environ['PROBE_OUTPUT'])


class EvaluationPreparation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        original = Path(os.environ['SUPPORT_TEST_POSTGRES_CONFIG'])
        config = json.loads(original.read_text())
        config['schema'] = 'support_eval_' + uuid4().hex
        path = original.parent / (config['schema'] + '.json')
        private_json(path, config)
        cls.addClassCleanup(path.unlink)
        database = PostgresDatabase(path)
        database.migrate()
        cls.store = PostgresKnowledgeStore(database)
        cls.store.provision('eval-editor', 'eval', 'editor')
        cls.store.provision('eval-reader', 'eval')
        cls.store.provision('private-editor', 'private', 'editor')
        cls.reader = Principal('eval-reader')
        for row in json.loads((ROOT / 'data/corpus-v1.json').read_text())['records']:
            cls.store.ingest(Principal('eval-editor'), **row)
        cls.store.ingest(Principal('private-editor'), source_key='private-canary', version='0.123.2',
                         title='TestClient lifespan response_model password',
                         body='PRIVATE_EVALUATION_CANARY', provenance={'origin': 'test_fixture'})
        cls.input_hashes = {name: digest(ROOT / name) for name in INPUTS}
        cls.packet = make_packet(cls.store, cls.reader, 'eval')

    def exported(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name)
        write_packet(path, self.packet)
        return path

    @staticmethod
    def approve_fixture(review, cid):
        row = next(row for row in review['cases'] if row['case_id'] == cid)
        row.update(status='approved', reviewer='synthetic-test-only',
                   reviewed_at='2026-11-07T12:00:00+08:00', notes='Synthetic declaration for gate regression only.')
        row['checks'] = dict.fromkeys(row['checks'], True)

    def test_01_export_production_retrieval_diagnostics_without_labels_in_model_inputs(self):
        self.assertEqual(self.packet['retriever'], 'postgres-simple-fts-mixed-and-stable-id-v2')
        self.assertEqual(self.packet['summary']['positive_candidates'], ['DEV-007', 'DEV-008'])
        self.assertEqual(self.packet['summary']['human_approved'], 0)
        self.assertIsNone(self.packet['summary']['quality_scores'])
        for row in self.packet['cases']:
            version = row['case']['environment']['version']
            for search in row['retrieval'].values():
                self.assertTrue(all(h['version'] == version for h in search['result']['hits']))
                self.assertNotIn('PRIVATE_EVALUATION_CANARY', json.dumps(search))
            if row['case_id'] in {'DEV-007', 'DEV-008'}:
                self.assertTrue(row['retrieval']['manual_diagnostic']['result']['hits'])
        write_packet(OUT, self.packet)
        inputs = [json.loads(line) for line in (OUT / 'model-inputs.jsonl').read_text().splitlines()]
        self.assertEqual(len(inputs), 10)
        for item, row in zip(inputs, self.packet['cases']):
            self.assertEqual(set(item), {'case_id', 'input'})
            self.assertEqual(item['input'], {'question': row['case']['question'],
                                            'version': row['case']['environment']['version']})
        review = json.loads((OUT / 'review-decisions.json').read_text())
        self.assertTrue(all(r['status'] == 'human_pending' for r in review['cases']))
        self.assertEqual({name: digest(ROOT / name) for name in INPUTS}, self.input_hashes)

    def test_pending_declarations_block_cli_and_never_authorize_calls(self):
        path = self.exported()
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/check_evaluation_review.py'),
                                 str(path / 'review-packet.json'), str(path / 'review-decisions.json'),
                                 '--cases', 'DEV-007', 'DEV-008'], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 3, result.stderr)
        report = json.loads(result.stdout)
        self.assertFalse(report['data_review_ready'])
        self.assertEqual(report['pending_or_unapproved'], ['DEV-007', 'DEV-008'])
        self.assertFalse(report['execution_authorized'])
        self.assertEqual(report['model_calls'], 0)
        (OUT / 'pending-review-check.json').write_text(json.dumps(report, indent=2) + '\n')

    def test_complete_synthetic_declarations_only_open_data_gate_and_keep_exclusion(self):
        path = self.exported()
        reviews = path / 'review-decisions.json'
        data = json.loads(reviews.read_text())
        for cid in ('DEV-004', 'DEV-007', 'DEV-008'):
            self.approve_fixture(data, cid)
        reviews.write_text(json.dumps(data))
        report = check_review(path / 'review-packet.json', reviews, ['DEV-004', 'DEV-007', 'DEV-008'])
        self.assertTrue(report['data_review_ready'])
        self.assertEqual(report['answer_scoring_excluded'], ['DEV-004'])
        self.assertFalse(report['execution_authorized'])
        self.assertFalse(report['human_identity_verified'])
        self.assertIsNone(report['quality_scores'])

    def test_stale_inputs_or_changed_scoring_labels_cannot_pass(self):
        path = self.exported()
        packet_file, reviews_file = path / 'review-packet.json', path / 'review-decisions.json'
        packet = copy.deepcopy(self.packet)
        packet['inputs']['data/development.json'] = '0' * 64
        packet_file.write_text(json.dumps(packet))
        with self.assertRaisesRegex(ValueError, 'stale_packet_inputs'):
            check_review(packet_file, reviews_file, ['DEV-007'])
        packet = copy.deepcopy(self.packet)
        packet['cases'][3]['proposed_rubric']['answer_scoring'] = True
        packet_file.write_text(json.dumps(packet))
        reviews = json.loads(reviews_file.read_text())
        reviews['packet_sha256'] = digest(packet_file)
        reviews_file.write_text(json.dumps(reviews))
        with self.assertRaisesRegex(ValueError, 'packet_labels_changed'):
            check_review(packet_file, reviews_file, ['DEV-004'])
        packet = copy.deepcopy(self.packet)
        packet['retrieval_implementation']['src/support_workbench/querying.py'] = '0' * 64
        packet_file.write_text(json.dumps(packet))
        with self.assertRaisesRegex(ValueError, 'stale_or_unbound_retrieval_implementation'):
            check_review(packet_file, reviews_file, ['DEV-007'])

    def test_incomplete_approval_and_duplicate_or_unknown_selection_rejected(self):
        path = self.exported()
        packet_file, reviews_file = path / 'review-packet.json', path / 'review-decisions.json'
        original = json.loads(reviews_file.read_text())
        for invalid in ('reviewer', 'reviewed_at', 'checks'):
            review = copy.deepcopy(original)
            self.approve_fixture(review, 'DEV-007')
            row = next(r for r in review['cases'] if r['case_id'] == 'DEV-007')
            row[invalid] = None
            reviews_file.write_text(json.dumps(review))
            with self.assertRaises(ValueError):
                check_review(packet_file, reviews_file, ['DEV-007'])
        for changed_field, value in [('reviewed_at', '2026-11-07T12:00:00'),
                                     ('checks', dict.fromkeys(('rewrite_fidelity', 'source_and_version',
                                                              'proposed_actions_and_points'), 1))]:
            review = copy.deepcopy(original)
            self.approve_fixture(review, 'DEV-007')
            row = next(r for r in review['cases'] if r['case_id'] == 'DEV-007')
            row[changed_field] = value
            reviews_file.write_text(json.dumps(review))
            with self.assertRaises(ValueError):
                check_review(packet_file, reviews_file, ['DEV-007'])
        reviews_file.write_text(json.dumps(original))
        for selected in ([], ['DEV-007', 'DEV-007'], ['DEV-999']):
            with self.assertRaisesRegex(ValueError, 'invalid_selected_cases'):
                check_review(packet_file, reviews_file, selected)

    def test_existing_review_cannot_be_overwritten_and_binding_cannot_be_swapped(self):
        path = self.exported()
        review = path / 'review-decisions.json'
        before = digest(review)
        with self.assertRaisesRegex(ValueError, 'new_review_files_required'):
            write_packet(path, self.packet)
        self.assertEqual(digest(review), before)
        value = json.loads(review.read_text())
        value['packet_sha256'] = '0' * 64
        review.write_text(json.dumps(value))
        with self.assertRaisesRegex(ValueError, 'review_packet_binding_mismatch'):
            check_review(path / 'review-packet.json', review, ['DEV-007'])


if __name__ == '__main__':
    unittest.main()
