"""A2 host/HTTP tests with actual pinned graph and explicit local responses.

Uses temporary source-shaped business facts, never review-only expected labels.
No model API/provider, network port or existing demo state is used.
"""
from copy import deepcopy
import hashlib
from importlib.util import find_spec
import json
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from fastapi.testclient import TestClient
from support_workbench.airline.agent_runtime import AgentController, FeedbackFixture, validate_action
from support_workbench.airline.agent_store import AgentStore
from support_workbench.airline.api import create_app
from support_workbench.airline.contracts import Actor, AirlineError
from support_workbench.airline.repository import SQLiteRepository
from support_workbench.airline.service import AirlineService


@unittest.skipUnless(find_spec('langchain') is not None, 'A2 isolated framework environment required')
class AirlineAgentRuntime(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        data = json.loads((ROOT / 'reference/data-first-audit-20261114/tau/data/tau2/domains/airline/db.json').read_text())
        reservations = {key: deepcopy(data['reservations'][key]) for key in ('0BMOWC', '00GMVN')}
        owners = {row['user_id'] for row in reservations.values()}
        cls.snapshot = {'users': {key: deepcopy(data['users'][key]) for key in owners},
                        'reservations': reservations,
                        'flights': {key: deepcopy(data['flights'][key]) for key in ('HAT250', 'HAT008', 'HAT204')}}
        cls.policy = (ROOT / 'reference/data-first-audit-20261114/tau/data/tau2/domains/airline/policy.md').read_text()
        cls.members = {'owner': {'role': 'traveler', 'owner_id': reservations['0BMOWC']['user_id']},
                       'other': {'role': 'traveler', 'owner_id': reservations['00GMVN']['user_id']},
                       'operator': {'role': 'operator', 'owner_id': None},
                       'viewer': {'role': 'viewer', 'owner_id': None}}

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = [1800000000.0]
        self.repo = SQLiteRepository(Path(self.temp.name) / 'business.sqlite3')
        self.service = AirlineService(self.repo, clock=lambda: self.now[0])
        self.service.seed_snapshot(deepcopy(self.snapshot), self.policy, self.members)
        self.store = AgentStore(Path(self.temp.name) / 'agent.sqlite3', clock=lambda: self.now[0])
        self.controllers = []
        self.addCleanup(self.close_controllers)
        self.owner = Actor('owner')
        self.intent = '改到 2024-05-16，HAT008，economy，gift_card_1617909'

    def close_controllers(self):
        for controller in self.controllers:
            controller.close(wait=True)

    def controller(self, factory=FeedbackFixture):
        controller = AgentController(self.service, self.store, model_factory=factory)
        self.controllers.append(controller)
        return controller

    def request(self, text=None):
        return self.service.create_request(self.owner, '0BMOWC', self.intent if text is None else text)

    def wait(self, controller, run_id, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            run = controller.get(self.owner, run_id)
            if run['state'] != 'running':
                return run
            time.sleep(.01)
        self.fail('local fixture run did not finish')

    def effects(self):
        with self.repo.transaction(self.service.workspace) as tx:
            return {kind: tx.list(kind) for kind in ('reservation', 'profile', 'flight', 'ledger', 'receipt')}

    def test_real_graph_prepares_observed_quote_without_booking_effect(self):
        observed = []
        fixture = FeedbackFixture()
        def model(messages, definitions):
            observed.append(deepcopy(messages))
            return fixture(messages, definitions)
        controller, request = self.controller(lambda: model), self.request()
        before = self.effects()
        started = controller.start(self.owner, request['request_id'], 1, 'first')
        run = self.wait(controller, started['run_id'])
        self.assertEqual(run['state'], 'proposal_ready')
        self.assertEqual(run['counters'], {'models': 4, 'tools': 3, 'total_models': 4, 'total_tools': 3})
        self.assertEqual([len([m for m in messages if m['role'] == 'tool']) for messages in observed], [0, 1, 2, 3])
        quote = self.service.get_quote(self.owner, run['action']['quote_id'])
        self.assertEqual(quote['proposal']['delta_cents'], 4200)
        self.assertEqual(before, self.effects())
        self.assertEqual([d['kind'] for d in run['dispatches']], ['model', 'tool', 'model', 'tool', 'model', 'tool', 'model'])
        replay = controller.start(self.owner, request['request_id'], 1, 'first')
        self.assertEqual(replay['run_id'], run['run_id'])
        self.assertFalse(replay['created'])
        self.assertEqual(len(observed), 4)
        reopened = AgentStore(self.store.path, clock=lambda: self.now[0])
        persisted = reopened.get(self.service.workspace, 'owner', run['run_id'])
        self.assertEqual(persisted['action'], run['action'])

    def test_needs_info_new_revision_resumes_as_new_run_with_same_request_totals(self):
        controller, request = self.controller(), self.request('请换一天')
        first = controller.start(self.owner, request['request_id'], 1, 'ask-date')
        first = self.wait(controller, first['run_id'])
        self.assertEqual(first['state'], 'needs_info')
        self.assertIn('日期', first['action']['message'])
        self.assertEqual(first['counters']['models'], 3)
        self.assertEqual(first['counters']['tools'], 2)
        self.service.supplement(self.owner, request['request_id'], 1, self.intent)
        second = controller.start(self.owner, request['request_id'], 2, 'with-date')
        second = self.wait(controller, second['run_id'])
        self.assertEqual(second['state'], 'proposal_ready')
        self.assertEqual((second['counters']['total_models'], second['counters']['total_tools']), (7, 5))
        old = controller.get(self.owner, first['run_id'])
        self.assertTrue(old['stale'])
        self.assertIsNone(old['action'])
        self.assertEqual(old['transcript'], [])
        self.assertEqual(controller.current(self.owner, request['request_id'])['run']['run_id'], second['run_id'])

    def test_model_run_and_request_limits_stop_actual_graph_without_hidden_retries(self):
        calls = []
        def repeat(messages, definitions):
            calls.append(1)
            return {'type': 'tool', 'name': 'read_reservation', 'arguments': {}}
        controller, request = self.controller(lambda: repeat), self.request()
        for number in range(3):
            run = controller.start(self.owner, request['request_id'], 1, 'loop-' + str(number))
            run = self.wait(controller, run['run_id'])
            self.assertEqual(run['state'], 'limit')
            self.assertEqual((run['counters']['models'], run['counters']['tools']), (4, 4))
        run = controller.start(self.owner, request['request_id'], 1, 'request-limit')
        run = self.wait(controller, run['run_id'])
        self.assertEqual(run['state'], 'limit')
        self.assertEqual(run['counters']['total_models'], 12)
        self.assertEqual(run['counters']['models'], 0)
        self.assertEqual(len(calls), 12)

    def test_cancel_fences_late_model_and_no_second_tool_or_delivery_occurs(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def blocked(messages, definitions):
            entered.set()
            release.wait(5)
            return {'type': 'answer', 'message': 'late response'}
        controller, request = self.controller(lambda: blocked), self.request()
        run = controller.start(self.owner, request['request_id'], 1, 'cancel')
        self.assertTrue(entered.wait(5))
        self.assertEqual(controller.cancel(self.owner, run['run_id'])['state'], 'cancelled')
        release.set()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not controller.get(self.owner, run['run_id'])['dispatches'][0].get('discarded_at'):
            time.sleep(.01)
        current = controller.get(self.owner, run['run_id'])
        self.assertEqual(current['state'], 'cancelled')
        self.assertIsNone(current['action'])
        self.assertEqual(current['counters']['models'], 1)
        self.assertEqual(current['counters']['tools'], 0)
        self.assertIsNotNone(current['dispatches'][0].get('discarded_at'))

    def test_unknown_model_failure_is_persisted_and_same_key_never_redispatches(self):
        calls = []
        def lost(messages, definitions):
            calls.append(1)
            raise OSError('provider-secret-must-not-be-persisted')
        controller, request = self.controller(lambda: lost), self.request()
        run = controller.start(self.owner, request['request_id'], 1, 'lost')
        run = self.wait(controller, run['run_id'])
        self.assertEqual(run['state'], 'unknown')
        self.assertEqual(run['dispatches'][0]['state'], 'reserved_unknown')
        self.assertNotIn('provider-secret', json.dumps(run))
        self.assertEqual(controller.start(self.owner, request['request_id'], 1, 'lost')['run_id'], run['run_id'])
        self.assertEqual(len(calls), 1)
        self.store.recover(self.service.workspace)
        self.assertEqual(len(calls), 1)

    def test_lost_quote_response_stops_graph_and_preserves_queryable_proposal(self):
        original = self.service.quote_change
        calls = []
        def lost(*args, **kwargs):
            calls.append(1)
            original(*args, **kwargs)
            raise OSError('lost-after-quote-write')
        self.service.quote_change = lost
        controller, request = self.controller(), self.request()
        before = self.effects()
        run = controller.start(self.owner, request['request_id'], 1, 'lost-quote')
        run = self.wait(controller, run['run_id'])
        self.assertEqual(run['state'], 'unknown')
        self.assertEqual(len(calls), 1)
        self.assertEqual(run['counters']['models'], 3)
        persisted = self.service.get_request(self.owner, request['request_id'])
        self.assertIsNotNone(persisted['quote_id'])
        self.assertEqual(before, self.effects())

    def test_unobserved_or_illegal_model_actions_do_not_become_host_delivery(self):
        cases = [
            {'type': 'proposal', 'message': 'fabricated quote', 'quote_id': 'f' * 32},
            {'type': 'tool', 'name': 'submit', 'arguments': {}},
            {'type': 'tool', 'name': 'read_reservation', 'arguments': {}, 'message': 'also answer'},
            {'type': 'tools', 'calls': [{'name': 'read_reservation'}, {'name': 'quote_change'}]},
        ]
        for number, action in enumerate(cases):
            with self.subTest(number=number):
                request = self.request()
                controller = self.controller(lambda action=action: lambda messages, definitions: deepcopy(action))
                run = controller.start(self.owner, request['request_id'], 1, 'invalid-' + str(number))
                run = self.wait(controller, run['run_id'])
                self.assertEqual(run['state'], 'failed')
                self.assertIsNone(run['action'])
                self.assertEqual(run['counters']['models'], 1)
                self.assertEqual(run['counters']['tools'], 0)

    def test_deadline_expiring_during_call_suppresses_received_action(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def blocked(messages, definitions):
            entered.set()
            release.wait(5)
            return {'type': 'answer', 'message': 'late'}
        controller, request = self.controller(lambda: blocked), self.request()
        run = controller.start(self.owner, request['request_id'], 1, 'deadline')
        self.assertTrue(entered.wait(5))
        self.now[0] += 60
        expired = controller.get(self.owner, run['run_id'])
        self.assertEqual(expired['state'], 'unknown')
        release.set()
        self.assertIsNone(expired['action'])
        self.assertEqual(expired['counters']['models'], 1)

    def test_new_business_revision_during_model_call_discards_old_answer(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def blocked(messages, definitions):
            entered.set()
            release.wait(5)
            return {'type': 'answer', 'message': 'old revision'}
        controller, request = self.controller(lambda: blocked), self.request()
        run = controller.start(self.owner, request['request_id'], 1, 'old')
        self.assertTrue(entered.wait(5))
        self.service.supplement(self.owner, request['request_id'], 1, self.intent)
        release.set()
        current = self.wait(controller, run['run_id'])
        self.assertEqual(current['state'], 'cancelled')
        self.assertTrue(current['stale'])
        self.assertIsNone(current['action'])
        self.assertEqual(current['counters']['models'], 1)

    def test_local_concurrency_is_bounded_and_close_fences_active_runs(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def blocked(messages, definitions):
            entered.set()
            release.wait(5)
            return {'type': 'answer', 'message': 'late'}
        controller = self.controller(lambda: blocked)
        active = []
        for i in range(2):
            request = self.request()
            active.append(controller.start(self.owner, request['request_id'], 1, 'slot-' + str(i)))
        self.assertTrue(entered.wait(5))
        request = self.request()
        with self.assertRaises(AirlineError) as caught:
            controller.start(self.owner, request['request_id'], 1, 'no-slot')
        self.assertEqual(caught.exception.code, 'agent_busy')
        self.assertIsNone(controller.current(self.owner, request['request_id'])['run'])
        controller.close()
        release.set()
        for run in active:
            self.assertEqual(controller.get(self.owner, run['run_id'])['state'], 'cancelled')

    def test_http_scope_strict_inputs_restore_and_cancel_are_host_owned(self):
        controller = self.controller()
        tokens = {name: secrets.token_urlsafe(24) for name in self.members}
        headers = {name: {'Authorization': 'Bearer ' + token} for name, token in tokens.items()}
        client = TestClient(create_app(self.service, {hashlib.sha256(t.encode()).hexdigest(): name for name, t in tokens.items()}, agent=controller))
        self.addCleanup(client.close)
        self.assertEqual(client.get('/agent-capabilities').json()['mode'], 'fixture')
        request = self.request()
        path = '/requests/' + request['request_id'] + '/agent-runs'
        for role in ('other', 'operator', 'viewer'):
            self.assertEqual(client.post(path, headers=headers[role], json={'revision': 1, 'start_key': 'denied'}).status_code, 403)
        self.assertEqual(client.post(path, json={'revision': 1, 'start_key': 'denied'}).status_code, 401)
        self.assertEqual(client.post(path, headers=headers['owner'], json={'revision': 1, 'start_key': 'invalid', 'role': 'operator'}).status_code, 422)
        run = client.post(path, headers=headers['owner'], json={'revision': 1, 'start_key': 'http'}).json()
        done = self.wait(controller, run['run_id'])
        self.assertEqual(done['state'], 'proposal_ready')
        self.assertEqual(client.get('/agent-runs/' + run['run_id'], headers=headers['other']).status_code, 403)
        restored = client.get(path + '/current', headers=headers['owner']).json()['run']
        self.assertEqual(restored['run_id'], run['run_id'])
        for _ in range(2):
            restored = client.get('/agent-runs/' + run['run_id'], headers=headers['owner']).json()
            self.assertEqual(restored['counters']['models'], 4)
        self.assertEqual(client.post('/agent-runs/' + run['run_id'] + '/cancel', headers=headers['owner'], json={'role': 'operator'}).status_code, 422)

    def test_a1_default_app_has_no_start_endpoint_or_framework_requirement(self):
        token = secrets.token_urlsafe(24)
        client = TestClient(create_app(self.service, {hashlib.sha256(token.encode()).hexdigest(): 'owner'}))
        self.addCleanup(client.close)
        self.assertFalse(client.get('/agent-capabilities').json()['enabled'])
        self.assertEqual(client.post('/requests/any/agent-runs', headers={'Authorization': 'Bearer ' + token}, json={'revision': 1, 'start_key': 'no'}).status_code, 404)

    def test_cancel_old_terminal_run_cannot_redisclose_stale_output(self):
        controller, request = self.controller(), self.request()
        run = controller.start(self.owner, request['request_id'], 1, 'old-terminal')
        run = self.wait(controller, run['run_id'])
        self.assertIsNotNone(run['action'])
        self.service.supplement(self.owner, request['request_id'], 1, 'new conditions')
        cancelled = controller.cancel(self.owner, run['run_id'])
        self.assertIsNone(cancelled['action'])
        self.assertEqual(cancelled['transcript'], [])
        self.assertTrue(cancelled['stale'])

    def test_current_rechecks_revision_after_ledger_read(self):
        controller, request = self.controller(), self.request()
        run = controller.start(self.owner, request['request_id'], 1, 'current-revision')
        self.wait(controller, run['run_id'])
        original = self.store.current
        def revise_after_read(*args):
            result = original(*args)
            self.service.supplement(self.owner, request['request_id'], 1, 'new revision during read')
            return result
        self.store.current = revise_after_read
        result = controller.current(self.owner, request['request_id'])['run']
        self.assertTrue(result['stale'])
        self.assertIsNone(result['action'])
        self.assertEqual(result['transcript'], [])

    def test_current_rechecks_membership_after_ledger_read(self):
        controller, request = self.controller(), self.request()
        run = controller.start(self.owner, request['request_id'], 1, 'current-revoke')
        self.wait(controller, run['run_id'])
        original = self.store.current
        def revoke_after_read(*args):
            result = original(*args)
            with self.repo.transaction(self.service.workspace, write=True) as tx:
                tx.put_member('owner', 'traveler', self.members['owner']['owner_id'], active=False)
            return result
        self.store.current = revoke_after_read
        with self.assertRaises(AirlineError) as caught:
            controller.current(self.owner, request['request_id'])
        self.assertEqual(caught.exception.code, 'access_denied')

    def test_idempotent_start_rechecks_membership_after_stored_result_lookup(self):
        controller, request = self.controller(), self.request()
        run = controller.start(self.owner, request['request_id'], 1, 'start-revoke')
        self.wait(controller, run['run_id'])
        original = self.store.lookup_start
        def revoke_after_read(*args):
            result = original(*args)
            with self.repo.transaction(self.service.workspace, write=True) as tx:
                tx.put_member('owner', 'traveler', self.members['owner']['owner_id'], active=False)
            return result
        self.store.lookup_start = revoke_after_read
        with self.assertRaises(AirlineError) as caught:
            controller.start(self.owner, request['request_id'], 1, 'start-revoke')
        self.assertEqual(caught.exception.code, 'access_denied')

    def test_existing_start_key_remains_queryable_when_both_slots_are_busy(self):
        controller, request = self.controller(), self.request()
        saved = controller.start(self.owner, request['request_id'], 1, 'saved')
        saved = self.wait(controller, saved['run_id'])
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def blocked(messages, definitions):
            entered.set()
            release.wait(5)
            return {'type': 'answer', 'message': 'late'}
        controller._model_factory = lambda: blocked
        for i in range(2):
            other_request = self.request()
            controller.start(self.owner, other_request['request_id'], 1, 'busy-' + str(i))
        self.assertTrue(entered.wait(5))
        same = controller.start(self.owner, request['request_id'], 1, 'saved')
        self.assertEqual(same['run_id'], saved['run_id'])
        self.assertFalse(same['created'])
        self.assertEqual(same['counters'], saved['counters'])
        release.set()


if __name__ == '__main__':
    unittest.main()
