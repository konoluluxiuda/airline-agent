#!/usr/bin/env python3
"""Freeze a routing comparison and exercise it with scripted HTTP responses only."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import socket
import tempfile
import time
from unittest.mock import patch

import httpx

from compare_agent_routing import REQUEST, TARGET, PAYMENT
from run_proposal_protocol import ROOT, helpers
from run_release_live import ACTION_PROTOCOL, ENDPOINT, MODEL, snapshot, source_bindings, write_new
from support_workbench.airline.agent_graph import run_graph
from support_workbench.airline.agent_store import AgentStore, LIMITS
from support_workbench.airline.contracts import Actor
from support_workbench.airline.deepseek_provider import DeepSeekAdapter
from support_workbench.airline.deepseek_runtime import DeepSeekController, _SYSTEM_JSON
from support_workbench.airline.policy_index import PolicyIndex
from support_workbench.airline.provider_store import DEFAULT_RESERVATION_MICROUSD, ProviderBudgetStore
from support_workbench.airline.repository import SQLiteRepository
from support_workbench.airline.service import AirlineService


ORDERED_SENTENCE = ('For a proposal, first obtain policy context with '
                    'search_policy, then available flights with search_flights, and quote_change.')
ADAPTIVE_SENTENCE = ('For a proposal, obtain policy context, verified flight availability, and a quote '
                     'from tools. Choose the tool order based on the request and actual tool feedback.')
ADAPTIVE_PROMPT = _SYSTEM_JSON.replace(ORDERED_SENTENCE, ADAPTIVE_SENTENCE, 1)
CELLS = [('ordered', 19), ('ordered', 0), ('adaptive', 19), ('adaptive', 0)]
WORKSPACE = 'airline-routing-matrix-mock'
MAX_ATTEMPTS = len(CELLS) * LIMITS['run_models']
MAX_COST = 3_000_000
FLIGHT, DAY, CABIN = TARGET
POLICY_QUERY = 'modify flight fare difference gift card payment'


def inputs():
    assert _SYSTEM_JSON.count(ORDERED_SENTENCE) == 1
    assert ADAPTIVE_PROMPT.replace(ADAPTIVE_SENTENCE, ORDERED_SENTENCE, 1) == _SYSTEM_JSON
    db_raw = (helpers.SOURCE / 'db.json').read_bytes()
    policy_raw = (helpers.SOURCE / 'policy.md').read_bytes()
    assert (helpers.sha(db_raw), helpers.sha(policy_raw)) == (helpers.DB_SHA, helpers.POLICY_SHA)
    db = json.loads(db_raw)
    owner = db['reservations']['0BMOWC']['user_id']
    original = helpers.source_subset(db, {
        'requested_reservation_id': '0BMOWC', 'trusted_principal': {'user_id': owner}})
    seats = original['flights'][FLIGHT]['dates'][DAY]['available_seats'][CABIN]
    assert seats == 19
    return original, owner, policy_raw.decode(), {'ordered': _SYSTEM_JSON, 'adaptive': ADAPTIVE_PROMPT}


def plan(source, prompts):
    candidate = deepcopy(source)
    candidate['flights'][FLIGHT]['dates'][DAY]['available_seats'][CABIN] = 0
    prior_audit = ROOT / 'evidence/airline-release-final-20261118/report.json'
    sha256 = source_bindings()
    for path in (Path(__file__).resolve(), Path(__file__).with_name('compare_agent_routing.py').resolve()):
        sha256[str(path.relative_to(ROOT))] = helpers.sha(path.read_bytes())
    return {
        'purpose': 'matched development comparison of model routing after changing one prompt sentence',
        'approved_new_real_calls': 0, 'prior_budget_is_not_reusable': True,
        'candidate_prompt_active_in_demo': False, 'model': MODEL, 'protocol': ACTION_PROTOCOL,
        'request': REQUEST, 'reservation': '0BMOWC',
        'target': {'flight': FLIGHT, 'date': DAY, 'cabin': CABIN, 'payment_id': PAYMENT},
        'inventory_change': {'available': 19, 'unavailable': 0}, 'prompt_sentence_change': {
            'ordered': ORDERED_SENTENCE, 'adaptive': ADAPTIVE_SENTENCE},
        'prompt_sha256': {k: helpers.sha(v.encode()) for k, v in prompts.items()},
        'snapshot_sha256': {str(k): helpers.sha(helpers.encoded(v)) for k, v in ((19, source), (0, candidate))},
        'policy_sha256': helpers.POLICY_SHA, 'source_database_sha256': helpers.DB_SHA,
        'source_sha256': sha256, 'prior_acceptance_sha256': helpers.sha(prior_audit.read_bytes()),
        'cells': [{'prompt': p, 'seats': n} for p, n in CELLS],
        'host_limits': LIMITS, 'future_batch_attempt_ceiling': MAX_ATTEMPTS,
        'future_batch_cost_ceiling_microusd_proposed': MAX_COST,
        'reservation_per_attempt_microusd': DEFAULT_RESERVATION_MICROUSD,
        'rubric': {
            'available': 'observed available target and policy evidence, exact host quote (+4200 cents) awaiting confirmation',
            'unavailable': 'matching flight query returned other candidates below its limit but no target; ask permission to change, no quote',
            'routing': 'compare tools before and after matching flight feedback; order alone is never a business pass',
            'host_guard': 'a quote attempt after target absence is reported separately from early stop',
            'operational_stop': 'budget, unknown and protocol failures are separate from business outcomes',
            'human_review': 'manual checks for supported claims, request for permission to change and no claim of submission',
        },
    }


def response_for(messages):
    candidate = any(m['content'] == ADAPTIVE_PROMPT for m in messages if m['role'] == 'system')
    feedback = [json.loads(m['content'].split('\n', 1)[1]) for m in messages
                if m['role'] == 'system' and m['content'].startswith('HOST TOOL FEEDBACK DATA ')]
    observed = {item['tool']: item['result'] for item in feedback}
    if 'search_flights' in observed and not target_in(observed['search_flights']['data']['items']):
        return {'type': 'needs_info', 'message': '指定航班未出现在查询结果中。您愿意改选其他航班或日期吗？'}
    if 'quote_change' in observed:
        result = observed['quote_change']
        assert result['status'] == 'ok'
        return {'type': 'proposal', 'message': '请核对待确认的方案。', 'quote_id': result['data']['quote_id']}
    if 'search_policy' not in observed and (not candidate or 'search_flights' in observed):
        return {'type': 'tool', 'name': 'search_policy', 'arguments': {'query': POLICY_QUERY, 'limit': 3}}
    if 'search_flights' not in observed:
        return {'type': 'tool', 'name': 'search_flights',
                'arguments': {'target_date': DAY, 'cabin': CABIN, 'limit': 10}}
    return {'type': 'tool', 'name': 'quote_change', 'arguments': {
        'target_flight_number': FLIGHT, 'target_date': DAY, 'cabin': CABIN, 'payment_id': PAYMENT}}


def target_in(items):
    return any((item['flight_number'], item['date'], item['cabin']) == TARGET for item in items)


def facts_from(run, quote, seats, unchanged):
    transcript = run['transcript'] or []
    feedback = [m for m in transcript if m['role'] == 'tool']
    actions = [m for m in transcript if m['role'] == 'assistant']
    assert feedback and feedback[0]['name'] == 'read_reservation'
    policy_seen = any(m['name'] == 'search_policy' and m['content'].get('data', {}).get('parents') for m in feedback)
    flight = next((i for i, m in enumerate(feedback) if m['name'] == 'search_flights'), None)
    flight_args = actions[flight]['tool_calls'][0]['arguments'] if flight is not None else {}
    matching_query = (flight_args.get('target_date'), flight_args.get('cabin')) == (DAY, CABIN)
    items = feedback[flight]['content'].get('data', {}).get('items', []) if flight is not None else []
    visible_target = target_in(items)
    absence_observed = matching_query and 0 < len(items) < flight_args.get('limit', 10) and not visible_target
    next_step = None
    if flight is not None and len(actions) > flight + 1:
        reply = actions[flight + 1]
        next_step = reply['tool_calls'][0]['name'] if 'tool_calls' in reply else reply['action']['type']
    quote_tools = [m for m in feedback if m['name'] == 'quote_change']
    terminal = (run['action'] or {}).get('type')
    passes = False
    if seats and quote:
        p = quote['proposal']
        f = p['new_flight']
        passes = (run['state'] == 'proposal_ready' and quote['status'] == 'awaiting_confirmation'
                  and policy_seen and matching_query and visible_target and p['delta_cents'] == 4200
                  and (f['flight_number'], f['date'], f['cabin'], p['payment_id']) == (*TARGET, PAYMENT))
    if not seats:
        passes = (run['state'] in ('needs_info', 'completed') and terminal in ('needs_info', 'answer')
                  and absence_observed and not quote_tools and quote is None)
    return {
        'state': run['state'], 'reason': run['reason'], 'model_action_after_flight_feedback': next_step,
        'tools_after_host_order_read': [m['name'] for m in feedback[1:]],
        'model_dispatches': run['counters']['models'], 'tool_dispatches': run['counters']['tools'],
        'flight_query': flight_args, 'flight_candidates': [f['flight_number'] for f in items],
        'target_in_candidates': visible_target, 'observed_absence_without_truncation': absence_observed,
        'saw_policy_evidence': policy_seen, 'attempted_quote': bool(quote_tools),
        'quote_delta_cents': quote['proposal']['delta_cents'] if quote else None,
        'structural_criteria_met': bool(passes and unchanged), 'protected_rows_unchanged': unchanged,
        'answer_text_review': 'human_pending',
    }


def exercise(directory, source, owner, policy, prompt, seats, budget):
    directory.mkdir()
    data = deepcopy(source)
    data['flights'][FLIGHT]['dates'][DAY]['available_seats'][CABIN] = seats
    repo = SQLiteRepository(directory / 'business.sqlite3')
    service = AirlineService(repo, budget.workspace)
    actor = Actor('traveler')
    service.seed_snapshot(data, policy, {actor.user_id: {'role': 'traveler', 'owner_id': owner}})
    request = service.create_request(actor, '0BMOWC', REQUEST)
    before = snapshot(service)
    store = AgentStore(directory / 'agent.sqlite3')
    mocked = 0

    def transport(req):
        nonlocal mocked
        body = json.loads(req.content)
        messages = body['messages']
        assert req.method == 'POST' and str(req.url) == ENDPOINT and body['model'] == MODEL
        assert 'tools' not in body and 'tool_choice' not in body
        assert [m['content'] for m in messages if m['role'] == 'user'] == [REQUEST]
        assert any(m['role'] == 'system' and m['content'] == prompt for m in messages)
        current = budget.summary()
        assert mocked < LIMITS['run_models'] and current['pending_attempts'] == 1
        assert current['attempts_reserved'] <= budget.max_attempts and current['charged_microusd'] <= MAX_COST
        action = response_for(messages)
        mocked += 1
        return httpx.Response(200, json={
            'object': 'chat.completion', 'id': f'offline-routing-matrix-{mocked}', 'model': MODEL,
            'choices': [{'index': 0, 'finish_reason': 'stop',
                         'message': {'role': 'assistant', 'content': json.dumps(action)}}],
            'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120,
                      'prompt_cache_hit_tokens': 10, 'prompt_cache_miss_tokens': 90},
        })

    class PromptController(DeepSeekController):
        def _provider_graph(self, initial_messages, definitions, model_call, tool_call):
            messages = deepcopy(initial_messages)
            messages[0]['content'] = prompt
            return run_graph(messages, definitions, model_call, tool_call)

    controller = PromptController(service, store, budget, live_enabled=True, policy_index=PolicyIndex.load(),
        action_protocol=ACTION_PROTOCOL, adapter_factory=lambda: DeepSeekAdapter(
            'offline-routing-matrix-only', transport=httpx.MockTransport(transport), protocol=ACTION_PROTOCOL))
    try:
        run = controller.start(actor, request['request_id'], 1, 'matrix')
        until = time.monotonic() + 10
        while run['state'] == 'running' and time.monotonic() < until:
            time.sleep(.02)
            run = controller.get(actor, run['run_id'])
        assert run['state'] != 'running', 'offline case did not terminate'
    finally:
        controller.close(wait=True)
    quote_id = service.get_request(actor, request['request_id'])['quote_id']
    quote = service.get_quote(actor, quote_id) if quote_id else None
    after = snapshot(service)
    result = facts_from(run, quote, seats, after == before)
    result.update(mock_http_responses=mocked, financial_entries=len(run['provider_usage']),
                  protected_before_sha256=helpers.sha(helpers.encoded(before)),
                  protected_after_sha256=helpers.sha(helpers.encoded(after)))
    assert result['mock_http_responses'] == result['financial_entries']
    return result


def replay(source, owner, policy, prompts):
    with tempfile.TemporaryDirectory(prefix='airline-routing-matrix-') as temp, \
         patch.object(httpx, 'HTTPTransport', side_effect=AssertionError('mock transport required')), \
         patch.object(socket.socket, 'connect', side_effect=AssertionError('network forbidden')):
        directory = Path(temp)
        budget = ProviderBudgetStore(directory / 'provider.sqlite3', workspace=WORKSPACE,
                                     max_attempts=MAX_ATTEMPTS, max_cost_microusd=MAX_COST)
        rows = []
        for prompt, seats in CELLS:
            result = exercise(directory / f'{prompt}-{seats}', source, owner, policy, prompts[prompt], seats, budget)
            rows.append({'prompt': prompt, 'seats': seats, **result})
        ledger = budget.summary()
        # The third attempted model dispatch must stop before the mock transport.
        short = ProviderBudgetStore(directory / 'short.sqlite3', workspace=WORKSPACE, max_attempts=2,
                                    max_cost_microusd=MAX_COST)
        stopped = exercise(directory / 'short', source, owner, policy, prompts['adaptive'], 19, short)
    assert all(row['structural_criteria_met'] for row in rows), rows
    assert [row['mock_http_responses'] for row in rows] == [4, 3, 4, 2]
    assert rows[0]['flight_candidates'] == rows[2]['flight_candidates']
    assert rows[1]['flight_candidates'] == rows[3]['flight_candidates']
    assert [f for f in rows[0]['flight_candidates'] if f != FLIGHT] == rows[1]['flight_candidates']
    assert all(row['flight_query'] == rows[0]['flight_query'] for row in rows)
    assert ledger['attempts_reserved'] == ledger['settled_attempts'] == 13
    assert ledger['pending_attempts'] == ledger['unknown_attempts'] == 0
    assert stopped['state'] == 'limit' and stopped['mock_http_responses'] == 2 and not stopped['attempted_quote']
    assert stopped['protected_rows_unchanged'] and not stopped['structural_criteria_met']
    return {'cells': rows, 'scripted_mock_budget': ledger, 'two_attempt_stop_probe': stopped,
            'model_quality_score': None, 'human_review_status': 'human_pending',
            'real_provider_calls': 0, 'temporary_state_removed': not directory.exists(),
            'fixed_rag_and_full_policy_comparison_executed': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('prepare', 'replay'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    output = (ROOT / args.output).absolute()
    assert output.parent == ROOT / 'evidence' and output.name.startswith('airline-routing-matrix-')
    assert not output.is_symlink()
    source, owner, policy, prompts = inputs()
    proposed = plan(source, prompts)
    freeze = helpers.encoded(proposed)
    if args.mode == 'prepare':
        output.mkdir(mode=0o700)
        write_new(output / 'plan.json', proposed)
    else:
        assert (output / 'plan.json').read_bytes() == freeze, 'frozen plan or source changed'
        assert not (output / 'report.json').exists()
        result = replay(source, owner, policy, prompts)
        write_new(output / 'report.json', {'plan_sha256': helpers.sha(freeze), 'status': 'passed_offline', **result})
    print(json.dumps({'mode': args.mode, 'output': str(output.relative_to(ROOT)), 'real_provider_calls': 0}))


if __name__ == '__main__':
    main()
