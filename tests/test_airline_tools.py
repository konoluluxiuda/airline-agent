"""Restricted tools against a temporary store; no network, model, or port.

Source-shaped public facts are copied into each test workspace. Review-only
expected answers are never loaded. Local call limits are not durable budgets.
"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from support_workbench.airline.contracts import Actor, AirlineError, POLICY_VERSION
from support_workbench.airline.repository import SQLiteRepository
from support_workbench.airline.service import AirlineService
from support_workbench.airline.tools import AirlineTools


class AirlineToolBoundary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = ROOT / 'reference/data-first-audit-20261114/tau/data/tau2/domains/airline'
        source = json.loads((directory / 'db.json').read_text())
        reservations = {rid: deepcopy(source['reservations'][rid]) for rid in ('0BMOWC', '00GMVN')}
        cls.owner_id = reservations['0BMOWC']['user_id']
        other_id = reservations['00GMVN']['user_id']
        cls.snapshot = {
            'reservations': reservations,
            'users': {uid: deepcopy(source['users'][uid]) for uid in (cls.owner_id, other_id)},
            'flights': {number: deepcopy(source['flights'][number]) for number in ('HAT250', 'HAT008', 'HAT204')},
        }
        cls.policy = (directory / 'policy.md').read_text()
        cls.members = {
            'owner': {'role': 'traveler', 'owner_id': cls.owner_id},
            'other': {'role': 'traveler', 'owner_id': other_id},
            'operator': {'role': 'operator', 'owner_id': None},
            'viewer': {'role': 'viewer', 'owner_id': None},
        }
        cls.quote_args = {
            'target_flight_number': 'HAT008', 'target_date': '2024-05-16',
            'cabin': 'economy', 'payment_id': 'gift_card_1617909',
        }

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repository = SQLiteRepository(Path(temporary.name) / 'airline.sqlite')
        self.service = AirlineService(self.repository, clock=lambda: 1800000000.0)
        self.service.seed_snapshot(deepcopy(self.snapshot), self.policy, self.members)
        self.actor = Actor('owner')
        self.request = self.service.create_request(self.actor, '0BMOWC', '先查询并准备方案')
        self.tools = AirlineTools(self.service, self.actor, self.request['request_id'], 1)

    def core_state(self):
        with self.repository.transaction('airline-local') as tx:
            return {kind: tx.list(kind, limit=1000)
                    for kind in ('reservation', 'profile', 'flight', 'ledger', 'receipt', 'confirmation')}

    def assert_rejected(self, result, reason):
        self.assertEqual(result['status'], 'rejected', result)
        self.assertEqual(result['reason'], reason)
        self.assertNotIn('data', result)

    def test_definitions_are_exactly_five_host_bound_tools_and_are_copied(self):
        definitions = self.tools.definitions()
        self.assertEqual({item['name'] for item in definitions},
                         {'read_reservation', 'search_flights', 'quote_change', 'search_policy', 'read_policy'})
        for definition in definitions:
            schema = definition['parameters']
            self.assertFalse(schema['additionalProperties'])
            self.assertFalse({'actor', 'user_id', 'role', 'request_id', 'revision', 'reservation_id'} & set(schema['properties']))
        definitions[0]['parameters']['additionalProperties'] = True
        self.assertFalse(self.tools.definitions()[0]['parameters']['additionalProperties'])
        for name in ('confirm', 'submit'):
            result = self.tools.execute(name, {})
            self.assert_rejected(result, 'illegal_tool')
            self.assertEqual(result['tool'], 'unknown')
        self.assertEqual(self.tools.calls, 0)

    def test_strict_schema_types_limits_and_identity_injection(self):
        invalid = [
            ('read_reservation', {'user_id': 'other'}),
            ('read_reservation', {'role': 'operator'}),
            ('read_reservation', {'request_id': 'foreign'}),
            ('read_reservation', {'reservation_id': '00GMVN'}),
            ('quote_change', {**self.quote_args, 'revision': 2}),
            ('quote_change', {**self.quote_args, 'actor': {'user_id': 'operator'}}),
            ('quote_change', {k: v for k, v in self.quote_args.items() if k != 'payment_id'}),
            ('quote_change', {**self.quote_args, 'payment_id': ' padded '}),
            ('quote_change', {**self.quote_args, 'target_flight_number': 'HAT008\n'}),
            ('search_flights', []), ('search_flights', {'limit': True}),
            ('search_flights', {'limit': 0}), ('search_flights', {'limit': 11}),
            ('search_flights', {'limit': 1.0}), ('search_flights', {'limit': '1'}),
            ('search_flights', {'target_date': '2024-13-01'}),
            ('search_flights', {'target_date': '20240516'}),
            ('search_flights', {'target_date': True}), ('search_flights', {'cabin': []}),
            ('search_policy', {'query': ''}), ('search_policy', {'query': 'x' * 2049}),
            ('read_policy', {'evidence_id': 'x' * 257}),
        ]
        for name, arguments in invalid:
            with self.subTest(name=name, arguments=arguments):
                result = self.tools.execute(name, arguments)
                self.assertEqual(result['status'], 'rejected', result)
                self.assertNotIn('data', result)
        self.assert_rejected(self.tools.execute('read_reservation', {}, call_id='bad call'), 'invalid_call_id')
        self.assertEqual(self.tools.calls, 0)  # Admission rejects are not accepted service calls.

    def test_context_is_trusted_authorized_and_revision_bound(self):
        for actor in (Actor('other'), Actor('viewer')):
            with self.assertRaises(AirlineError) as caught:
                AirlineTools(self.service, actor, self.request['request_id'], 1)
            self.assertEqual(caught.exception.code, 'access_denied')
        for kwargs in ({'revision': True}, {'revision': 2}, {'max_calls': 7}, {'max_calls': False}):
            parameters = {'revision': 1, **kwargs}
            with self.assertRaises(AirlineError):
                AirlineTools(self.service, self.actor, self.request['request_id'], **parameters)
        with self.assertRaises(AirlineError):
            AirlineTools(self.service, {'user_id': 'owner'}, self.request['request_id'], 1)
        result = self.tools.execute('read_reservation', {})
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['data']['reservation_id'], '0BMOWC')
        self.assertTrue(result['data']['payment_methods'])

    def test_missing_date_and_search_return_feedback_without_booking_writes(self):
        before = self.core_state()
        missing = self.tools.execute('search_flights', {})
        self.assertEqual(missing['status'], 'needs_info')
        self.assertEqual(missing['data'], {'status': 'needs_info', 'missing': ['target_date'], 'items': []})
        found = self.tools.execute('search_flights', {'target_date': '2024-05-16', 'cabin': 'economy', 'limit': 1})
        self.assertEqual(found['status'], 'ok')
        self.assertEqual(len(found['data']['items']), 1)
        item = found['data']['items'][0]
        self.assertEqual((item['flight_number'], item['origin'], item['destination'], item['price_cents']),
                         ('HAT250', 'MIA', 'LAX', 13700))
        all_candidates = self.tools.execute('search_flights', {'target_date': '2024-05-16', 'cabin': 'economy'})
        self.assertTrue(any(x['flight_number'] == 'HAT008' and x['price_cents'] == 18000
                            for x in all_candidates['data']['items']))
        empty = self.tools.execute('search_flights', {'target_date': '2030-01-01'})
        self.assertEqual(empty['status'], 'empty')
        self.assertEqual(before, self.core_state())

    def test_quote_prepares_proposal_without_consent_or_business_commit(self):
        before = self.core_state()
        result = self.tools.execute('quote_change', deepcopy(self.quote_args), call_id='quote-1')
        self.assertEqual(result['status'], 'ok', result)
        quote = result['data']
        self.assertEqual(quote['status'], 'awaiting_confirmation')
        p = quote['proposal']
        self.assertEqual((p['old_fare_cents'], p['new_fare_cents'], p['party_size'], p['delta_cents']),
                         (15900, 18000, 2, 4200))
        self.assertEqual(p['request_revision'], 1)
        self.assertEqual(p['policy_version'], POLICY_VERSION)
        self.assertEqual(before, self.core_state())
        request = self.service.get_request(self.actor, self.request['request_id'])
        self.assertEqual((request['state'], request['quote_id']), ('proposal_ready', quote['quote_id']))
        evidence_id = p['evidence'][0]['evidence_id']
        self.assertIn(evidence_id, self.tools.observed_evidence_ids)
        self.assertEqual(self.tools.execute('read_policy', {'evidence_id': evidence_id})['status'], 'ok')
        self.assertEqual(self.service.receipt_for_quote(self.actor, quote['quote_id'])['receipt'], None)

    def test_revision_changed_before_call_is_not_delivered(self):
        self.service.supplement(self.actor, self.request['request_id'], 1, '改用新条件')
        self.assert_rejected(self.tools.execute('read_reservation', {}), 'stale_revision')
        self.assertEqual(self.tools.calls, 1)
        replacement = AirlineTools(self.service, self.actor, self.request['request_id'], 2)
        self.assertEqual(replacement.execute('read_reservation', {})['status'], 'ok')
        self.assertEqual(replacement.calls, 1)  # A new facade is not a cumulative budget.

    def test_revision_changed_during_call_discards_output_and_evidence(self):
        original = self.service.policy_evidence

        def changed(actor):
            data = original(actor)
            self.service.supplement(self.actor, self.request['request_id'], 1, '并发补充')
            return data

        self.service.policy_evidence = changed
        result = self.tools.execute('search_policy', {'query': 'gift card'})
        self.assert_rejected(result, 'stale_revision')
        self.assertEqual(self.tools.observed_evidence_ids, frozenset())

    def test_scope_and_closed_request_are_rechecked(self):
        with self.repository.transaction('airline-local', write=True) as tx:
            row = tx.get('request', self.request['request_id'])
            data = deepcopy(row['data'])
            data['reservation_id'] = '00GMVN'
            tx.update('request', row['id'], data, row['version'])
        self.assert_rejected(self.tools.execute('read_reservation', {}), 'request_scope_changed')
        with self.repository.transaction('airline-local', write=True) as tx:
            row = tx.get('request', self.request['request_id'])
            data = {**row['data'], 'reservation_id': '0BMOWC', 'state': 'closed'}
            tx.update('request', row['id'], data, row['version'])
        self.assert_rejected(self.tools.execute('read_reservation', {}), 'request_closed')

    def test_revoked_membership_during_read_discards_output(self):
        original = self.service.get_reservation

        def revoked(actor, reservation_id):
            data = original(actor, reservation_id)
            with self.repository.transaction('airline-local', write=True) as tx:
                tx.put_member('owner', 'traveler', self.owner_id, active=False)
            return data

        self.service.get_reservation = revoked
        result = self.tools.execute('read_reservation', {})
        self.assertEqual((result['status'], result['reason']), ('unavailable', 'access_denied'))
        self.assertNotIn('data', result)
        self.assertEqual(self.tools.calls, 1)

    def test_local_limit_keeps_failures_and_duplicate_ids_never_replay(self):
        tools = AirlineTools(self.service, self.actor, self.request['request_id'], 1, max_calls=2)
        failed = tools.execute('quote_change', {**self.quote_args, 'payment_id': 'not-registered'}, call_id='failed-1')
        self.assert_rejected(failed, 'invalid_payment')
        good = tools.execute('read_reservation', {}, call_id='read-1')
        self.assertEqual(good['status'], 'ok')
        duplicate = tools.execute('read_reservation', {}, call_id='read-1')
        self.assert_rejected(duplicate, 'duplicate_call_do_not_replay')
        exhausted = tools.execute('read_reservation', {}, call_id='read-2')
        self.assert_rejected(exhausted, 'local_tool_budget')
        self.assertEqual(tools.calls, 2)
        self.assertEqual(len(tools.receipts), 2)
        self.assertEqual(set(tools.receipts[0]), {'call_id', 'tool', 'status', 'reason', 'local_call_number'})
        self.assertIn('not_persistent_agent_ledger', good['local_budget']['scope'])
        copied = tools.receipts
        copied.clear()
        self.assertEqual(len(tools.receipts), 2)

    def test_unknown_quote_outcome_is_safe_counted_and_not_replayed(self):
        before = self.core_state()
        original = self.service.quote_change

        def response_lost(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError('raw SQL private-token and configuration')

        self.service.quote_change = response_lost
        result = self.tools.execute('quote_change', deepcopy(self.quote_args), call_id='lost-quote')
        self.assertEqual((result['status'], result['reason']), ('unavailable', 'tool_outcome_unknown'))
        self.assertNotIn('data', result)
        self.assertNotIn('private-token', json.dumps(result))
        self.assertEqual(self.tools.calls, 1)
        self.assertEqual(self.tools.observed_evidence_ids, frozenset())
        self.assert_rejected(self.tools.execute('quote_change', deepcopy(self.quote_args), call_id='lost-quote'),
                             'duplicate_call_do_not_replay')
        with self.repository.transaction('airline-local') as tx:
            self.assertEqual(len(tx.list('quote')), 1)
        self.assertEqual(before, self.core_state())  # Proposal write is not a booking commit.

    def test_policy_read_requires_seen_id_and_search_discloses_literal_partial_coverage(self):
        selected = self.service.policy_evidence(self.actor)['items'][0]['evidence_id']
        self.assert_rejected(self.tools.execute('read_policy', {'evidence_id': selected}), 'evidence_not_observed')
        result = self.tools.execute('search_policy', {'query': '中文 gift card', 'limit': 1})
        self.assertEqual(result['status'], 'ok')
        data = result['data']
        self.assertEqual(data['retriever'], 'service-policy-excerpts-literal-and-v1')
        self.assertEqual(data['coverage'], 'service_selected_excerpts_not_complete_policy')
        self.assertTrue(data['query_processing']['non_ascii_omitted'])
        self.assertEqual(data['query_processing']['terms'], ['gift', 'card'])
        hit = data['hits'][0]
        self.assertEqual(self.policy[hit['char_start']:hit['char_end']], hit['text'])
        reread = self.tools.execute('read_policy', {'evidence_id': hit['evidence_id']})
        self.assertEqual(reread['data']['evidence'], hit)
        empty = self.tools.execute('search_policy', {'query': 'unrepresented_token'})
        self.assertEqual((empty['status'], empty['data']['hits']), ('empty', []))

    def test_policy_version_and_current_excerpt_match_are_required(self):
        found = self.tools.execute('search_policy', {'query': 'gift card'})['data']['hits'][0]
        original = self.service.policy_evidence

        def altered(actor):
            data = original(actor)
            for item in data['items']:
                if item['evidence_id'] == found['evidence_id']:
                    item['text'] = 'X' + item['text'][1:]  # Same length and ID, different content.
            return data

        self.service.policy_evidence = altered
        self.assert_rejected(self.tools.execute('read_policy', {'evidence_id': found['evidence_id']}), 'evidence_changed')

        def wrong_version(actor):
            return {**original(actor), 'policy_version': 'unreviewed-version'}

        self.service.policy_evidence = wrong_version
        self.assert_rejected(self.tools.execute('search_policy', {'query': 'gift card'}), 'policy_scope_mismatch')

    def test_concurrent_calls_share_one_serial_local_admission_limit(self):
        tools = AirlineTools(self.service, self.actor, self.request['request_id'], 1, max_calls=2)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda n: tools.execute('read_reservation', {}, call_id=f'concurrent-{n}'), range(4)))
        self.assertEqual(sum(result['status'] == 'ok' for result in results), 2)
        self.assertEqual(sum(result.get('reason') == 'local_tool_budget' for result in results), 2)
        self.assertEqual(tools.calls, 2)
        self.assertEqual([receipt['local_call_number'] for receipt in tools.receipts], [1, 2])


if __name__ == '__main__':
    unittest.main()
