"""JSON protocol lifecycle fencing with the real graph and offline HTTP only.

Both ledgers and business records are disposable SQLite fixtures. The sole
transport is MockTransport with a fake key; no existing runtime is opened.
Late responses deliberately request a valid quote, so losing the fence would
reach a write-capable host tool rather than merely produce an old answer.
"""
from importlib.util import find_spec
import json
from pathlib import Path
import sys
import threading
import unittest

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'tests'))
import test_airline_deepseek_runtime as a5_fixture
from support_workbench.airline.contracts import AirlineError
from support_workbench.airline.provider_store import DEFAULT_RESERVATION_MICROUSD


def json_reply(action, number):
    response = a5_fixture.reply({'type': 'needs_info', 'message': 'offline placeholder'}, number).json()
    response['choices'][0]['message']['content'] = json.dumps(action)
    return httpx.Response(200, json=response)


@unittest.skipUnless(find_spec('langchain') is not None, 'A2 isolated framework environment required')
class AirlineDeepSeekJsonFencing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        a5_fixture.AirlineDeepSeekRuntime.setUpClass.__func__(cls)

    setUp = a5_fixture.AirlineDeepSeekRuntime.setUp
    close_controllers = a5_fixture.AirlineDeepSeekRuntime.close_controllers
    request = a5_fixture.AirlineDeepSeekRuntime.request
    wait = a5_fixture.AirlineDeepSeekRuntime.wait
    effects = a5_fixture.AirlineDeepSeekRuntime.effects
    controller = a5_fixture.AirlineDeepSeekRuntime.controller

    def quote_rows(self):
        with self.repo.transaction(self.service.workspace) as tx:
            return {kind: tx.list(kind) for kind in ('quote', 'confirmation')}

    def late_quote_action(self):
        return {'type': 'tool', 'name': 'quote_change', 'arguments': {
            'target_flight_number': 'HAT008', 'target_date': '2024-05-16',
            'cabin': 'economy', 'payment_id': 'gift_card_1617909'}}

    def assert_fresh_json_wire(self, body):
        self.assertNotIn('tools', body)
        self.assertNotIn('tool_choice', body)
        self.assertFalse(any(item['role'] in {'assistant', 'tool'} or 'tool_calls' in item
                             for item in body['messages']))
        self.assertTrue(any(item.get('content', '').startswith('HOST PREPARATION DATA')
                            for item in body['messages']))
        self.assertFalse(any(item.get('content', '').startswith('HOST TOOL FEEDBACK DATA')
                             for item in body['messages']))

    def assert_settled_once(self, run):
        self.assertEqual(len(run['provider_usage']), 1)
        usage = run['provider_usage'][0]
        self.assertEqual(usage['state'], 'settled')
        self.assertGreater(usage['charged_microusd'], 0)
        self.assertLess(usage['charged_microusd'], DEFAULT_RESERVATION_MICROUSD)

    def test_cancel_discards_late_json_quote_action_but_settles_received_usage(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        calls = []

        def blocked(request):
            body = json.loads(request.content)
            calls.append(body)
            self.assert_fresh_json_wire(body)
            entered.set()
            self.assertTrue(release.wait(5), 'offline response release timed out')
            return json_reply(self.late_quote_action(), len(calls))

        controller = self.controller(blocked, protocol='single_action_json')
        request = self.request()
        before, quotes_before = self.effects(), self.quote_rows()
        started = controller.start(self.owner, request['request_id'], 1, 'json-cancel')
        self.assertTrue(entered.wait(5))
        with controller._lock:
            execution = controller._futures[started['run_id']]
        stopped = controller.cancel(self.owner, started['run_id'])
        self.assertEqual(stopped['state'], 'cancelled')
        self.assertIsNone(stopped['action'])
        release.set()
        execution.result(timeout=8)

        saved = controller.get(self.owner, started['run_id'])
        self.assertEqual(saved['state'], 'cancelled')
        self.assertIsNone(saved['action'])
        self.assertIn(saved['transcript'], (None, []))
        self.assertEqual(saved['counters'], {'models': 1, 'tools': 1,
                                            'total_models': 1, 'total_tools': 1})
        self.assert_settled_once(saved)
        model_dispatch = [row for row in saved['dispatches'] if row['kind'] == 'model']
        self.assertEqual(len(model_dispatch), 1)
        self.assertIsNotNone(model_dispatch[0]['discarded_at'])
        self.assertEqual(model_dispatch[0]['discard_reason'], 'cancelled')
        self.assertEqual(self.budget.summary()['attempts_reserved'], 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.effects(), before)
        self.assertEqual(self.quote_rows(), quotes_before)
        self.assertIsNone(self.service.get_request(self.owner, request['request_id'])['quote_id'])
        replay = controller.start(self.owner, request['request_id'], 1, 'json-cancel')
        self.assertEqual(replay['run_id'], started['run_id'])
        self.assertEqual(replay['state'], 'cancelled')
        self.assertEqual(len(calls), 1)

    def test_new_revision_starts_fresh_json_run_while_old_response_cannot_deliver(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        calls = []
        supplement = 'revision-two-only-marker: please use the newly supplied date.'
        new_message = '已读取补充需求；尚未报价或办理。'

        def handler(request):
            body = json.loads(request.content)
            calls.append(body)
            self.assert_fresh_json_wire(body)
            user_text = '\n'.join(item['content'] for item in body['messages'] if item['role'] == 'user')
            if supplement in user_text:
                self.assertEqual(user_text.count(supplement), 1)
                return json_reply({'type': 'answer', 'message': new_message}, len(calls))
            entered.set()
            self.assertTrue(release.wait(5), 'offline response release timed out')
            return json_reply(self.late_quote_action(), len(calls))

        controller = self.controller(handler, protocol='single_action_json')
        request = self.request()
        before, quotes_before = self.effects(), self.quote_rows()
        old = controller.start(self.owner, request['request_id'], 1, 'json-old-revision')
        self.assertTrue(entered.wait(5))
        with controller._lock:
            old_execution = controller._futures[old['run_id']]
        revised = self.service.supplement(self.owner, request['request_id'], 1, supplement)
        self.assertEqual(revised['revision'], 2)
        new = controller.start(self.owner, request['request_id'], 2, 'json-new-revision')
        new = self.wait(controller, new['run_id'])
        self.assertNotEqual(new['run_id'], old['run_id'])
        self.assertEqual(new['state'], 'completed')
        self.assertEqual(new['action'], {'type': 'answer', 'message': new_message})
        self.assertEqual(new['counters'], {'models': 1, 'tools': 1,
                                          'total_models': 2, 'total_tools': 2})
        self.assert_settled_once(new)
        # A new execution is usable even while the old physical request is
        # outstanding, but it never inherits that adapter's wire history.
        release.set()
        old_execution.result(timeout=8)

        old_saved = controller.get(self.owner, old['run_id'])
        self.assertEqual(old_saved['state'], 'cancelled')
        self.assertTrue(old_saved['stale'])
        self.assertIsNone(old_saved['action'])
        self.assertEqual(old_saved['transcript'], [])
        self.assertEqual(old_saved['counters']['tools'], 1)
        self.assert_settled_once(old_saved)
        cancelled_old = controller.cancel(self.owner, old['run_id'])
        self.assertTrue(cancelled_old['stale'])
        self.assertIsNone(cancelled_old['action'])
        self.assertEqual(cancelled_old['transcript'], [])
        self.assertEqual(controller.current(self.owner, request['request_id'])['run']['run_id'], new['run_id'])
        self.assertEqual(self.budget.summary()['attempts_reserved'], 2)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.effects(), before)
        self.assertEqual(self.quote_rows(), quotes_before)
        current_request = self.service.get_request(self.owner, request['request_id'])
        self.assertEqual(current_request['revision'], 2)
        self.assertIsNone(current_request['quote_id'])
        self.assertEqual(current_request['state'], 'open')
        replay = controller.start(self.owner, request['request_id'], 2, 'json-new-revision')
        self.assertEqual(replay['run_id'], new['run_id'])
        self.assertEqual(replay['state'], 'completed')
        with self.assertRaises(AirlineError) as raised:
            controller.start(self.owner, request['request_id'], 1, 'json-old-revision')
        self.assertEqual(raised.exception.code, 'stale_revision')
        self.assertEqual(len(calls), 2)


if __name__ == '__main__':
    unittest.main()
