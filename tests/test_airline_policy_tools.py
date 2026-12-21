"""A3 indexed policy tools with real frozen corpus and isolated business facts.

No model, port, experiment runner, development questions or answer labels.
Hooks inject revocation/revision changes at the index boundary, not live state.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from support_workbench.airline.contracts import Actor, POLICY_VERSION
from support_workbench.airline.policy_index import PolicyIndex, PolicyIndexError
from support_workbench.airline.repository import SQLiteRepository
from support_workbench.airline.service import AirlineService
from support_workbench.airline.tools import AirlineTools


class AirlineIndexedPolicyTools(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = ROOT / 'reference/data-first-audit-20261114/tau/data/tau2/domains/airline'
        raw = json.loads((directory / 'db.json').read_text())
        reservation = deepcopy(raw['reservations']['0BMOWC'])
        cls.owner_id = reservation['user_id']
        cls.snapshot = {'reservations': {'0BMOWC': reservation},
                        'users': {cls.owner_id: deepcopy(raw['users'][cls.owner_id])},
                        'flights': {number: deepcopy(raw['flights'][number]) for number in ('HAT250', 'HAT008')}}
        cls.policy = (directory / 'policy.md').read_text()
        cls.index = PolicyIndex.load()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repository = SQLiteRepository(Path(directory.name) / 'temporary.sqlite')
        self.service = AirlineService(self.repository, clock=lambda: 1800000000.0)
        self.service.seed_snapshot(deepcopy(self.snapshot), self.policy,
                                   {'owner': {'role': 'traveler', 'owner_id': self.owner_id}})
        self.actor = Actor('owner')
        self.request = self.service.create_request(self.actor, '0BMOWC', '准备变更方案')
        self.proxy = SimpleNamespace(metadata=self.index.metadata, search=self.index.search, read=self.index.read)
        self.tools = AirlineTools(self.service, self.actor, self.request['request_id'], 1, policy_index=self.proxy)

    def core_state(self):
        with self.repository.transaction('airline-local') as tx:
            return {kind: tx.list(kind) for kind in ('reservation', 'profile', 'flight', 'ledger', 'receipt', 'confirmation')}

    def deactivate_policy(self):
        with self.repository.transaction('airline-local', write=True) as tx:
            row = tx.get('policy', 'active')
            tx.update('policy', 'active', {**row['data'], 'active': False}, row['version'])

    def assert_no_delivery(self, result, reason):
        self.assertEqual(result['reason'], reason, result)
        self.assertIn(result['status'], {'rejected', 'unavailable'})
        self.assertNotIn('data', result)

    def test_real_bm25_search_registers_children_and_expanded_parents_for_read(self):
        before = self.core_state()
        result = self.tools.execute('search_policy', {'query': 'basic economy', 'limit': 3})
        self.assertEqual(result['status'], 'ok', result)
        search = result['data']
        self.assertEqual(search['retriever'], 'bm25_okapi_unicode_literal_v0')
        self.assertEqual(search['policy_version'], POLICY_VERSION)
        self.assertTrue(search['hits'])
        self.assertTrue(search['parents'])
        ids = {item['evidence_id'] for item in search['hits'] + search['parents']}
        self.assertEqual(self.tools.observed_evidence_ids, frozenset(ids))
        for record in (search['hits'][0], search['parents'][0]):
            reread = self.tools.execute('read_policy', {'evidence_id': record['evidence_id']})
            self.assertEqual(reread['status'], 'ok', reread)
            expected = {key: value for key, value in record.items() if key != 'score'}
            self.assertEqual(reread['data']['evidence'], expected)
            self.assertEqual(self.policy[expected['char_start']:expected['char_end']], expected['text'])
        self.assertEqual(before, self.core_state())

    def test_indexed_limit_and_schema_are_three_without_changing_legacy_limit(self):
        schema = next(item for item in self.tools.definitions() if item['name'] == 'search_policy')
        self.assertEqual(schema['parameters']['properties']['limit']['maximum'], 3)
        self.assertIn('BM25', schema['description'])
        for limit in (4, 10, True, 1.0, '3', 0):
            result = self.tools.execute('search_policy', {'query': 'gift card', 'limit': limit})
            self.assert_no_delivery(result, 'invalid_arguments')
        self.assertEqual(self.tools.calls, 0)
        observed = []
        def search(query, limit=3):
            observed.append(limit)
            return self.index.search(query, limit=limit)
        self.proxy.search = search
        self.assertEqual(self.tools.execute('search_policy', {'query': 'gift card'})['status'], 'ok')
        self.assertEqual(observed, [3])
        legacy = AirlineTools(self.service, self.actor, self.request['request_id'], 1)
        old_schema = next(item for item in legacy.definitions() if item['name'] == 'search_policy')
        self.assertEqual(old_schema['parameters']['properties']['limit']['maximum'], 10)
        self.assertEqual(legacy.execute('search_policy', {'query': 'gift card', 'limit': 4})['status'], 'ok')

    def test_unseen_index_id_and_injected_scope_are_refused(self):
        identifier = self.index.search('basic economy')['hits'][0]['evidence_id']
        self.assert_no_delivery(self.tools.execute('read_policy', {'evidence_id': identifier}), 'evidence_not_observed')
        self.assert_no_delivery(self.tools.execute('search_policy', {'query': 'basic', 'request_id': 'other'}), 'invalid_fields')
        self.assert_no_delivery(self.tools.execute('read_policy', {'evidence_id': identifier, 'revision': 2}), 'invalid_fields')
        self.assertEqual(self.tools.observed_evidence_ids, frozenset())

    def test_empty_and_mixed_chinese_queries_preserve_index_limitations(self):
        empty = self.tools.execute('search_policy', {'query': 'zz_unrepresented_token_zz'})
        self.assertEqual(empty['status'], 'empty')
        self.assertEqual((empty['data']['hits'], empty['data']['parents']), ([], []))
        self.assertEqual(self.tools.observed_evidence_ids, frozenset())
        mixed = self.tools.execute('search_policy', {'query': '能不能改签 basic economy'})
        self.assertEqual(mixed['status'], 'ok')
        self.assertIn('能不能改签', mixed['data']['query_processing']['tokens'])
        self.assertFalse(mixed['data']['query_processing']['cross_language_mapping'])
        self.assertTrue(mixed['data']['limitations'])

    def test_search_and_observations_are_defensive_copies(self):
        original = self.tools.execute('search_policy', {'query': 'basic economy'})['data']
        record = deepcopy(original['hits'][0])
        original['hits'][0]['text'] = 'caller altered result'
        original['parents'].clear()
        reread = self.tools.execute('read_policy', {'evidence_id': record['evidence_id']})
        self.assertEqual(reread['data']['evidence']['text'], record['text'])
        reread['data']['evidence']['title_path'].append('caller added title')
        again = self.tools.execute('read_policy', {'evidence_id': record['evidence_id']})
        self.assertEqual(again['data']['evidence']['title_path'], record['title_path'])

    def test_policy_deactivated_before_search_fails_without_index_execution(self):
        def forbidden(*args, **kwargs):
            self.fail('inactive policy must be rejected before searching')
        self.proxy.search = forbidden
        self.deactivate_policy()
        self.assert_no_delivery(self.tools.execute('search_policy', {'query': 'gift card'}), 'policy_unavailable')
        self.assertEqual(self.tools.calls, 1)
        self.assertEqual(self.tools.observed_evidence_ids, frozenset())

    def test_policy_deactivated_during_search_or_read_discards_delivery(self):
        def search(query, limit=3):
            result = self.index.search(query, limit=limit)
            self.deactivate_policy()
            return result
        self.proxy.search = search
        self.assert_no_delivery(self.tools.execute('search_policy', {'query': 'gift card'}), 'policy_unavailable')
        self.assertEqual(self.tools.observed_evidence_ids, frozenset())

    def test_policy_deactivated_during_read_is_not_returned(self):
        record = self.tools.execute('search_policy', {'query': 'gift card'})['data']['hits'][0]
        def read(identifier):
            result = self.index.read(identifier)
            self.deactivate_policy()
            return result
        self.proxy.read = read
        self.assert_no_delivery(self.tools.execute('read_policy', {'evidence_id': record['evidence_id']}), 'policy_unavailable')

    def test_new_revision_during_search_does_not_register_or_return_evidence(self):
        def search(query, limit=3):
            result = self.index.search(query, limit=limit)
            self.service.supplement(self.actor, self.request['request_id'], 1, 'new conditions')
            return result
        self.proxy.search = search
        self.assert_no_delivery(self.tools.execute('search_policy', {'query': 'basic economy'}), 'stale_revision')
        self.assertEqual(self.tools.observed_evidence_ids, frozenset())

    def test_revocation_during_search_blocks_policy_data(self):
        def search(query, limit=3):
            result = self.index.search(query, limit=limit)
            with self.repository.transaction('airline-local', write=True) as tx:
                tx.put_member('owner', 'traveler', self.owner_id, active=False)
            return result
        self.proxy.search = search
        self.assert_no_delivery(self.tools.execute('search_policy', {'query': 'gift card'}), 'access_denied')
        self.assertEqual(self.tools.observed_evidence_ids, frozenset())

    def test_canonical_read_content_cannot_change_under_same_id(self):
        record = self.tools.execute('search_policy', {'query': 'basic economy'})['data']['hits'][0]
        def read(identifier):
            value = self.index.read(identifier)
            value['text'] = 'X' + value['text'][1:]
            value['text_sha256'] = hashlib.sha256(value['text'].encode()).hexdigest()
            return value
        self.proxy.read = read
        self.assert_no_delivery(self.tools.execute('read_policy', {'evidence_id': record['evidence_id']}), 'evidence_changed')

    def test_index_source_and_search_response_versions_are_checked(self):
        self.proxy.metadata = lambda: {**self.index.metadata(), 'policy_version': 'unreviewed-version'}
        self.assert_no_delivery(self.tools.execute('search_policy', {'query': 'gift card'}), 'policy_scope_mismatch')
        self.proxy.metadata = self.index.metadata
        def search(query, limit=3):
            return {**self.index.search(query, limit=limit), 'policy_version': 'unreviewed-version'}
        self.proxy.search = search
        self.assert_no_delivery(self.tools.execute('search_policy', {'query': 'gift card'}), 'invalid_policy_response')
        self.assertEqual(self.tools.observed_evidence_ids, frozenset())

    def test_index_errors_are_safe_and_accepted_failures_keep_local_count(self):
        def safe_error(*args, **kwargs):
            raise PolicyIndexError('index_unavailable')
        self.proxy.search = safe_error
        self.assert_no_delivery(self.tools.execute('search_policy', {'query': 'gift card'}), 'index_unavailable')
        def unknown_error(*args, **kwargs):
            raise RuntimeError('private SQL or provider token should not be exposed')
        self.proxy.search = unknown_error
        result = self.tools.execute('search_policy', {'query': 'gift card'})
        self.assert_no_delivery(result, 'tool_outcome_unknown')
        self.assertNotIn('private SQL', json.dumps(result))
        self.assertEqual(self.tools.calls, 2)

    def test_quote_service_evidence_stays_readable_without_forging_index_ids(self):
        before = self.core_state()
        quoted = self.tools.execute('quote_change', {
            'target_flight_number': 'HAT008', 'target_date': '2024-05-16',
            'cabin': 'economy', 'payment_id': 'gift_card_1617909'})
        self.assertEqual(quoted['status'], 'ok', quoted)
        identifier = quoted['data']['proposal']['evidence'][0]['evidence_id']
        self.assertTrue(identifier.startswith('policy:'))
        reread = self.tools.execute('read_policy', {'evidence_id': identifier})
        self.assertEqual(reread['status'], 'ok', reread)
        self.assertEqual(reread['data']['coverage'], 'service_selected_excerpts_not_complete_policy')
        self.assertEqual(before, self.core_state())


if __name__ == '__main__':
    unittest.main()
