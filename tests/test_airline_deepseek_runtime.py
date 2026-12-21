"""Actual graph + single-attempt HTTP mock + two durable host ledgers.

Every request uses MockTransport and disposable source-shaped state. No user
credential, external request, existing demo, or model-quality label is used.
"""
from copy import deepcopy
import json
from pathlib import Path
import sys
import threading
import time
import unittest

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
import test_airline_agent_runtime as a2_fixture
from support_workbench.airline.contracts import AirlineError
from support_workbench.airline.deepseek_provider import DeepSeekAdapter
from support_workbench.airline.deepseek_runtime import DeepSeekController
from support_workbench.airline.policy_index import PolicyIndex
from support_workbench.airline.provider_store import ProviderBudgetStore, ProviderBudgetError, DEFAULT_RESERVATION_MICROUSD


def reply(action, number=0):
    if action['type'] == 'tool':
        message = {'role': 'assistant', 'content': None, 'tool_calls': [{
            'id': 'native-' + str(number), 'type': 'function', 'function': {
                'name': action['name'], 'arguments': json.dumps(action['arguments'])}}]}
        finish = 'tool_calls'
    else:
        message, finish = {'role': 'assistant', 'content': json.dumps(action)}, 'stop'
    return httpx.Response(200, json={
        'object': 'chat.completion', 'id': 'mock-response-' + str(number), 'model': 'deepseek-flash',
        'choices': [{'index': 0, 'message': message, 'finish_reason': finish}],
        'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120,
                  'prompt_cache_hit_tokens': 10, 'prompt_cache_miss_tokens': 90}})


class AirlineDeepSeekRuntime(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        a2_fixture.AirlineAgentRuntime.setUpClass.__func__(cls)

    def setUp(self):
        a2_fixture.AirlineAgentRuntime.setUp(self)
        self.index = PolicyIndex.load()
        self.intent = 'Change flight 2024-05-16 HAT008 economy gift_card_1617909'
        self.budget = ProviderBudgetStore(Path(self.temp.name) / 'provider.sqlite3', workspace=self.service.workspace)

    def close_controllers(self):
        a2_fixture.AirlineAgentRuntime.close_controllers(self)

    def request(self, text=None):
        return a2_fixture.AirlineAgentRuntime.request(self, text)

    def wait(self, controller, run_id):
        return a2_fixture.AirlineAgentRuntime.wait(self, controller, run_id)

    def effects(self):
        return a2_fixture.AirlineAgentRuntime.effects(self)

    def controller(self, handler=None, *, live=True, budget=None, protocol='native'):
        options = {'live_enabled': live, 'policy_index': self.index, 'action_protocol': protocol}
        if handler is not None:
            options['adapter_factory'] = lambda: DeepSeekAdapter(
                'fake-key-must-not-be-persisted', transport=httpx.MockTransport(handler), protocol=protocol)
        result = DeepSeekController(self.service, self.store, budget or self.budget, **options)
        self.controllers.append(result)
        return result

    def proposal_handler(self, calls):
        def handler(request):
            body = json.loads(request.content)
            calls.append(body)
            number = len(calls) - 1
            if number == 0:
                self.assertFalse(any(m['role'] in {'assistant', 'tool'} for m in body['messages']))
                self.assertTrue(any('HOST PREPARATION DATA' in m.get('content', '') for m in body['messages']))
                action = {'type': 'tool', 'name': 'search_policy', 'arguments': {'query': 'modify flight', 'limit': 3}}
            elif number == 1:
                self.assertEqual(body['messages'][-1]['tool_call_id'], 'native-0')
                self.assertTrue(json.loads(body['messages'][-1]['content'])['data']['parents'])
                action = {'type': 'tool', 'name': 'search_flights', 'arguments': {'target_date': '2024-05-16', 'cabin': 'economy', 'limit': 10}}
            elif number == 2:
                self.assertEqual(body['messages'][-1]['tool_call_id'], 'native-1')
                action = {'type': 'tool', 'name': 'quote_change', 'arguments': {
                    'target_flight_number': 'HAT008', 'target_date': '2024-05-16',
                    'cabin': 'economy', 'payment_id': 'gift_card_1617909'}}
            else:
                self.assertEqual(number, 3)
                self.assertEqual(body['messages'][-1]['tool_call_id'], 'native-2')
                quote = json.loads(body['messages'][-1]['content'])['data']
                action = {'type': 'proposal', 'message': '方案等待旅客核对与确认，尚未办理。', 'quote_id': quote['quote_id']}
            return reply(action, number)
        return handler

    def test_prepared_mode_refuses_start_without_run_preparation_or_provider_reservation(self):
        controller, request = self.controller(live=False), self.request()
        self.assertEqual(controller.capabilities()['mode'], 'deepseek')
        self.assertFalse(controller.capabilities()['live_calls_enabled'])
        with self.assertRaises(AirlineError) as raised:
            controller.start(self.owner, request['request_id'], 1, 'disabled')
        self.assertEqual(raised.exception.code, 'provider_live_disabled')
        self.assertIsNone(controller.current(self.owner, request['request_id'])['run'])
        self.assertEqual(self.budget.summary()['attempts_reserved'], 0)

    def test_actual_graph_native_http_history_budgets_and_source_evidence_without_booking(self):
        calls = []
        controller, request = self.controller(self.proposal_handler(calls)), self.request()
        before = self.effects()
        run = controller.start(self.owner, request['request_id'], 1, 'proposal')
        run = self.wait(controller, run['run_id'])
        self.assertEqual(run['state'], 'proposal_ready')
        self.assertEqual(run['counters'], {'models': 4, 'tools': 4, 'total_models': 4, 'total_tools': 4})
        self.assertEqual(len(calls), 4)

        self.assertEqual(len(run['provider_usage']), 4)
        self.assertTrue(all(row['state'] == 'settled' for row in run['provider_usage']))
        self.assertTrue(run['action']['host_policy_evidence']['parents'])
        self.assertTrue(all('not a local fixture' in m['content'] for m in calls[0]['messages']
                            if m['role'] == 'system' and m['content'].startswith('You prepare')))
        self.assertEqual(before, self.effects())
        self.assertNotIn('fake-key-must-not-be-persisted', json.dumps(run))
        stored = (Path(self.temp.name) / 'provider.sqlite3').read_bytes()
        self.assertNotIn(b'fake-key-must-not-be-persisted', stored)
        self.assertNotIn(b'HOST PREPARATION DATA', stored)
        self.assertEqual(controller.start(self.owner, request['request_id'], 1, 'proposal')['run_id'], run['run_id'])
        self.assertEqual(len(calls), 4)

    def test_single_action_json_actual_graph_uses_feedback_and_prepares_uncommitted_quote(self):
        calls = []
        def handler(request):
            body = json.loads(request.content)
            calls.append(body)
            self.assertNotIn('tools', body)
            self.assertNotIn('tool_choice', body)
            self.assertFalse(any(m['role'] == 'tool' or m.get('tool_calls') for m in body['messages']))
            prompt = ' '.join(m.get('content', '') for m in body['messages'] if m['role'] == 'system')
            self.assertIn('All responses use one JSON action', prompt)
            if len(calls) == 1:
                self.assertIn('HOST PREPARATION DATA', prompt)
                action = {'type': 'tool', 'name': 'search_policy', 'arguments': {'query': 'modify flight', 'limit': 3}}
            else:
                self.assertIn('HOST TOOL FEEDBACK DATA', body['messages'][-1]['content'])
                # Find the actual observed result. The adapter marks it as JSON
                # system data, never a provider-generated native tool message.
                content = body['messages'][-1]['content']
                data = json.loads(content[content.index('{'):])
                feedback = data['result']
                if len(calls) == 2:
                    self.assertTrue(feedback['data']['parents'])
                    action = {'type': 'tool', 'name': 'search_flights', 'arguments': {'target_date': '2024-05-16', 'cabin': 'economy', 'limit': 10}}
                elif len(calls) == 3:
                    self.assertTrue(feedback['data'])
                    action = {'type': 'tool', 'name': 'quote_change', 'arguments': {
                        'target_flight_number': 'HAT008', 'target_date': '2024-05-16',
                        'cabin': 'economy', 'payment_id': 'gift_card_1617909'}}
                else:
                    self.assertEqual(len(calls), 4)
                    action = {'type': 'proposal', 'message': '请核对，尚未办理。', 'quote_id': feedback['data']['quote_id']}
            response = reply({'type': 'needs_info', 'message': 'placeholder'}, len(calls)).json()
            response['choices'][0]['message']['content'] = json.dumps(action)
            return httpx.Response(200, json=response)
        before = self.effects()
        controller, request = self.controller(handler, protocol='single_action_json'), self.request()
        run = self.wait(controller, controller.start(self.owner, request['request_id'], 1, 'json-proposal')['run_id'])
        self.assertEqual(run['state'], 'proposal_ready')
        self.assertEqual(run['counters']['models'], 4)
        self.assertEqual(run['counters']['tools'], 4)
        self.assertEqual(len(calls), 4)
        self.assertEqual(self.effects(), before)
        self.assertTrue(run['action']['host_policy_evidence']['parents'])
        self.assertEqual(controller.capabilities()['action_protocol'], 'single_action_json')

    def test_single_action_json_needs_info_does_not_execute_unrequested_tools(self):
        calls = []
        def handler(request):
            calls.append(1)
            return reply({'type': 'needs_info', 'message': '请提供目标日期。'})
        controller, request = self.controller(handler, protocol='single_action_json'), self.request('我想改签，请帮我。')
        run = self.wait(controller, controller.start(self.owner, request['request_id'], 1, 'json-needs-date')['run_id'])
        self.assertEqual(run['state'], 'needs_info')
        self.assertEqual(run['counters']['models'], 1)
        self.assertEqual(run['counters']['tools'], 1)
        self.assertEqual(len(calls), 1)

    def test_timeout_keeps_full_reservation_and_same_key_never_retries(self):
        calls = []
        def lost(request):
            calls.append(1)
            raise httpx.ReadTimeout('raw-provider-secret-must-not-escape')
        controller, request = self.controller(lost), self.request()
        run = controller.start(self.owner, request['request_id'], 1, 'timeout')
        run = self.wait(controller, run['run_id'])
        self.assertEqual(run['state'], 'unknown')
        self.assertEqual((run['counters']['models'], run['counters']['tools']), (1, 1))
        self.assertEqual(run['provider_usage'][0]['state'], 'unknown')
        self.assertEqual(run['provider_usage'][0]['charged_microusd'], DEFAULT_RESERVATION_MICROUSD)
        self.assertNotIn('raw-provider-secret', json.dumps(run))
        self.assertEqual(controller.start(self.owner, request['request_id'], 1, 'timeout')['run_id'], run['run_id'])
        self.assertEqual(len(calls), 1)

    def test_financial_budget_blocks_second_physical_request_without_hidden_retry(self):
        budget = ProviderBudgetStore(Path(self.temp.name) / 'one-attempt.sqlite3', workspace=self.service.workspace, max_attempts=1)
        calls = []
        controller, request = self.controller(self.proposal_handler(calls), budget=budget), self.request()
        run = controller.start(self.owner, request['request_id'], 1, 'one-attempt')
        run = self.wait(controller, run['run_id'])
        self.assertEqual(run['state'], 'limit')
        self.assertEqual(len(calls), 1)
        self.assertEqual(run['counters']['models'], 2)
        self.assertEqual(run['counters']['tools'], 2)
        self.assertEqual(budget.summary()['attempts_reserved'], 1)
        self.assertIsNone(run['action'])

    def test_cancelled_late_response_is_billed_but_never_delivered(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def blocked(request):
            entered.set()
            release.wait(5)
            return reply({'type': 'needs_info', 'message': '请补充日期。'})
        controller, request = self.controller(blocked), self.request()
        run = controller.start(self.owner, request['request_id'], 1, 'cancel')
        self.assertTrue(entered.wait(5))
        controller.cancel(self.owner, run['run_id'])
        release.set()
        controller.close(wait=True)
        saved = controller.get(self.owner, run['run_id'])
        self.assertEqual(saved['state'], 'cancelled')
        self.assertIsNone(saved['action'])
        self.assertEqual(saved['provider_usage'][0]['state'], 'settled')
        self.assertLess(saved['provider_usage'][0]['charged_microusd'], DEFAULT_RESERVATION_MICROUSD)

    def test_invalid_action_keeps_usage_but_no_tool_or_automatic_repair(self):
        calls = []
        def malformed(request):
            calls.append(1)
            response = reply({'type': 'needs_info', 'message': 'valid'})
            body = response.json()
            body['choices'][0]['message']['content'] = '{"type":"submit","message":"do it"}'
            return httpx.Response(200, json=body)
        controller, request = self.controller(malformed), self.request()
        run = controller.start(self.owner, request['request_id'], 1, 'malformed')
        run = self.wait(controller, run['run_id'])
        self.assertEqual(run['state'], 'unknown')
        self.assertEqual(len(calls), 1)
        self.assertEqual(run['counters']['tools'], 1)
        self.assertIsNone(run['action'])
        self.assertEqual(run['provider_usage'][0]['state'], 'settled')

    def test_live_revision_after_provider_response_suppresses_action_and_preserves_usage(self):
        request = self.request()
        def revise(_request):
            self.service.supplement(self.owner, request['request_id'], 1, 'new revised intent')
            return reply({'type': 'needs_info', 'message': 'old answer'})
        controller = self.controller(revise)
        run = controller.start(self.owner, request['request_id'], 1, 'revision')
        run = self.wait(controller, run['run_id'])
        self.assertEqual(run['state'], 'cancelled')
        self.assertTrue(run['stale'])
        self.assertIsNone(run['action'])
        self.assertEqual(run['provider_usage'][0]['state'], 'settled')

    def test_host_deadline_after_provider_response_discards_action_and_retains_cost(self):
        def expire(request):
            self.now[0] += 61
            return reply({'type': 'needs_info', 'message': 'late answer'})
        controller, request = self.controller(expire), self.request()
        run = controller.start(self.owner, request['request_id'], 1, 'deadline')
        run = self.wait(controller, run['run_id'])
        self.assertEqual(run['state'], 'unknown')
        self.assertIsNone(run['action'])
        self.assertEqual(run['provider_usage'][0]['state'], 'settled')

    def test_policy_withdrawal_during_financial_reserve_prevents_physical_request(self):
        calls = []
        original_reserve = self.budget.reserve
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def withdraw(*args):
            result = original_reserve(*args)
            entered.set()
            release.wait(5)
            with self.repo.transaction(self.service.workspace, write=True) as tx:
                row = tx.get('policy', 'active')
                tx.update('policy', 'active', row['data'] | {'active': False}, row['version'])
            return result

        self.budget.reserve = withdraw
        controller, request = self.controller(lambda request: calls.append(1)), self.request()
        run = controller.start(self.owner, request['request_id'], 1, 'withdraw-before-http')
        self.assertTrue(entered.wait(5))
        release.set()
        # Policy withdrawal also blocks ordinary delivery. Inspect the durable
        # host record directly instead of reopening the external gate.
        until = time.monotonic() + 5
        while time.monotonic() < until:
            saved = self.store.get(self.service.workspace, self.owner.user_id, run['run_id'])
            if saved['state'] != 'running':
                break
            time.sleep(.01)
        self.assertEqual(saved['state'], 'unknown')
        self.assertIsNone(saved['action'])
        self.assertEqual(calls, [])
        summary = self.budget.summary()
        self.assertEqual(summary['attempts_reserved'], 1)
        self.assertEqual(summary['unknown_attempts'], 1)
        self.assertEqual(summary['charged_microusd'], DEFAULT_RESERVATION_MICROUSD)

    def test_provider_storage_failure_is_unknown_instead_of_claiming_budget_exhaustion(self):
        calls = []
        def broken(*args):
            raise ProviderBudgetError('provider_store_unavailable')
        self.budget.reserve = broken
        controller, request = self.controller(lambda request: calls.append(1)), self.request()
        run = controller.start(self.owner, request['request_id'], 1, 'storage-failure')
        run = self.wait(controller, run['run_id'])
        self.assertEqual(run['state'], 'unknown')
        self.assertIsNone(run['action'])
        self.assertEqual(calls, [])
        self.assertEqual(self.budget.summary()['attempts_reserved'], 0)


if __name__ == '__main__':
    unittest.main()
