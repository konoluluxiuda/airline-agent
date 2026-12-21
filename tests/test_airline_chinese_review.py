"""Chinese host boundaries: temporary SQLite and local fixture only."""

from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import time
import unittest

import test_airline_agent_runtime as fixtures

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

from airline_chinese_web import ChineseAgentStore, ChineseBusinessController, ChineseBusinessService
from support_workbench.airline.candidate_policy import CandidatePolicyIndex
from support_workbench.airline.contracts import Actor, AirlineError
from support_workbench.airline.repository import SQLiteRepository


class ChineseHostReview(unittest.TestCase):
    intent = '请改签至2024年5月16日的HAT008航班，经济舱，用礼品卡gift_card_1617909支付。'

    @classmethod
    def setUpClass(cls):
        fixtures.AirlineAgentRuntime.setUpClass()
        cls.index = CandidatePolicyIndex.load(profile='bilingual_glossary_v0')

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name)
        self.service = ChineseBusinessService(SQLiteRepository(path / 'booking.sqlite3'), 'review', '2024-05-30')
        fixture = fixtures.AirlineAgentRuntime
        self.service.seed_snapshot(deepcopy(fixture.snapshot), fixture.policy, fixture.members)
        self.store = ChineseAgentStore(path / 'agent.sqlite3')
        self.controller = ChineseBusinessController(self.service, self.store, self.index)
        self.addCleanup(self.controller.close, wait=True)
        self.owner = Actor('owner')
        self.request = self.service.create_request(self.owner, '0BMOWC', self.intent)
        self.request_id = self.request['request_id']

    def finished(self, revision, key):
        result = self.controller.start(self.owner, self.request_id, revision, key)
        end = time.monotonic() + 5
        while result['state'] == 'running' and time.monotonic() < end:
            time.sleep(.02)
            result = self.controller.get(self.owner, result['run_id'])
        self.assertNotEqual(result['state'], 'running')
        return result

    def test_duplicate_start_and_preparation_stop_are_fenced_by_persisted_budget(self):
        for revision in range(1, 4):
            result = self.finished(revision, f'turn-{revision}')
            self.assertEqual(result['state'], 'proposal_ready')
            duplicate = self.finished(revision, f'another-tab-{revision}')
            self.assertEqual(duplicate['run_id'], result['run_id'])
            self.assertEqual(duplicate['counters']['total_models'], revision * 4)
            self.service.supplement(self.owner, self.request_id, revision, '保留原来指定的航班。')
        expected = {'run': None, 'request_budget': {'models': 12, 'tools': 12}}
        self.assertEqual(self.controller.current(self.owner, self.request_id), expected)
        with self.assertRaisesRegex(AirlineError, 'request_budget_exhausted'):
            self.controller.start(self.owner, self.request_id, 4, 'budget-exhausted')
        self.assertEqual(self.controller.current(self.owner, self.request_id), expected)
        with self.assertRaisesRegex(AirlineError, 'access_denied'):
            self.controller.current(Actor('other'), self.request_id)

    def test_expired_confirmed_quote_cannot_be_used_for_submission(self):
        self.service.clock = lambda: 1800000000
        quote = self.service.quote_change(self.owner, self.request_id, 1,
                                          'HAT008', '2024-05-16', 'economy', 'gift_card_1617909')
        self.service.confirm(self.owner, quote['quote_id'], quote['digest'])
        self.assertEqual(self.service.get_quote(Actor('operator'), quote['quote_id'])['status'], 'consented')
        self.service.clock = lambda: quote['expires_at']
        self.assertEqual(self.service.get_quote(Actor('operator'), quote['quote_id'])['status'], 'expired')
        with self.assertRaisesRegex(AirlineError, 'quote_expired'):
            self.service.submit(Actor('operator'), quote['quote_id'], quote['digest'], 'expiring-quote')

    def test_explicit_basic_target_never_becomes_regular_economy(self):
        self.service.supplement(self.owner, self.request_id, 1, '目标舱位是基础经济舱。')
        run = self.finished(2, 'basic-target')
        self.assertEqual(run['state'], 'needs_info')
        self.assertIn('基础经济舱不在可选目标舱位', run['action']['message'])
        self.assertEqual([m['name'] for m in run['transcript'] if m['role'] == 'tool'], ['read_reservation'])
        self.assertIsNone(self.service.get_request(self.owner, self.request_id)['quote_id'])

    def test_preview_is_read_only_and_checks_live_seats_and_owner(self):
        preview = self.service.preview_change
        self.assertEqual(preview(self.owner, '0BMOWC', '2024-05-16'),
                         {'status': 'needs_info', 'missing': ['flight_number']})
        quote = self.service.quote_change(self.owner, self.request_id, 1, 'HAT008', '2024-05-16',
                                          'economy', 'gift_card_1617909')
        original_request = self.service.get_request(self.owner, self.request_id)
        original_budget = self.controller.current(self.owner, self.request_id)
        result = preview(self.owner, '0BMOWC', '2024-05-16', request_id=self.request_id)
        self.assertEqual((result['flight_number'], result['delta_cents'], result['available_seats']), ('HAT008', 4200, 19))
        self.assertEqual(self.service.get_request(self.owner, self.request_id), original_request)
        self.assertEqual(self.controller.current(self.owner, self.request_id), original_budget)
        self.assertEqual(self.service.get_quote(self.owner, quote['quote_id']), quote)
        with self.assertRaisesRegex(AirlineError, 'access_denied'):
            preview(Actor('other'), '0BMOWC', '2024-05-16', 'HAT008')
        with self.service.repository.transaction(self.service.workspace, write=True) as tx:
            target = tx.get('flight', 'HAT008@2024-05-16')
            target['data']['available_seats']['economy'] = 1
            tx.update('flight', target['id'], target['data'], target['version'])
        with self.assertRaisesRegex(AirlineError, 'insufficient_seats'):
            preview(self.owner, '0BMOWC', '2024-05-16', request_id=self.request_id)
