"""HTTP contract checks against a temporary airline store; no listening port.

Uses public source-shaped facts, never candidate review-only expected answers.
All identity tokens are random, test-local, and never printed or persisted.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import secrets
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from fastapi.testclient import TestClient
from support_workbench.airline.api import create_app
from support_workbench.airline.repository import SQLiteRepository
from support_workbench.airline.service import AirlineService


class AirlineAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = json.loads((ROOT / 'reference/data-first-audit-20261114/tau/data/tau2/domains/airline/db.json').read_text())
        reservations = {rid: deepcopy(source['reservations'][rid]) for rid in ('0BMOWC', '00GMVN')}
        owners = {r['user_id'] for r in reservations.values()}
        cls.snapshot = {
            'reservations': reservations,
            'users': {uid: deepcopy(source['users'][uid]) for uid in owners},
            'flights': {number: deepcopy(source['flights'][number]) for number in ('HAT250', 'HAT008', 'HAT204')},
        }
        cls.policy = (ROOT / 'reference/data-first-audit-20261114/tau/data/tau2/domains/airline/policy.md').read_text()
        cls.members = {
            'owner': {'role': 'traveler', 'owner_id': 'daiki_li_5039'},
            'other': {'role': 'traveler', 'owner_id': 'aarav_brown_5556'},
            'operator': {'role': 'operator', 'owner_id': None},
            'viewer': {'role': 'viewer', 'owner_id': None},
        }

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.now = 1800000000.0
        self.repository = SQLiteRepository(Path(temp.name) / 'airline.sqlite')
        self.service = AirlineService(self.repository, clock=lambda: self.now)
        self.service.seed_snapshot(deepcopy(self.snapshot), self.policy, self.members)
        tokens = {name: secrets.token_urlsafe(24) for name in self.members}
        self.headers = {name: {'Authorization': 'Bearer ' + value} for name, value in tokens.items()}
        self.client = TestClient(create_app(self.service, {
            hashlib.sha256(value.encode()).hexdigest(): name for name, value in tokens.items()}))
        self.addCleanup(self.client.close)

    def post(self, path, body=None, role='owner'):
        return self.client.post(path, headers=self.headers[role], json=body)

    def get(self, path, role='owner'):
        return self.client.get(path, headers=self.headers[role])

    def make_quote(self):
        created = self.post('/requests', {'reservation_id': '0BMOWC', 'text': '请先准备方案，不直接办理'})
        self.assertEqual(created.status_code, 200)
        r = created.json()
        quoted = self.post('/requests/' + r['request_id'] + '/quotes', {
            'revision': 1, 'target_flight_number': 'HAT008', 'target_date': '2024-05-16',
            'cabin': 'economy', 'payment_id': 'gift_card_1617909'})
        self.assertEqual(quoted.status_code, 200, quoted.text)
        return r, quoted.json()

    def core_state(self):
        with self.repository.transaction('airline-local') as tx:
            return {kind: tx.list(kind, limit=1000) for kind in ('reservation', 'profile', 'flight', 'ledger', 'receipt')}

    def test_identity_ownership_and_roles_come_from_server_mapping(self):
        self.assertEqual(self.client.get('/session').status_code, 401)
        self.assertEqual(self.client.get('/session', headers={'Authorization': 'Bearer invalid'}).status_code, 401)
        session = self.get('/session').json()
        self.assertEqual((session['user_id'], session['role'], session['owner_id']), ('owner', 'traveler', 'daiki_li_5039'))
        own = self.get('/reservations').json()['items']
        self.assertEqual([r['reservation_id'] for r in own], ['0BMOWC'])
        self.assertIn('payment_methods', own[0])
        self.assertEqual(self.get('/reservations/00GMVN').status_code, 403)
        self.assertEqual(self.get('/reservations/not-a-reservation').status_code, 403)
        self.assertEqual(self.get('/reservations', 'viewer').status_code, 403)
        self.assertNotIn('payment_methods', self.get('/reservations/0BMOWC', 'operator').json())
        spoof = self.client.post('/requests', headers={**self.headers['other'], 'X-Role': 'operator', 'X-User-ID': 'owner'},
                                 json={'reservation_id': '0BMOWC'})
        self.assertEqual(spoof.status_code, 403)
        invalid = self.post('/requests', {'reservation_id': '0BMOWC', 'user_id': 'owner', 'role': 'operator'})
        self.assertEqual(invalid.status_code, 422)

    def test_search_missing_date_and_bound_input(self):
        r = self.post('/requests', {'reservation_id': '0BMOWC'}).json()
        path = '/requests/' + r['request_id'] + '/flights'
        before = self.core_state()
        missing = self.post(path, {})
        self.assertEqual(missing.status_code, 200)
        self.assertEqual(missing.json(), {'status': 'needs_info', 'missing': ['target_date'], 'items': []})
        found = self.post(path, {'target_date': '2024-05-16', 'cabin': 'economy', 'limit': 10})
        self.assertEqual(found.status_code, 200, found.text)
        items = found.json()['items']
        self.assertTrue(items)
        self.assertTrue(all((x['origin'], x['destination']) == ('MIA', 'LAX') for x in items))
        self.assertTrue(any(x['flight_number'] == 'HAT008' and x['price_cents'] == 18000 for x in items))
        self.assertEqual(self.post(path, {'target_date': '2024-13-01'}).status_code, 422)
        self.assertEqual(self.post(path, {'limit': 11}).status_code, 422)
        self.assertEqual(self.post(path, {'user_id': 'other'}).status_code, 422)
        self.assertEqual(before, self.core_state())

    def test_http_quote_owner_confirmation_operator_commit_and_receipt(self):
        before = self.core_state()
        r, quote = self.make_quote()
        self.assertEqual(before, self.core_state())
        proposal = quote['proposal']
        self.assertEqual((proposal['old_fare_cents'], proposal['new_fare_cents'], proposal['party_size'], proposal['delta_cents']),
                         (15900, 18000, 2, 4200))
        self.assertTrue(proposal['evidence'])
        path = '/quotes/' + quote['quote_id']
        body = {'digest': quote['digest']}
        self.assertEqual(self.post(path + '/confirm', body, 'operator').status_code, 403)
        self.assertEqual(self.post(path + '/confirm', body, 'other').status_code, 403)
        submission = {**body, 'idempotency_key': 'api-single-submit'}
        self.assertEqual(self.post(path + '/submit', submission, 'owner').status_code, 403)
        denied = self.post(path + '/submit', submission, 'operator')
        self.assertEqual((denied.status_code, denied.json()['detail']), (409, 'confirmation_required'))
        self.assertEqual(self.post(path + '/confirm', body).status_code, 200)
        self.assertEqual(before, self.core_state())
        self.assertEqual(self.get(path).json()['status'], 'consented')
        committed = self.post(path + '/submit', submission, 'operator')
        self.assertEqual(committed.status_code, 200, committed.text)
        receipt = committed.json()
        self.assertEqual((receipt['status'], receipt['signed_delta_cents']), ('committed', 4200))
        repeat = self.post(path + '/submit', submission, 'operator')
        self.assertEqual(repeat.status_code, 200)
        self.assertEqual(repeat.json()['receipt_id'], receipt['receipt_id'])
        self.assertTrue(repeat.json()['replayed'])
        self.assertEqual(self.get('/receipts/' + receipt['receipt_id']).json()['receipt_id'], receipt['receipt_id'])
        self.assertEqual(self.get(path + '/receipt').json()['status'], 'committed')
        self.assertEqual(self.get(path + '/receipt', 'other').status_code, 403)
        request = self.get('/requests/' + r['request_id']).json()
        self.assertEqual(request['state'], 'closed')
        final = self.get('/reservations/0BMOWC').json()
        card = next(m for m in final['payment_methods'] if m['id'] == 'gift_card_1617909')
        self.assertEqual(card['balance_cents'], 23000)

    def test_new_revision_invalidates_old_quote_and_strict_types(self):
        r, quote = self.make_quote()
        path = '/requests/' + r['request_id'] + '/supplements'
        invalid = self.post(path, {'revision': '1', 'text': 'later'})
        self.assertEqual(invalid.status_code, 422)
        changed = self.post(path, {'revision': 1, 'text': '请重新核对目标条件'})
        self.assertEqual(changed.json()['revision'], 2)
        confirmation = self.post('/quotes/' + quote['quote_id'] + '/confirm', {'digest': quote['digest']})
        self.assertEqual((confirmation.status_code, confirmation.json()['detail']), (409, 'stale_quote'))
        self.assertEqual(self.get('/quotes/' + quote['quote_id'] + '/receipt').json()['receipt'], None)

    def test_expired_quote_and_response_loss_are_not_false_success(self):
        _, expired = self.make_quote()
        self.now += 301
        result = self.post('/quotes/' + expired['quote_id'] + '/confirm', {'digest': expired['digest']})
        self.assertEqual((result.status_code, result.json()['detail']), (409, 'quote_expired'))
        _, quote = self.make_quote()
        path = '/quotes/' + quote['quote_id']
        self.assertEqual(self.post(path + '/confirm', {'digest': quote['digest']}).status_code, 200)

        def lose_response(stage):
            if stage == 'after_commit':
                raise RuntimeError('private SQL and secret configuration must not appear')

        self.service.fault_hook = lose_response
        lost = self.post(path + '/submit', {'digest': quote['digest'], 'idempotency_key': 'lost-response'}, 'operator')
        self.assertEqual(lost.status_code, 500)
        self.assertEqual(lost.json(), {'detail': 'operation_outcome_unavailable'})
        self.assertNotIn('secret', lost.text)
        recorded = self.get(path + '/receipt', 'operator')
        self.assertEqual(recorded.status_code, 200)
        self.assertEqual(recorded.json()['status'], 'committed')
        self.assertTrue(recorded.json()['receipt']['receipt_id'])

    def test_independent_static_assets_and_safe_validation_errors(self):
        page = self.client.get('/')
        self.assertEqual(page.status_code, 200)
        self.assertIn('客票变更工作台', page.text)
        self.assertIn("frame-ancestors 'none'", page.headers['content-security-policy'])
        self.assertEqual(page.headers['cache-control'], 'no-store')
        self.assertEqual(len(page.headers['x-airline-http-id']), 32)
        script = self.client.get('/assets/app.js')
        self.assertEqual(script.status_code, 200)
        self.assertNotIn('localStorage', script.text)
        self.assertNotIn('innerHTML', script.text)
        invalid = self.post('/requests', {'reservation_id': '0BMOWC', 'secret': 'do-not-reflect-this-value'})
        self.assertEqual(invalid.status_code, 422)
        self.assertNotIn('do-not-reflect-this-value', invalid.text)
        self.assertEqual(self.get('/policy').json()['items'][0]['policy_version'], 'tau-airline-c06b07dd7c4d-10dc05254215')


if __name__ == '__main__':
    unittest.main()
