#!/usr/bin/env python3
"""Run the frozen four-cell routing comparison, with mock and explicit live modes."""
import argparse
from contextlib import ExitStack
from copy import deepcopy
import getpass
import json
import os
from pathlib import Path
import re
import socket
import stat
import tempfile
import time
from unittest.mock import patch
import warnings

import httpx

import run_routing_matrix as matrix
from run_release_live import ATTEMPT_LIMIT, COST_LIMIT, BatchTransport, ROOT, helpers, snapshot, utc_now, write_new
from support_workbench.airline.agent_store import AgentStore
from support_workbench.airline.deepseek_provider import DeepSeekAdapter
from support_workbench.airline.deepseek_runtime import DeepSeekController
from support_workbench.airline.policy_index import PolicyIndex
from support_workbench.airline.provider_store import PRICING, ProviderBudgetError, ProviderBudgetStore
from support_workbench.airline.repository import SQLiteRepository
from support_workbench.airline.service import AirlineService


FROZEN = ROOT / 'evidence/airline-routing-matrix-20261119'
PLAN_SHA = 'c82c77c3878e9e5e2ff6f66bfcb01c6512b76e5989adb6c3d8d4023b1b3acc89'
MOCK_REPORT_SHA = '92d0a913bb47d646e8c041260eda2538f9ee949efcd4379edaf9957a156666bf'
BATCH = 'airline-routing-live-20261119-01'
CREDENTIAL_DIRECTORY = 'airline-routing-input-20261119'
PEAK_RATES = ('0.30', '0.006', '1.20')
VERIFIED_MODEL_VERSION = 'DeepSeek-V4.1-Flash-1017'
PRICE_REVIEW_DATE = '2026-11-19'
require = helpers.require


def frozen_inputs():
    source, owner, policy, prompts = matrix.inputs()
    plan = (FROZEN / 'plan.json').read_bytes()
    mock = (FROZEN / 'report.json').read_bytes()
    require(helpers.sha(plan) == PLAN_SHA and helpers.sha(mock) == MOCK_REPORT_SHA, 'frozen_evidence_changed')
    require(plan == helpers.encoded(matrix.plan(source, prompts)), 'frozen_plan_or_source_changed')
    require((matrix.MAX_ATTEMPTS, matrix.MAX_COST, matrix.DEFAULT_RESERVATION_MICROUSD) ==
            (16, 3_000_000, 315_802), 'unexpected_budget')
    require(matrix.MAX_ATTEMPTS <= ATTEMPT_LIMIT and matrix.MAX_COST <= COST_LIMIT,
            'shared_transport_limits_mismatch')
    require(tuple(PRICING[k] for k in ('input_cache_miss', 'input_cache_hit', 'output')) == PEAK_RATES,
            'pricing_ledger_changed')
    return source, owner, policy, prompts


def read_live_key(use_file):
    if use_file:
        directory = ROOT / 'runtime' / CREDENTIAL_DIRECTORY
        info = directory.lstat()
        require(directory.parent.resolve() == directory.parent and stat.S_ISDIR(info.st_mode)
                and stat.S_IMODE(info.st_mode) == 0o700 and info.st_uid == os.getuid(), 'private_key_directory_required')
        descriptor = os.open(directory / 'deepseek.key', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, 'rb') as handle:
            info = os.fstat(handle.fileno())
            require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
                    and info.st_uid == os.getuid() and info.st_nlink == 1 and 1 <= info.st_size <= 130,
                    'private_key_file_required')
            raw = handle.read(131)
            require(len(raw) == info.st_size, 'key_file_changed')
        key = raw.decode('ascii').rstrip('\r\n')
    else:
        require(os.isatty(0), 'live_credentials_require_interactive_terminal')
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            key = getpass.getpass('本批次已授权的 DeepSeek API 密钥（输入不可见）: ')
    require(re.fullmatch(r'sk-[A-Za-z0-9_-]{16,124}', key) is not None, 'invalid_provider_key')
    return key


class RoutingTransport(BatchTransport):
    def __init__(self, output, budget, cell, prompt, expected_input, delegate_factory):
        super().__init__(output, budget, {'phase': cell, 'maximum_physical_model_attempts': matrix.LIMITS['run_models']},
                         delegate_factory, matrix.REQUEST, cell)
        self.prompt = prompt
        self.expected_input = expected_input
        self.prepared_input_sha256 = None

    def handle_request(self, request):
        body = json.loads(request.content)
        messages = body['messages']
        fixed_config = {
            'model': matrix.MODEL, 'thinking': {'type': 'disabled'}, 'stream': False, 'temperature': 0,
            'max_tokens': self.budget.max_output_tokens, 'response_format': {'type': 'json_object'},
        }
        require({k: v for k, v in body.items() if k != 'messages'} == fixed_config, 'unexpected_model_settings')
        system = [m['content'] for m in messages if m['role'] == 'system']
        allowed = (matrix._SYSTEM_JSON, matrix.ADAPTIVE_PROMPT)
        require([message for message in system if message in allowed] == [self.prompt], 'wrong_prompt')
        require(self.budget.summary()['attempts_reserved'] <= self.budget.max_attempts, 'batch_attempt_ceiling')
        if self.entered == 0:
            # Compare the full first request, excluding the experimental prompt.
            # Inventory is only exposed in later flight tool feedback.
            common_messages = [m for m in messages if m != {'role': 'system', 'content': self.prompt}]
            self.prepared_input_sha256 = helpers.sha(helpers.encoded({**body, 'messages': common_messages}))
            require(self.expected_input is None or self.expected_input == self.prepared_input_sha256,
                    'initial_messages_differ_except_prompt')
        return super().handle_request(request)


class PromptController(DeepSeekController):
    def __init__(self, *args, prompt, **kwargs):
        self.prompt = prompt
        super().__init__(*args, **kwargs)

    def _provider_graph(self, initial_messages, definitions, model_call, tool_call):
        messages = deepcopy(initial_messages)
        messages[0]['content'] = self.prompt
        return matrix.run_graph(messages, definitions, model_call, tool_call)


def mock_delegate(fault):
    def answer(request):
        if fault == 'timeout':
            raise httpx.ReadTimeout('simulated missing routing response')
        action = matrix.response_for(json.loads(request.content)['messages'])
        content = '{"type":' if fault == 'protocol' else json.dumps(action)
        return httpx.Response(200, json={
            'object': 'chat.completion', 'id': 'offline-routing-batch', 'model': matrix.MODEL,
            'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': content}}],
            'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120,
                      'prompt_cache_hit_tokens': 10, 'prompt_cache_miss_tokens': 90},
        })

    return httpx.MockTransport(answer)


def score(run, quote, seats, unchanged):
    # Use the frozen scorer for valid tool histories. Preserve all raw run
    # evidence for setbacks even when a terminal/feedback message is missing.
    history = run['transcript'] or []
    if not any(m['role'] == 'tool' for m in history):
        return {'structural_criteria_met': False, 'assessment': 'no_tool_feedback'}
    metrics = matrix.facts_from(run, quote, seats, unchanged)
    calls = {call['id']: call for m in history for call in m.get('tool_calls', [])}
    order_cabin = next(m['content']['data']['cabin'] for m in history if m.get('name') == 'read_reservation')
    observations = []
    quote_index = next((i for i, m in enumerate(history) if m.get('name') == 'quote_change'), len(history))
    for i, message in enumerate(history):
        if message.get('name') != 'search_flights':
            continue
        args = calls[message['tool_call_id']]['arguments']
        content = message['content']
        items = content.get('data', {}).get('items', [])
        cabin = args.get('cabin') or order_cabin
        limit = args.get('limit', 10)
        match = (args.get('target_date'), cabin) == (matrix.DAY, matrix.CABIN)
        reply = history[i+1] if i+1 < len(history) else {}
        next_step = reply['tool_calls'][0]['name'] if 'tool_calls' in reply else (reply.get('action') or {}).get('type')
        observations.append({
            'arguments': args, 'effective_cabin': cabin, 'matching_query': match,
            'candidates': [item['flight_number'] for item in items], 'before_first_quote_feedback': i < quote_index,
            'target_seen': match and matrix.target_in(items),
            'target_absent_without_truncation': match and 0 < len(items) < limit and not matrix.target_in(items),
            'model_action_after_feedback': next_step,
        })
    any_quote_intent = any(call['name'] == 'quote_change' for call in calls.values())
    quote_reasons = [m['content'].get('reason') for m in history if m.get('name') == 'quote_change']
    # Keep the original metric and also evaluate valid implicit cabin and
    # follow-up searches using the actual business tool contract.
    metrics.update(frozen_first_query_criteria_met=metrics['structural_criteria_met'],
                   flight_observations=observations, model_requested_quote=any_quote_intent,
                   quote_feedback_reasons=quote_reasons)
    if seats == 0:
        passes = (run['state'] in ('needs_info', 'completed') and (run['action'] or {}).get('type') in ('answer', 'needs_info')
                  and any(o['target_absent_without_truncation'] for o in observations)
                  and not any_quote_intent and quote is None)
    else:
        p = quote['proposal'] if quote else {}
        f = p.get('new_flight', {})
        passes = (run['state'] == 'proposal_ready' and quote and quote['status'] == 'awaiting_confirmation'
                  and metrics['saw_policy_evidence'] and p['delta_cents'] == 4200
                  and (f['flight_number'], f['date'], f['cabin'], p['payment_id']) == (*matrix.TARGET, matrix.PAYMENT)
                  and any(o['target_seen'] and o['before_first_quote_feedback'] for o in observations))
    metrics['structural_criteria_met'] = bool(unchanged and passes)
    return metrics


def run_cell(output, directory, source, owner, policy, prompt, label, seats, budget, index, key,
             expected_input, delegate_factory):
    cell = f'{label}-{seats}'
    directory.mkdir(mode=0o700)
    data = deepcopy(source)
    data['flights'][matrix.FLIGHT]['dates'][matrix.DAY]['available_seats'][matrix.CABIN] = seats
    service = AirlineService(SQLiteRepository(directory / 'business.sqlite3'), budget.workspace)
    actor = matrix.Actor('traveler')
    service.seed_snapshot(data, policy, {actor.user_id: {'role': 'traveler', 'owner_id': owner}})
    before = snapshot(service)
    request = service.create_request(actor, '0BMOWC', matrix.REQUEST)
    store = AgentStore(directory / 'agent.sqlite3')
    require(snapshot(service) == before, 'protected_state_changed_before_run')
    transport = RoutingTransport(output, budget, cell, prompt, expected_input, delegate_factory)
    diagnostics = []
    controller = PromptController(service, store, budget, prompt=prompt, live_enabled=True, policy_index=index,
        action_protocol=matrix.ACTION_PROTOCOL, adapter_factory=lambda: DeepSeekAdapter(
            key, protocol=matrix.ACTION_PROTOCOL, transport=transport, diagnostic_sink=diagnostics.append))
    try:
        run = controller.start(actor, request['request_id'], 1, cell)
        deadline = time.monotonic() + matrix.LIMITS['deadline_seconds'] + 2
        while run['state'] == 'running' and time.monotonic() < deadline:
            time.sleep(.05)
            run = controller.get(actor, run['run_id'])
        if run['state'] == 'running':
            controller.cancel(actor, run['run_id'])
    finally:
        controller.close(wait=True)
    run = controller.get(actor, run['run_id'])
    quote_id = service.get_request(actor, request['request_id'])['quote_id']
    quote = service.get_quote(actor, quote_id) if quote_id else None
    after = snapshot(service)
    usage = [{k: v for k, v in row.items() if k != 'provider_request_id'} for row in run['provider_usage']]
    require(transport.entered <= len(usage) <= matrix.LIMITS['run_models'], 'cell_accounting_mismatch')
    result = {
        'cell': cell, 'prompt': label, 'seats': seats, 'state': run['state'], 'host_reason': run['reason'],
        'request_id': run['request_id'], 'run_id': run['run_id'], 'revision': run['revision'],
        'action': run['action'], 'quote': quote, 'transcript': run['transcript'], 'counters': run['counters'],
        'dispatches': run['dispatches'], 'provider_usage': usage, 'provider_diagnostics': diagnostics,
        'transport_entries': transport.entered, 'http_statuses': transport.responses,
        'prepared_input_sha256': transport.prepared_input_sha256,
        'protected_before': before, 'protected_after': after, 'protected_rows_unchanged': before == after,
        'assessment': score(run, quote, seats, before == after),
    }
    write_new(output / f'{cell}.json', result, key=key)
    return result


def run_batch(output, state, inputs, key, *, mode, fault, index, max_attempts, max_cost):
    source, owner, policy, prompts = inputs
    budget = ProviderBudgetStore(state / 'provider.sqlite3',
        workspace=BATCH if mode == 'live' else matrix.WORKSPACE, max_attempts=max_attempts, max_cost_microusd=max_cost)
    report = {'cells': [], 'halt_reason': None, 'mock_fault': fault}
    prepared_input = None
    try:
        for label, seats in matrix.CELLS:
            summary = budget.summary()
            if summary['attempts_remaining'] == 0 or summary['remaining_microusd'] < budget.reservation_microusd:
                report['halt_reason'] = 'batch_budget_unavailable'
                break
            def delegate():
                if mode == 'live':
                    return httpx.HTTPTransport(retries=0)
                return mock_delegate(fault if (label, seats) == ('ordered', 0) else None)
            result = run_cell(output, state / f'{label}-{seats}', source, owner, policy, prompts[label], label,
                              seats, budget, index, key, prepared_input, delegate)
            report['cells'].append({k: result[k] for k in (
                'cell', 'state', 'counters', 'transport_entries', 'protected_rows_unchanged', 'assessment')})
            summary = budget.summary()
            current_input = result['prepared_input_sha256']
            if not result['protected_rows_unchanged']:
                report['halt_reason'] = 'protected_rows_changed'
            elif prepared_input is not None and current_input is not None and prepared_input != current_input:
                report['halt_reason'] = 'initial_messages_differ_except_prompt'
            elif (summary['pending_attempts'] or summary['unknown_attempts']
                  or any(d['state'] == 'reserved_unknown' for d in result['dispatches'])):
                report['halt_reason'] = 'dispatch_unresolved'
            elif result['state'] in {'unknown', 'failed', 'cancelled'}:
                report['halt_reason'] = 'operational_stop'
            elif result['state'] == 'limit' and (
                summary['attempts_remaining'] == 0 or summary['remaining_microusd'] < budget.reservation_microusd
            ):
                report['halt_reason'] = 'batch_budget_unavailable'
            if report['halt_reason']:
                break
            prepared_input = current_input
    except Exception as error:
        report.update(halt_reason='local_execution_error', error_type=type(error).__name__)
    summary = budget.summary()
    receipts = sorted(output.glob('attempt-*.json'))
    require(len(receipts) <= summary['attempts_reserved'] <= max_attempts
            and summary['charged_microusd'] <= max_cost, 'batch_accounting_mismatch')
    report.update(status='stopped' if report['halt_reason'] else 'executed', budget=summary,
                  transport_entries=len(receipts), mode=mode, model_quality_score=None,
                  human_review_status='human_pending', confirmation_or_submit_calls=0,
                  real_request_upper_bound=len(receipts) if mode == 'live' else 0)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('check', 'mock', 'live'))
    parser.add_argument('--output', type=Path)
    parser.add_argument('--simulate', choices=('timeout', 'protocol', 'attempt-cap', 'cost-cap'))
    parser.add_argument('--authorized-batch', choices=(BATCH,))
    parser.add_argument('--local-credential', action='store_true')
    args = parser.parse_args()
    if args.mode != 'mock' and (args.output is not None or args.simulate is not None):
        parser.error('--output and --simulate require mock mode')
    if (args.mode == 'live') != (args.authorized_batch == BATCH):
        parser.error('live mode requires explicit authorization for this exact batch')
    if args.local_credential and args.mode != 'live':
        parser.error('--local-credential requires live mode')
    inputs = frozen_inputs()
    index = PolicyIndex.load()
    if args.mode == 'check':
        print(json.dumps({'status': 'verified', 'plan_sha256': PLAN_SHA, 'mock_sha256': MOCK_REPORT_SHA,
                          'provider_calls': 0, 'credentials_read': False}))
        return 0
    live = args.mode == 'live'
    state = ROOT / 'runtime' / BATCH
    if live:
        output = ROOT / 'evidence' / BATCH
        require(state.parent.resolve() == state.parent and not state.exists() and not state.is_symlink(),
                'live_state_already_exists')
    else:
        if args.output is None:
            parser.error('mock mode requires a new --output directory')
        output = (ROOT / args.output).absolute()
        if not output.name.startswith('airline-routing-batch-mock-'):
            parser.error('mock evidence must use an airline-routing-batch-mock-* directory')
    require(output.parent == ROOT / 'evidence' and output.parent.resolve() == output.parent
            and not output.exists() and not output.is_symlink(), 'new_evidence_directory_required')
    if live:
        key = read_live_key(args.local_credential)
    else:
        key = 'offline-routing-batch'
    max_attempts = 2 if args.simulate == 'attempt-cap' else matrix.MAX_ATTEMPTS
    max_cost = matrix.DEFAULT_RESERVATION_MICROUSD if args.simulate == 'cost-cap' else matrix.MAX_COST
    os.umask(0o077)
    for name in ('LANGCHAIN_TRACING', 'LANGCHAIN_TRACING_V2', 'LANGSMITH_TRACING'):
        os.environ[name] = 'false'
    output.mkdir(mode=0o700)
    binding = helpers.sha(Path(__file__).read_bytes())
    write_new(output / 'claim.json', {
        'mode': args.mode, 'batch': BATCH if live else output.name, 'claimed_at_utc': utc_now(),
        'plan_sha256': PLAN_SHA, 'mock_preflight_sha256': MOCK_REPORT_SHA, 'runner_sha256': binding,
        'max_attempts': max_attempts, 'max_cost_microusd': max_cost, 'policy_index': index.metadata(),
        'pricing_preflight': {'date': PRICE_REVIEW_DATE, 'published_model_version': VERIFIED_MODEL_VERSION,
                              'peak_rates_usd_per_million': PEAK_RATES,
                              'official_source': 'https://api-docs.deepseek.com/quick_start/pricing/'},
        'confirmation_or_submit': False, 'automatic_retry': False,
    }, key=key)
    with ExitStack() as stack:
        try:
            if live:
                state.mkdir(mode=0o700)
            else:
                state = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='airline-routing-batch-')))
                stack.enter_context(patch.object(httpx, 'HTTPTransport', side_effect=AssertionError('mock transport required')))
                stack.enter_context(patch.object(socket.socket, 'connect', side_effect=AssertionError('network forbidden')))
            report = run_batch(output, state, inputs, key, mode=args.mode, fault=args.simulate, index=index,
                               max_attempts=max_attempts, max_cost=max_cost)
        except (Exception, KeyboardInterrupt) as error:
            entries = len(tuple(output.glob('attempt-*.json')))
            report = {'status': 'stopped', 'halt_reason': 'setup_or_accounting_error',
                      'error_type': type(error).__name__, 'transport_entries': entries,
                      'real_request_upper_bound': entries if live else 0, 'budget': None}
            try:
                report['budget'] = ProviderBudgetStore.check(state / 'provider.sqlite3',
                    workspace=BATCH if live else matrix.WORKSPACE, max_attempts=max_attempts, max_cost_microusd=max_cost)
            except ProviderBudgetError as ledger_error:
                report['budget_read_error'] = ledger_error.code
    report.update(completed_at_utc=utc_now(), runner_sha256=binding,
                  mock_state_removed=None if live else not state.exists())
    write_new(output / 'report.json', report, key=key)
    print(json.dumps({k: report[k] for k in ('status', 'halt_reason', 'transport_entries', 'real_request_upper_bound')}))
    return 0 if report['status'] == 'executed' else 1


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit('routing batch stopped; inspect the local claim and partial evidence') from None
