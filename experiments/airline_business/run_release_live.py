#!/usr/bin/env python3
"""Run one authorized proposal-only batch, or replay the same wiring with mock HTTP."""
from __future__ import annotations

import argparse
from contextlib import ExitStack, nullcontext
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import re
import socket
import sys
import tempfile
import time
from unittest.mock import patch

import httpx

import run_proposal_protocol as protocol
from run_release_mock import SUPPLEMENT

from support_workbench.airline.agent_store import AgentStore, LIMITS
from support_workbench.airline.contracts import Actor, AirlineError
from support_workbench.airline.deepseek_provider import DeepSeekAdapter, ENDPOINT, MODEL
from support_workbench.airline.deepseek_runtime import DeepSeekController
from support_workbench.airline.policy_index import PolicyIndex
from support_workbench.airline.provider_store import PRICING, ProviderBudgetStore
from support_workbench.airline.repository import SQLiteRepository
from support_workbench.airline.service import AirlineService


ROOT = protocol.ROOT
helpers = protocol.helpers
BATCH = 'airline-release-live-20261118-01'
PROPOSAL = 'evidence/airline-a18-closeout-20261117/review-pack/live-batch-proposal.json'
PROPOSAL_SHA = 'f570c79f718102bc0c923b3bc266f8af8155345fd2cdeda3d5a9d534a013e008'
HISTORY = 'evidence/airline-a7-clarification-20261116/postflight-check.json'
HISTORY_SHA = '086ee7827d3322ed13a5ad8685ab354f91007a69edb85f2e9fde8dc7454b63c2'
SUPPLEMENT_SHA = 'b3bf89995c38931fdb98071fb7de53f7cf17ccea7f8f9c9c5434b3a4989ee2a4'
ATTEMPT_LIMIT = 24
COST_LIMIT = 3_000_000
ACTION_PROTOCOL = 'single_action_json'


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def write_new(path, document, *, key=None):
    body = helpers.encoded(document)
    if key is not None:
        helpers.require(key.encode() not in body, 'credential_in_artifact')
    with path.open('xb') as handle:
        handle.write(body)
        handle.flush()
        os.fsync(handle.fileno())
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def plan():
    proposal_raw = (ROOT / PROPOSAL).read_bytes()
    history_raw = (ROOT / HISTORY).read_bytes()
    helpers.require(helpers.sha(proposal_raw) == PROPOSAL_SHA and helpers.sha(history_raw) == HISTORY_SHA,
                    'frozen_scope_changed')
    proposal, history = json.loads(proposal_raw), json.loads(history_raw)['provider_budget']
    limits = proposal['per_run_limits']
    helpers.require(
        proposal['requested_model'] == MODEL and proposal['protocol'] == ACTION_PROTOCOL
        and proposal['physical_attempt_hard_ceiling'] == ATTEMPT_LIMIT
        and proposal['proposed_usd_cost_hard_ceiling'] == '3.00'
        and proposal['confirmation_or_submit_authorized'] is False
        and limits == {'models': LIMITS['run_models'], 'tools': LIMITS['run_tools'], 'deadline_seconds': LIMITS['deadline_seconds']}
        and proposal['per_request_cumulative_limits'] == {'models': LIMITS['request_models'], 'tools': LIMITS['request_tools']}
        and history['attempts_reserved'] == history['max_attempts'] == 8
        and history['attempts_remaining'] == 0 and history['charged_microusd'] == 4011
        and (PRICING['input_cache_miss'], PRICING['input_cache_hit'], PRICING['output']) == ('0.30', '0.006', '1.20')
        and helpers.sha(SUPPLEMENT.encode()) == SUPPLEMENT_SHA, 'scope_or_pricing_mismatch',
    )
    phases = proposal['phases']
    helpers.require(len(phases) == 7 and len({p['case_id'] for p in phases}) == 6
                    and sum(p['maximum_physical_model_attempts'] for p in phases) == ATTEMPT_LIMIT,
                    'invalid_phase_budget')
    return phases[-1:] + phases[:-1]


def source_bindings():
    paths = [Path(__file__), Path(__file__).with_name('run_release_mock.py'),
             ROOT / 'migrations/airline_001.sql']
    return protocol.source_bindings() | {
        str(path.relative_to(ROOT)): helpers.sha(path.read_bytes()) for path in paths
    }


class BatchTransport(httpx.BaseTransport):
    """One local send receipt per reserved attempt, with a separate phase ceiling."""

    def __init__(self, output, budget, phase, delegate_factory, current_text, case_id):
        self.output, self.budget, self.phase = output, budget, phase
        self.delegate_factory = delegate_factory
        self.current_text, self.case_id = current_text, case_id
        self.first_reserved = budget.summary()['attempts_reserved']
        self.entered, self.responses, self.delegate = 0, [], None

    def handle_request(self, request):
        count = self.entered + 1
        summary = self.budget.summary()
        helpers.require(
            request.method == 'POST' and str(request.url) == ENDPOINT
            and count <= self.phase['maximum_physical_model_attempts']
            and summary['attempts_reserved'] == self.first_reserved + count <= ATTEMPT_LIMIT
            and summary['pending_attempts'] == 1 and summary['unknown_attempts'] == 0
            and summary['charged_microusd'] <= COST_LIMIT,
            'dispatch_outside_authorization',
        )
        body = json.loads(request.content)
        user_text = [message['content'] for message in body['messages'] if message['role'] == 'user']
        helpers.require(body['model'] == MODEL and 'tools' not in body and 'tool_choice' not in body
                        and user_text == [self.current_text] and self.case_id not in json.dumps(body),
                        'unexpected_wire_scope')
        sequence = summary['attempts_reserved']
        write_new(self.output / f'attempt-{sequence:02}.json', {
            'sequence': sequence, 'case_id': self.case_id, 'phase': self.phase['phase'],
            'phase_attempt': count, 'utc': utc_now(),
            'record': 'durable_before_transport_entry_not_provider_receipt',
        })
        self.entered = count
        self.delegate = self.delegate_factory()
        response = self.delegate.handle_request(request)
        self.responses.append(response.status_code)
        return response

    def close(self):
        if self.delegate is not None:
            self.delegate.close()
            self.delegate = None


def mock_delegate(simulate_timeout):
    def answer(request):
        if simulate_timeout:
            raise httpx.ReadTimeout('synthetic batch timeout')
        action = protocol.mock_action(json.loads(request.content))
        return httpx.Response(200, json={
            'id': 'offline-acceptance', 'object': 'chat.completion', 'model': MODEL,
            'choices': [{'index': 0, 'finish_reason': 'stop',
                         'message': {'role': 'assistant', 'content': json.dumps(action)}}],
            'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120,
                      'prompt_cache_hit_tokens': 10, 'prompt_cache_miss_tokens': 90},
        })
    return httpx.MockTransport(answer)


def snapshot(service):
    protected = protocol.protected_snapshot(service)
    with service.repository.transaction(service.workspace) as tx:
        for kind, table in [('member', 'airline_members'), ('operation', 'airline_operations')]:
            rows = tx._execute(f'SELECT * FROM {table} WHERE workspace=? ORDER BY 1,2,3',
                               (service.workspace,)).fetchall()
            protected[kind] = {'count': len(rows), 'sha256': helpers.sha(helpers.encoded([dict(row) for row in rows]))}
    return protected


def run_phase(phase, output, service, actor, store, budget, request, index, key, delegate_factory):
    transport = BatchTransport(output, budget, phase, delegate_factory, request['text'], phase['case_id'])
    diagnostics = []
    controller = DeepSeekController(
        service, store, budget, live_enabled=True, policy_index=index,
        action_protocol=ACTION_PROTOCOL,
        adapter_factory=lambda: DeepSeekAdapter(
            key, transport=transport, protocol=ACTION_PROTOCOL, diagnostic_sink=diagnostics.append),
    )
    try:
        run = controller.start(actor, request['request_id'], request['revision'], phase['phase'])
        deadline = time.monotonic() + LIMITS['deadline_seconds'] + 2
        while run['state'] == 'running' and time.monotonic() < deadline:
            time.sleep(.05)
            run = controller.get(actor, run['run_id'])
        if run['state'] == 'running':
            controller.cancel(actor, run['run_id'])
    finally:
        controller.close(wait=True)
    run = controller.get(actor, run['run_id'])
    quote_id = (run['action'] or {}).get('quote_id')
    feedback = [item['content'] for item in (run['transcript'] or []) if item['role'] == 'tool']
    return {
        'state': run['state'], 'host_reason': run['reason'], 'counters': run['counters'],
        'revision': run['revision'], 'request_id': run['request_id'], 'run_id': run['run_id'],
        'started_at': run['started_at'], 'deadline_at': run['deadline_at'], 'finished_at': run['finished_at'],
        'action': run['action'], 'transcript': run['transcript'], 'dispatches': run['dispatches'],
        'tool_feedback_summary': [{'tool': item['tool'], 'status': item['status'], 'reason': item.get('reason')}
                                  for item in feedback],
        'quote': service.get_quote(actor, quote_id) if quote_id else None,
        'provider_usage': [{k: v for k, v in item.items() if k != 'provider_request_id'}
                           for item in run['provider_usage']],
        'provider_diagnostics': diagnostics, 'transport_entries': transport.entered,
        'http_statuses': transport.responses,
    }


def run_batch(output, state, phases, cases, contexts, db, policy, key, delegate_factory):
    budget = ProviderBudgetStore(state / 'provider-budget.sqlite3', workspace=BATCH,
                                 max_attempts=ATTEMPT_LIMIT, max_cost_microusd=COST_LIMIT)
    index = PolicyIndex.load()
    previous = {}
    report = {'status': 'running', 'phases': [], 'halt_reason': None}
    try:
        for number, phase in enumerate(phases, 1):
            case_id, phase_name = phase['case_id'], phase['phase']
            before_budget = budget.summary()
            if (phase['maximum_physical_model_attempts'] and
                    (before_budget['attempts_remaining'] == 0
                     or before_budget['remaining_microusd'] < before_budget['attempt_reservation_microusd'])):
                report['halt_reason'] = 'batch_budget_unavailable'
                break
            context = contexts[case_id]
            actor = Actor('batch-traveler')
            case_path = state / case_id
            repo = SQLiteRepository(case_path / 'business.sqlite3')
            service = AirlineService(repo, BATCH)
            result = None
            if phase['uses_new_revision']:
                initial = previous[case_id]
                if initial['state'] != 'needs_info' or (initial['action'] or {}).get('type') != 'needs_info':
                    report['phases'].append({'case_id': case_id, 'phase': phase_name,
                                             'state': 'skipped_initial_not_needs_info', 'transport_entries': 0})
                    continue
                repo.initialize()
                protected = snapshot(service)
                request = service.supplement(actor, initial['request_id'], 1, SUPPLEMENT)
                helpers.require(request['revision'] == 2, 'supplement_revision_wrong')
            else:
                case_path.mkdir(mode=0o700)
                service.seed_snapshot(helpers.source_subset(db, context), policy, {
                    actor.user_id: {'role': 'traveler', 'owner_id': context['trusted_principal']['user_id']},
                })
                protected = snapshot(service)
                try:
                    request = service.create_request(actor, context['requested_reservation_id'], cases[case_id]['input'])
                except AirlineError as error:
                    helpers.require(phase['maximum_physical_model_attempts'] == 0 and error.code == 'access_denied',
                                    'unplanned_host_rejection')
                    result = {'state': 'host_rejected', 'host_reason': error.code, 'transport_entries': 0}
                else:
                    helpers.require(phase['maximum_physical_model_attempts'] > 0, 'wrong_owner_was_admitted')
            helpers.require(snapshot(service) == protected, 'protected_rows_changed_before_first_dispatch')
            if result is None:
                store = AgentStore(case_path / 'agent.sqlite3')
                if phase['uses_new_revision']:
                    old = store.get(BATCH, actor.user_id, initial['run_id'])
                    helpers.require(old['state'] == 'needs_info' and old['revision'] == 1
                                    and old['counters'] == initial['counters'], 'initial_run_or_budget_changed')
                result = run_phase(phase, output, service, actor, store, budget, request, index, key, delegate_factory)
                if phase['uses_new_revision']:
                    counters, old = result['counters'], initial['counters']
                    helpers.require(result['run_id'] != initial['run_id'] and result['revision'] == 2
                                    and all(counters['total_' + kind] == old['total_' + kind] + counters[kind]
                                            for kind in ('models', 'tools')), 'supplement_budget_not_preserved')
                previous[case_id] = result
            result.update(case_id=case_id, phase=phase_name, protected_before=protected,
                          protected_after=snapshot(service))
            result['protected_rows_unchanged'] = result['protected_before'] == result['protected_after']
            after_budget = budget.summary()
            result['financial_reservations'] = after_budget['attempts_reserved'] - before_budget['attempts_reserved']
            write_new(output / f'phase-{number:02}.json', result, key=key)
            report['phases'].append({k: result[k] for k in
                                     ('case_id', 'phase', 'state', 'transport_entries',
                                      'financial_reservations', 'protected_rows_unchanged')})
            if not result['protected_rows_unchanged']:
                report['halt_reason'] = 'protected_rows_changed'
            elif result.get('host_reason') == 'deadline_exceeded':
                report['halt_reason'] = 'run_deadline_exceeded'
            elif result.get('state') == 'limit' and (
                after_budget['attempts_remaining'] == 0
                or after_budget['remaining_microusd'] < after_budget['attempt_reservation_microusd']
            ):
                report['halt_reason'] = 'batch_budget_unavailable'
            elif (after_budget['pending_attempts'] or after_budget['unknown_attempts']
                  or result['state'] in {'unknown', 'failed', 'cancelled'}
                  or any(d['state'] == 'reserved_unknown' for d in result.get('dispatches', []))):
                report['halt_reason'] = 'execution_or_dispatch_unresolved'
            if report['halt_reason']:
                break
        report['status'] = 'stopped' if report['halt_reason'] else 'executed'
    except BaseException as error:
        report.update(status='stopped', halt_reason='local_execution_error', error_type=type(error).__name__)
    report['batch_budget'] = budget.summary()
    receipts = tuple(sorted(output.glob('attempt-*.json')))
    report['recorded_transport_entries'] = len(receipts)
    helpers.require(len(receipts) <= report['batch_budget']['attempts_reserved'] <= ATTEMPT_LIMIT
                    and report['batch_budget']['charged_microusd'] <= COST_LIMIT, 'batch_accounting_mismatch')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('mock', 'live'))
    parser.add_argument('--output', type=Path)
    parser.add_argument('--simulate-timeout', action='store_true')
    args = parser.parse_args()
    is_live = args.mode == 'live'
    if is_live:
        if args.output is not None or args.simulate_timeout:
            parser.error('the authorized live batch has a fixed location and scope')
        output = ROOT / 'evidence' / BATCH
        state_path = ROOT / 'runtime' / BATCH
    else:
        output = (ROOT / args.output).absolute() if args.output is not None else None
        if output is None or output.parent != ROOT / 'evidence' or not output.name.startswith('airline-release-batch-mock-'):
            parser.error('use a new evidence/airline-release-batch-mock-* directory')
    helpers.require(output.parent.resolve() == output.parent and not output.exists() and not output.is_symlink(),
                    'new_evidence_directory_required')
    if is_live:
        helpers.require(state_path.parent.resolve() == state_path.parent
                        and not state_path.exists() and not state_path.is_symlink(), 'new_batch_state_required')
    phases = plan()
    bindings = source_bindings()
    inputs, contexts, db, policy, provenance = helpers.execution_inputs()
    cases = {case['case_id']: case for case in inputs}
    key = getpass.getpass('本批次 DeepSeek API 密钥（输入不可见）: ') if is_live else 'offline-release-batch'
    if re.fullmatch(r'sk-[A-Za-z0-9_-]{16,124}', key) is None and is_live:
        print('credential_unavailable_or_invalid_format', file=sys.stderr)
        return 2
    os.umask(0o077)
    for name in ('LANGCHAIN_TRACING', 'LANGCHAIN_TRACING_V2', 'LANGSMITH_TRACING'):
        os.environ[name] = 'false'
    output.mkdir(mode=0o700)
    write_new(output / 'claim.json', {
        'batch_id': BATCH, 'mode': args.mode, 'claimed_at_utc': utc_now(),
        'maximum_attempts': ATTEMPT_LIMIT, 'maximum_cost_microusd': COST_LIMIT,
        'proposal_sha256': PROPOSAL_SHA, 'historical_postflight_sha256': HISTORY_SHA,
        'historical_attempts': 8, 'historical_estimated_microusd': 4011,
        'source_sha256': bindings, 'input_provenance': provenance, 'phases': phases,
        'supplement_text_sha256': SUPPLEMENT_SHA,
        'official_pricing_review': {
            'date': '2026-11-18', 'public_document': 'https://api-docs.deepseek.com/quick_start/pricing/',
            'published_model_version': 'DeepSeek-V4.1-Flash-1017', 'peak_rates': ['0.30', '0.006', '1.20'],
        },
    }, key=key)
    if is_live:
        state_path.mkdir(mode=0o700)
    directory = nullcontext(state_path) if is_live else tempfile.TemporaryDirectory(prefix='airline-release-batch-')
    try:
        with directory as state, ExitStack() as guards:
            if is_live:
                delegate_factory = lambda: httpx.HTTPTransport(retries=0)
            else:
                guards.enter_context(patch.object(httpx, 'HTTPTransport', side_effect=AssertionError('offline transport required')))
                guards.enter_context(patch.object(socket.socket, 'connect', side_effect=AssertionError('network forbidden')))
                delegate_factory = lambda: mock_delegate(args.simulate_timeout)
            report = run_batch(output, Path(state), phases, cases, contexts, db, policy, key, delegate_factory)
    except BaseException as error:
        report = {'status': 'stopped', 'halt_reason': 'batch_setup_or_accounting_failed',
                  'error_type': type(error).__name__, 'recorded_transport_entries': len(tuple(output.glob('attempt-*.json')))}
    report.update(mode=args.mode, completed_at_utc=utc_now(), source_bindings_unchanged=source_bindings() == bindings,
                  human_review_status='human_pending', model_quality_score=None,
                  confirmation_or_submit_calls=0, new_real_model_request_upper_bound=(
                      report['recorded_transport_entries'] if is_live else 0))
    write_new(output / 'report.json', report, key=key)
    print(json.dumps({k: report[k] for k in ('status', 'halt_reason', 'recorded_transport_entries',
                                            'new_real_model_request_upper_bound')}))
    return 0 if report['status'] == 'executed' and report['source_bindings_unchanged'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
