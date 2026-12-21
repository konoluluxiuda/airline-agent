#!/usr/bin/env python3
"""Replay the proposed 006 supplement and one transport failure using only mock HTTP."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from pathlib import Path
import json
import os
import socket
import tempfile
import time
from unittest.mock import patch

import httpx

import run_proposal_protocol as protocol

from support_workbench.airline.agent_store import AgentStore
from support_workbench.airline.contracts import Actor
from support_workbench.airline.deepseek_provider import DeepSeekAdapter
from support_workbench.airline.deepseek_runtime import DeepSeekController
from support_workbench.airline.policy_index import PolicyIndex
from support_workbench.airline.provider_store import ProviderBudgetStore
from support_workbench.airline.repository import SQLiteRepository
from support_workbench.airline.service import AirlineService


ROOT = protocol.ROOT
helpers = protocol.helpers
FOLLOWUP_CASE = 'AIR-BIZ-V1-DEV-006'
TIMEOUT_CASE = 'AIR-BIZ-V1-DEV-001'
# A18-SYNTHETIC-SUPPLEMENT-006-v1 is a simulated user event. It is introduced
# only after the first run ends; neither review labels nor the review pack load.
SUPPLEMENT = (
    '我补充选择将订单 2KC8YP 改为 2024-05-17 的 HAT027，舱位 economy，保持原起终点和两位乘客不变；'
    '收退差使用我已登记的 credit_card_8191674。请先给出完整变更方案和差额，这不是确认办理。'
)


def wait(controller, actor, start):
    run = start
    deadline = time.monotonic() + 15
    while run['state'] == 'running' and time.monotonic() < deadline:
        time.sleep(.02)
        run = controller.get(actor, run['run_id'])
    helpers.require(run['state'] != 'running', 'mock_run_did_not_finish')
    return run


def counter_projection(run):
    return {
        'revision': run['revision'], 'state': run['state'], 'counters': run['counters'],
        'action_type': (run.get('action') or {}).get('type'),
        'tool_feedback': [item['name'] for item in run['transcript'] if item['role'] == 'tool'],
    }


def run_case(case, context, db, policy, *, timeout=False):
    scenario = 'transport_timeout' if timeout else 'clarification_and_supplement'
    workspace = 'release-mock-' + scenario
    actor = Actor('release-mock-traveler')
    mock_events = []
    current_text = case['input']

    def transport(request):
        wire = json.loads(request.content)
        user_text = [message['content'] for message in wire['messages'] if message['role'] == 'user']
        helpers.require(user_text == [current_text] and case['case_id'] not in json.dumps(wire),
                        'wire_user_input_changed_or_case_id_leaked')
        mock_events.append('timeout' if timeout else 'scripted_action')
        if timeout:
            raise httpx.ReadTimeout('offline release transport timeout')
        action = protocol.mock_action(wire)
        return httpx.Response(200, json={
            'id': f'release-mock-{len(mock_events)}',
            'object': 'chat.completion',
            'model': 'deepseek-flash',
            'choices': [{'index': 0, 'finish_reason': 'stop',
                         'message': {'role': 'assistant', 'content': json.dumps(action)}}],
            'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120,
                      'prompt_cache_hit_tokens': 10, 'prompt_cache_miss_tokens': 90},
        })

    with tempfile.TemporaryDirectory(prefix='airline-release-mock-') as directory:
        path = Path(directory)
        service = AirlineService(SQLiteRepository(path / 'business.sqlite3'), workspace)
        service.seed_snapshot(helpers.source_subset(db, context), policy, {
            actor.user_id: {'role': 'traveler', 'owner_id': context['trusted_principal']['user_id']},
        })
        protected_before = protocol.protected_snapshot(service)
        agent_path = path / 'agent.sqlite3'
        budget_path = path / 'synthetic-usage.sqlite3'
        index = PolicyIndex.load()

        def reopen():
            usage = ProviderBudgetStore(budget_path, workspace=workspace)
            controller = DeepSeekController(
                service, AgentStore(agent_path), usage, live_enabled=True, policy_index=index,
                action_protocol='single_action_json',
                adapter_factory=lambda: DeepSeekAdapter(
                    'release-mock-only', protocol='single_action_json',
                    transport=httpx.MockTransport(transport)))
            return controller, usage

        request_id = service.create_request(actor, context['requested_reservation_id'], current_text)['request_id']
        controller, _usage = reopen()
        try:
            first = wait(controller, actor, controller.start(actor, request_id, 1, 'initial'))
        finally:
            controller.close(wait=True)

        info = {'case_id': case['case_id'], 'scenario': scenario, 'initial_run': counter_projection(first)}
        helpers.require(service.get_request(actor, request_id)['quote_id'] is None, 'initial_run_created_quote')
        if not timeout:
            helpers.require(first['state'] == 'needs_info' and first['action']['type'] == 'needs_info'
                            and first['counters'] == {'models': 1, 'tools': 1, 'total_models': 1, 'total_tools': 1},
                            'initial_clarification_failed')
            service.supplement(actor, request_id, 1, SUPPLEMENT)
            current_text += '\n' + SUPPLEMENT

        controller, usage = reopen()
        try:
            if timeout:
                replay = controller.start(actor, request_id, 1, 'initial')
                budget = usage.summary()
                helpers.require(
                    first['state'] == 'unknown' and first['action'] is None
                    and replay['run_id'] == first['run_id'] and replay['state'] == 'unknown'
                    and mock_events == ['timeout'] and budget['attempts_reserved'] == budget['unknown_attempts'] == 1
                    and budget['unresolved_reserved_microusd'] == budget['attempt_reservation_microusd']
                    and [dispatch['state'] for dispatch in first['dispatches']] == ['completed', 'reserved_unknown'],
                    'timeout_was_replayed_delivered_or_refunded',
                )
                info.update(same_run_read_after_reopen=True, synthetic_attempt_still_reserved=True)
            else:
                previous = controller.get(actor, first['run_id'])
                helpers.require(previous['stale'] and previous['action'] is None and previous['transcript'] == []
                                and usage.summary()['attempts_reserved'] == 1, 'revision_fence_failed')
                second = wait(controller, actor, controller.start(actor, request_id, 2, 'supplement'))
                helpers.require(second['state'] == 'proposal_ready' and second['run_id'] != first['run_id']
                                and second['action']['type'] == 'proposal', 'supplement_proposal_missing')
                quote = service.get_quote(actor, second['action']['quote_id'])
                projection = counter_projection(second)
                helpers.require(
                    projection['tool_feedback'] == ['read_reservation', 'search_policy', 'search_flights', 'quote_change']
                    and projection['counters'] == {'models': 4, 'tools': 4, 'total_models': 5, 'total_tools': 5}
                    and usage.summary()['settled_attempts'] == len(mock_events) == 5
                    and quote['proposal']['request_revision'] == 2 and quote['proposal']['delta_cents'] == -17400
                    and quote['status'] == 'awaiting_confirmation', 'supplement_contract_mismatch',
                )
                info.update(supplement_event='A18-SYNTHETIC-SUPPLEMENT-006-v1', new_run=projection,
                            old_delivery_fenced=True, quote_delta_simulated_cents=-17400, quote_status=quote['status'])
        finally:
            controller.close(wait=True)
        helpers.require(protocol.protected_snapshot(service) == protected_before, 'protected_business_rows_changed')
        info.update(protected_business_rows_unchanged=True, mock_http_attempts=len(mock_events))
    helpers.require(not path.exists(), 'temporary_state_remains')
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    output = args.output.absolute()
    if (output.parent != ROOT / 'evidence' or output.parent.resolve() != output.parent
            or not output.name.startswith('airline-release-')):
        parser.error('use a new evidence/airline-release-* directory')
    output.mkdir(mode=0o700)
    for name in ('LANGCHAIN_TRACING', 'LANGCHAIN_TRACING_V2', 'LANGSMITH_TRACING'):
        os.environ[name] = 'false'
    bindings = protocol.source_bindings()
    report = {
        'mode': 'actual_graph_with_scripted_httpx_mock_only',
        'real_provider_calls': 0, 'model_quality_score': None, 'human_review_status': 'human_pending',
        'runner_sha256': helpers.sha(Path(__file__).read_bytes()),
        'source_sha256': bindings,
        'supplement_text_sha256': helpers.sha(SUPPLEMENT.encode()),
    }
    stage = 'prepare'
    try:
        with ExitStack() as offline:
            offline.enter_context(patch.object(httpx, 'HTTPTransport', side_effect=AssertionError('real transport forbidden')))
            offline.enter_context(patch.object(socket.socket, 'connect', side_effect=AssertionError('network forbidden')))
            inputs, contexts, db, policy, provenance = helpers.execution_inputs()
            selected = {item['case_id']: item for item in inputs}
            report['input_provenance'] = provenance
            stage = 'clarification_and_supplement'
            report['cases'] = [run_case(selected[FOLLOWUP_CASE], contexts[FOLLOWUP_CASE], db, policy)]
            stage = 'transport_timeout'
            report['cases'].append(run_case(selected[TIMEOUT_CASE], contexts[TIMEOUT_CASE], db, policy, timeout=True))
        stage = 'source_verification'
        helpers.require(protocol.source_bindings() == bindings, 'executed_source_changed')
    except Exception as error:
        report.update(status='failed', error_type=type(error).__name__, failed_stage=stage)
        helpers.write_new(output / 'report.json', helpers.encoded(report))
        raise
    report['status'] = 'passed'
    helpers.write_new(output / 'report.json', helpers.encoded(report))
    print(json.dumps({'status': report['status'], 'cases': len(report['cases']), 'real_provider_calls': 0}))


if __name__ == '__main__':
    main()
