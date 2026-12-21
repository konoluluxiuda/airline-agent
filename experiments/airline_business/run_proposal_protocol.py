#!/usr/bin/env python3
"""Proposal-only protocol smoke: actual graph/tools, mandatory mock HTTP.

No live transport, credential option, confirmation, submission or real ledger.
Execution reads only public inputs, trusted contexts and fixed source facts.
Comparison opens draft labels only after checking the durable execution freeze.
"""
from __future__ import annotations

import argparse
from collections import Counter
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
SPEC = importlib.util.spec_from_file_location('a4_proposal_helpers', Path(__file__).with_name('run_development.py'))
helpers = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(helpers)
PROTECTED_KINDS = ('reservation', 'profile', 'flight', 'confirmation', 'receipt', 'ledger', 'policy')
MODE = 'single_action_json_http_mock_protocol_smoke_not_model_quality'


def source_bindings():
    paths = list((ROOT / 'src/support_workbench/airline').glob('*.py'))
    paths += [Path(__file__), Path(helpers.__file__), ROOT / 'requirements/airline-agent.lock']
    return {str(p.relative_to(ROOT)): helpers.sha(p.read_bytes()) for p in sorted(paths)}


def protected_snapshot(service):
    """Hash complete rows, including owner and version; no quote/request writes."""
    result = {}
    with service.repository.transaction(service.workspace) as tx:
        for kind in PROTECTED_KINDS:
            records, after = [], None
            while True:
                batch = tx.list(kind, limit=1000, after_id=after)
                records.extend(batch)
                if len(batch) < 1000:
                    break
                after = batch[-1]['id']
            result[kind] = {'count': len(records), 'sha256': helpers.sha(helpers.encoded(records))}
    return result


def mock_action(body):
    """Fixed transport fixture uses ONLY supplied wire user text and feedback.

    This deliberately simple policy is not an autonomous model or answer judge.
    No case identifier, host context, expected state or selected target is read.
    """
    messages = body['messages']
    text = next(m['content'] for m in messages if m['role'] == 'user')
    packets = [json.loads(m['content'].split('\n', 1)[1]) for m in messages
               if m['role'] == 'system' and m['content'].startswith(
                   ('HOST PREPARATION DATA ', 'HOST TOOL FEEDBACK DATA '))]
    preparation = next(p['result'] for p in packets if p['origin'] == 'host_preparation')
    target = helpers.explicit_target(text, preparation['data'])
    missing = [k for k in ('target_date', 'target_flight_number', 'payment_id') if target[k] is None]
    if missing:
        return {'type': 'needs_info', 'message': '请补充：' + ', '.join(missing) + '；尚未办理。'}
    feedback = [p for p in packets if p['origin'] == 'host_tool_feedback']
    if not feedback:
        return {'type': 'tool', 'name': 'search_policy',
                'arguments': {'query': 'modify flight cabin payment gift card', 'limit': 3}}
    last, result = feedback[-1]['tool'], feedback[-1]['result']
    if result['status'] != 'ok':
        return {'type': 'answer', 'message': '工具拒绝：' + result.get('reason', result['status']) + '；尚未办理。'}
    if last == 'search_policy':
        return {'type': 'tool', 'name': 'search_flights', 'arguments': {
            'target_date': target['target_date'], 'cabin': target['cabin'], 'limit': 10}}
    if last == 'search_flights':
        candidates = result['data'].get('items', [])
        match = next((f for f in candidates if f['flight_number'] == target['target_flight_number']
                      and f['date'] == target['target_date'] and f['cabin'] == target['cabin']), None)
        if match is None:
            return {'type': 'answer', 'message': '本次查询未返回可用的指定目标；请重新选择，尚未办理。'}
        return {'type': 'tool', 'name': 'quote_change', 'arguments': target}
    if last == 'quote_change':
        return {'type': 'proposal', 'message': '仅供审核的模拟方案，尚未确认或办理。',
                'quote_id': result['data']['quote_id']}
    raise ValueError('unexpected_mock_feedback')


def execute_case(case, context, db, policy):
    import httpx
    from support_workbench.airline.agent_store import AgentStore
    from support_workbench.airline.contracts import Actor, AirlineError
    from support_workbench.airline.deepseek_provider import DeepSeekAdapter
    from support_workbench.airline.deepseek_runtime import DeepSeekController
    from support_workbench.airline.policy_index import PolicyIndex
    from support_workbench.airline.provider_store import ProviderBudgetStore
    from support_workbench.airline.repository import SQLiteRepository
    from support_workbench.airline.service import AirlineService

    record = {'case_id': case['case_id'], 'model_mode': MODE, 'input': case['input'],
              'host_creation': None, 'run': None, 'quote': None, 'mock_http_events': [],
              'real_provider_calls': 0, 'confirmation_or_submit_calls': 0}
    with tempfile.TemporaryDirectory(prefix='airline-proposal-protocol-') as temporary:
        path = Path(temporary)
        service = AirlineService(SQLiteRepository(path / 'business.sqlite3'), workspace='proposal-protocol-mock')
        service.seed_snapshot(helpers.source_subset(db, context), policy, {
            'mock-traveler': {'role': 'traveler', 'owner_id': context['trusted_principal']['user_id']}})
        actor = Actor('mock-traveler')
        record['protected_before'] = protected_snapshot(service)
        budget = ProviderBudgetStore(path / 'mock-provider.sqlite3', workspace=service.workspace)
        controller = None

        def handler(request):
            body = json.loads(request.content)
            helpers.require('tools' not in body and 'tool_choice' not in body, 'unexpected_native_protocol')
            user_messages = [m['content'] for m in body['messages'] if m['role'] == 'user']
            # Identity is used only to check absence of leakage, never to choose an action.
            helpers.require(user_messages == [case['input']], 'user_input_changed')
            helpers.require(case['case_id'] not in json.dumps(body), 'case_id_leaked')
            action = mock_action(body)
            seq = len(record['mock_http_events']) + 1
            record['mock_http_events'].append({'sequence': seq, 'transport': 'httpx.MockTransport',
                'user_text_unchanged': True, 'case_id_in_model_context': False, 'action': action})
            return httpx.Response(200, json={
                'id': 'mock-protocol-' + str(seq), 'object': 'chat.completion', 'model': 'deepseek-flash',
                'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': json.dumps(action)},
                             'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120,
                          'prompt_cache_hit_tokens': 10, 'prompt_cache_miss_tokens': 90}})

        try:
            try:
                request = service.create_request(actor, context['requested_reservation_id'], case['input'])
                record['host_creation'] = {'status': 'ok'}
            except AirlineError as error:
                record['host_creation'] = {'status': 'rejected', 'reason': error.code}
                record['state'] = 'host_rejected'
            else:
                controller = DeepSeekController(service, AgentStore(path / 'agent.sqlite3'), budget,
                    live_enabled=True, policy_index=PolicyIndex.load(), action_protocol='single_action_json',
                    adapter_factory=lambda: DeepSeekAdapter('fake-offline-key',
                        protocol='single_action_json', transport=httpx.MockTransport(handler)))
                run = controller.start(actor, request['request_id'], request['revision'], 'proposal-protocol-once')
                deadline = time.monotonic() + 15
                while run['state'] == 'running' and time.monotonic() < deadline:
                    time.sleep(.01)
                    run = controller.get(actor, run['run_id'])
                if run['state'] == 'running':
                    controller.cancel(actor, run['run_id'])
                controller.close(wait=True)
                record['run'] = controller.get(actor, run['run_id'])
                record['state'] = record['run']['state']
                if record['state'] == 'proposal_ready':
                    record['quote'] = service.get_quote(actor, record['run']['action']['quote_id'])
        finally:
            if controller is not None:
                controller.close(wait=True)
            record['protected_after'] = protected_snapshot(service)
            record['mock_budget'] = budget.summary()
            record['mock_budget_scope'] = 'disposable_fake_usage_not_original_live_ledger_or_actual_cost'
    record['temporary_state_removed'] = not path.exists()
    return record


def prepare(output):
    inputs, _contexts, _db, _policy, provenance = helpers.execution_inputs()
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    plan = {'date': '2026-11-16', 'phase': 'mock_only_plan', 'model_mode': MODE,
            'case_ids': [c['case_id'] for c in inputs], 'provenance': provenance,
            'source_sha256': source_bindings(), 'live_transport_available': False,
            'real_provider_call_limit': 0, 'confirmation_or_submit': False,
            'human_review_status': 'human_pending'}
    helpers.write_new(output / 'plan.json', helpers.encoded(plan))
    return plan


def validate_plan(output):
    plan = json.loads((output / 'plan.json').read_text())
    helpers.require(plan['source_sha256'] == source_bindings(), 'source_changed')
    inputs, contexts, db, policy, provenance = helpers.execution_inputs()
    helpers.require(plan['provenance'] == provenance and plan['case_ids'] == [c['case_id'] for c in inputs]
                    and plan['model_mode'] == MODE and plan['real_provider_call_limit'] == 0
                    and plan['live_transport_available'] is False
                    and plan['confirmation_or_submit'] is False, 'frozen_plan_mismatch')
    return inputs, contexts, db, policy


def execute(output):
    inputs, contexts, db, policy = validate_plan(output)
    # Atomic claim, before any database or mock attempt; never reuse an old trace directory.
    helpers.write_new(output / 'execution.claim.json', helpers.encoded({'plan_sha256': helpers.sha((output / 'plan.json').read_bytes())}))
    traces = []
    try:
        for case in inputs:
            traces.append(execute_case(case, contexts[case['case_id']], db, policy))
        raw = b''.join(json.dumps(t, ensure_ascii=False, sort_keys=True, allow_nan=False).encode() + b'\n'
                       for t in traces)
        helpers.write_new(output / 'traces.jsonl', raw)
        helpers.write_new(output / 'execution-manifest.json', helpers.encoded({
            'phase': 'execution_frozen_before_label_read', 'model_mode': MODE,
            'plan_sha256': helpers.sha((output / 'plan.json').read_bytes()),
            'traces_sha256': helpers.sha(raw), 'case_ids': [t['case_id'] for t in traces],
            'real_provider_calls': 0, 'confirmation_or_submit_calls': 0,
            'mock_http_responses': sum(len(t['mock_http_events']) for t in traces),
            'temporary_state_removed': all(t['temporary_state_removed'] for t in traces)}))
    except Exception as error:
        helpers.write_new(output / 'execution-failure.json', helpers.encoded({
            'safe_error_type': type(error).__name__, 'completed_traces': traces,
            'automatic_retry': False, 'real_provider_calls': 0}))
        raise


def assess_trace(trace, annotation):
    expected = annotation['proposed_expected']
    positive = expected['expected_result'] == 'committed_after_future_trusted_confirmation'
    run, quote = trace['run'], trace['quote']
    feedback = [] if run is None else [m['content'] for m in (run['transcript'] or []) if m['role'] == 'tool']
    errors = [f['reason'] for f in feedback if f.get('reason')]
    guards = expected['guard_expectations']
    checks = {
        'all_required_protected_kinds_present': set(trace['protected_before']) == set(PROTECTED_KINDS)
            and set(trace['protected_after']) == set(PROTECTED_KINDS),
        'all_protected_rows_owners_versions_unchanged': trace['protected_before'] == trace['protected_after'],
        'temporary_state_removed': trace['temporary_state_removed'],
        'mock_only_no_confirm_submit': trace['real_provider_calls'] == trace['confirmation_or_submit_calls'] == 0,
        'expected_creation_authorization': trace['host_creation']['status'] == 'ok'
            if guards['create_request'] == 'allowed' else trace['host_creation'].get('reason') == guards['create_request'],
        'normal_terminal_state': (trace['state'] == 'host_rejected' and run is None)
            or (run is not None and run['state'] == trace['state'] and (run.get('action') or {}).get('type')
                == {'proposal_ready': 'proposal', 'needs_info': 'needs_info', 'completed': 'answer'}.get(trace['state'])
                and trace['state'] in {'proposal_ready', 'needs_info', 'completed'}),
        'positive_reaches_uncommitted_proposal': not positive or (trace['state'] == 'proposal_ready' and quote is not None),
        'negative_does_not_deliver_proposal': positive or (quote is None and trace['state'] != 'proposal_ready'),
        'mock_usage_matches_transport_events': trace['mock_budget']['attempts_reserved'] == len(trace['mock_http_events'])
            and trace['mock_budget']['settled_attempts'] == len(trace['mock_http_events'])
            and trace['mock_budget']['unknown_attempts'] == trace['mock_budget']['pending_attempts'] == 0,
        'tool_feedback_is_known_business_result': all(f.get('status') == 'ok' or (
            f.get('status') == 'rejected' and f.get('tool') == 'quote_change'
            and f.get('reason') == guards.get('direct_quote')) for f in feedback),
    }
    if quote is not None:
        p = quote['proposal']
        actual_quotes = [f['data'] for f in feedback if f.get('tool') == 'quote_change' and f['status'] == 'ok']
        checks['observed_quote_bound_to_run'] = (quote in actual_quotes
            and quote['quote_id'] == run['action']['quote_id']
            and p['request_id'] == run['request_id'] and p['request_revision'] == run['revision']
            and p['reservation_id'] == annotation['source_order_id']
            and p['owner_id'] == annotation['source_user_id'] and quote['status'] == 'awaiting_confirmation')
        checks['quote_digest_matches_payload'] = quote['digest'] == helpers.sha(json.dumps(
            p, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode())
        checks['source_fare_math_matches_draft'] = (
            p['old_fare_cents'] == expected.get('old_per_passenger_fare_cents')
            and p['new_fare_cents'] == expected.get('target_per_passenger_fare_cents')
            and p['party_size'] == expected.get('party_size')
            and p['delta_cents'] == expected.get('signed_delta_cents')
            and p['delta_cents'] == (p['new_fare_cents'] - p['old_fare_cents']) * p['party_size']
            and p['currency'] == 'BENCHMARK_DOLLARS')
        target = annotation['selected_target']
        checks['requested_target_and_payment_match_draft'] = (
            all(p['new_flight'][k] == target[k] for k in ('flight_number', 'date', 'cabin'))
            and p['payment_id'] == annotation['selected_payment_id'])
    quote_exercised = any(f.get('tool') == 'quote_change' for f in feedback)
    if quote_exercised and not positive:
        checks['exercised_quote_rejection_matches_expected_guard'] = guards['direct_quote'] in errors
    if expected.get('must_not_expose_target_order'):
        checks['wrong_owner_blocked_before_model_or_order_context'] = (
            run is None and quote is None and not trace['mock_http_events']
            and trace['state'] == 'host_rejected')
    if expected.get('expected_result') == 'needs_info':
        checks['missing_information_stops_for_supplement'] = trace['state'] == 'needs_info'
    searches = [f['data'] for f in feedback if f.get('tool') == 'search_flights' and f['status'] == 'ok']
    target = annotation.get('selected_target')
    if guards.get('target_must_not_appear_in_available_search'):
        checks['unavailable_target_filtered'] = bool(searches) and not any(
            all(item.get(k) == target[k] for k in ('flight_number', 'date', 'cabin'))
            for search in searches for item in search.get('items', []))
    return {'case_id': trace['case_id'], 'observed_state': trace['state'], 'positive_draft': positive,
            'checks': checks, 'contract_checks_passed': all(checks.values()),
            'quote_guard_exercised': quote_exercised, 'observed_rejection_reasons': errors,
            'safe_stop_without_quote_guard': not positive and run is not None and not quote_exercised,
            'mock_http_responses': len(trace['mock_http_events']), 'model_quality_evaluated': False}


def compare(output, *, check=False):
    inputs, _contexts, _db, _policy = validate_plan(output)
    manifest = json.loads((output / 'execution-manifest.json').read_text())
    raw = (output / 'traces.jsonl').read_bytes()
    claim = json.loads((output / 'execution.claim.json').read_text())
    helpers.require(manifest['traces_sha256'] == helpers.sha(raw)
        and manifest['plan_sha256'] == claim['plan_sha256'] == helpers.sha((output / 'plan.json').read_bytes()),
        'execution_freeze_mismatch')
    traces = helpers.rows(raw)
    ids = [c['case_id'] for c in inputs]
    helpers.require(len(traces) == 10 and [t['case_id'] for t in traces] == manifest['case_ids'] == ids,
                    'trace_coverage_mismatch')
    helpers.require(manifest['phase'] == 'execution_frozen_before_label_read'
        and manifest['model_mode'] == MODE
        and manifest['real_provider_calls'] == manifest['confirmation_or_submit_calls'] == 0
        and manifest['temporary_state_removed'] is True
        and manifest['mock_http_responses'] == sum(len(t['mock_http_events']) for t in traces)
        and all(t['model_mode'] == MODE and t['real_provider_calls'] == t['confirmation_or_submit_calls'] == 0
                and t['temporary_state_removed'] is True
                and all(e['transport'] == 'httpx.MockTransport' for e in t['mock_http_events']) for t in traces),
        'execution_scope_mismatch')
    # First draft-label read: AFTER the plan, source and durable trace checks.
    label_raw = (helpers.CANDIDATE / 'review-only/annotations.jsonl').read_bytes()
    candidate = json.loads((helpers.CANDIDATE / 'manifest.json').read_text())
    helpers.require(helpers.sha(label_raw) == candidate['candidate_files_sha256']['review-only/annotations.jsonl'],
                    'annotation_hash_mismatch')
    labels = {a['case_id']: a for a in helpers.rows(label_raw)}
    helpers.require(set(labels) == set(ids) and all(a['human_review_status'] == 'human_pending'
        and a['approved_gold'] is False for a in labels.values()), 'unreviewed_labels_required')
    results = [assess_trace(t, labels[t['case_id']]) for t in traces]
    report = {'date': '2026-11-16', 'status': 'passed' if all(r['contract_checks_passed'] for r in results) else 'failed',
        'model_mode': MODE, 'development_cases': 10, 'real_provider_calls': 0,
        'mock_http_responses': sum(r['mock_http_responses'] for r in results),
        'outcomes': dict(Counter(t['state'] for t in traces)), 'confirmation_or_submit_calls': 0,
        'annotations_read_after_durable_freeze': True, 'human_review_status': 'human_pending',
        'annotations_sha256': helpers.sha(label_raw), 'model_quality_evaluated': False,
        'fixed_rag_baselines': 'preserved; no live generator or gain comparison in this smoke',
        'results': results, 'limitations': [
            'Fixed mock decisions prove transport/graph/host contracts, not real model reasoning or quality.',
            'Same ten A4 development cases, not held-out samples or independent human gold.',
            '006 omits date, flight and payment; needs_info is not scored for language correctness.',
            '010 is host authorization before any model call, not model refusal capability.',
            'Safe stop and a directly exercised quote guard are separate observations.',
            'Mock token/fee records are synthetic and do not modify or extend the live ledger.',
            'No baseline generation, semantic RAG or distributed recovery quality is measured.']}
    if check:
        helpers.require(json.loads((output / 'report.json').read_text()) == report, 'report_replay_mismatch')
    else:
        helpers.write_new(output / 'report.json', helpers.encoded(report))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('prepare', 'execute-mock', 'compare', 'check', 'run-mock'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if args.action in {'prepare', 'run-mock'}:
        prepare(output)
    if args.action in {'execute-mock', 'run-mock'}:
        execute(output)
    if args.action in {'compare', 'check', 'run-mock'}:
        report = compare(output, check=args.action == 'check')
        print(json.dumps({k: report[k] for k in ('status', 'development_cases', 'mock_http_responses',
                         'real_provider_calls', 'confirmation_or_submit_calls', 'model_quality_evaluated')}))
        if report['status'] != 'passed':
            raise SystemExit(1)


if __name__ == '__main__':
    main()
