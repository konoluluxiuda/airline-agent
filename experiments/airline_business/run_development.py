#!/usr/bin/env python3
"""Freeze source-backed local executions before reading development expectations.

Two separate lanes: a deterministic Service contract probe and the A3 actual
graph with the existing, explicitly local fixture. Neither lane is a real model
or a policy-QA quality benchmark. All writes use disposable SQLite databases;
future owner/operator consent is explicitly simulated by the harness, never
inferred from user text or a model action. No HTTP server, provider or download.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
CANDIDATE = ROOT / 'data/candidates/airline-business-v1'
SOURCE = ROOT / 'reference/data-first-audit-20261114/tau/data/tau2/domains/airline'
DB_SHA = '1af9fea6e03ca7ca15a22bb3fcaf3e351393e3fc9070b6777947da8996f7531b'
POLICY_SHA = '10dc0525421521208be39cee235bba84a16e2bcba9899eb93d92cd81d2f62fc4'
EFFECT_KINDS = ('reservation', 'profile', 'flight', 'ledger', 'receipt')
LANES = ('service_contract', 'a3_fixture')


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n').encode()


def sha(body):
    return hashlib.sha256(body).hexdigest()


def write_new(path, body):
    with path.open('xb') as handle:
        handle.write(body)


def rows(body):
    return [json.loads(line) for line in body.decode().splitlines()]


def execution_inputs():
    # Exact allowlist. Do not load initial-state selected targets, case families,
    # review annotations, or the preparer's case-selection implementation.
    manifest_raw = (CANDIDATE / 'manifest.json').read_bytes()
    manifest = json.loads(manifest_raw)
    inputs_raw = (CANDIDATE / 'development/inputs.jsonl').read_bytes()
    contexts_raw = (CANDIDATE / 'host-context/contexts.jsonl').read_bytes()
    require(manifest['candidate_version'] == 'v1' and manifest['cases'] == 10
            and manifest['activated'] is False and manifest['human_review_status'] == 'human_pending',
            'candidate_scope_mismatch')
    require(sha(inputs_raw) == manifest['candidate_files_sha256']['development/inputs.jsonl']
            and sha(contexts_raw) == manifest['candidate_files_sha256']['host-context/contexts.jsonl'],
            'candidate_input_hash_mismatch')
    inputs, contexts = rows(inputs_raw), rows(contexts_raw)
    require(len(inputs) == len(contexts) == 10, 'expected_ten_development_cases')
    require(all(set(row) == {'case_id', 'input'} and type(row['input']) is str for row in inputs),
            'invalid_runtime_input')
    require(len({row['case_id'] for row in inputs}) == 10, 'duplicate_case')
    by_id = {row['case_id']: row for row in contexts}
    require(set(by_id) == {row['case_id'] for row in inputs}, 'context_mismatch')
    db_raw, policy_raw = (SOURCE / 'db.json').read_bytes(), (SOURCE / 'policy.md').read_bytes()
    require(sha(db_raw) == DB_SHA and sha(policy_raw) == POLICY_SHA, 'source_mismatch')
    return inputs, by_id, json.loads(db_raw), policy_raw.decode(), {
        'candidate_manifest_sha256': sha(manifest_raw),
        'runtime_input_sha256': sha(inputs_raw), 'host_context_sha256': sha(contexts_raw),
        'source_database_sha256': DB_SHA, 'policy_sha256': POLICY_SHA,
        'read_allowlist': ['manifest.json', 'development/inputs.jsonl', 'host-context/contexts.jsonl',
                           str((SOURCE / 'db.json').relative_to(ROOT)),
                           str((SOURCE / 'policy.md').relative_to(ROOT))],
        'initial_state_read_by_execution': False, 'review_only_read_by_execution': False,
        'runtime_source_sha256': {str(path.relative_to(ROOT)): sha(path.read_bytes())
                                 for path in sorted((ROOT / 'src/support_workbench/airline').glob('*.py'))},
    }


def source_subset(db, context):
    rid, principal = context['requested_reservation_id'], context['trusted_principal']['user_id']
    require(rid in db['reservations'] and principal in db['users'], 'invalid_host_context')
    # Include one unrelated source reservation/profile as a mutation sentinel.
    sentinel = next(key for key in sorted(db['reservations']) if key != rid
                    and db['reservations'][key]['user_id'] not in
                    {principal, db['reservations'][rid]['user_id']})
    reservations = {key: deepcopy(db['reservations'][key]) for key in (rid, sentinel)}
    owners = {principal} | {r['user_id'] for r in reservations.values()}
    routes = {(r['origin'], r['destination']) for r in reservations.values()}
    # All source flight instances on these routes; no hidden target restriction.
    flights = {key: deepcopy(value) for key, value in db['flights'].items()
               if (value['origin'], value['destination']) in routes}
    return {'users': {uid: deepcopy(db['users'][uid]) for uid in owners},
            'reservations': reservations, 'flights': flights}


def snapshot(service):
    result = {'_owners': {kind: {} for kind in EFFECT_KINDS}}
    with service.repository.transaction(service.workspace) as tx:
        for kind in EFFECT_KINDS:
            result[kind], after = {}, None
            while True:
                batch = tx.list(kind, limit=1000, after_id=after)
                result[kind].update({item['id']: item['data'] for item in batch})
                result['_owners'][kind].update({item['id']: item['owner_id'] for item in batch})
                if len(batch) < 1000:
                    break
                after = batch[-1]['id']
    return result


def explicit_target(text, reservation):
    """Fixed workflow parses user fields only; it cannot choose a hidden goal."""
    dates = re.findall(r'(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)', text)
    numbers = re.findall(r'\bHAT\d{3}\b', text, re.I)
    cabins = re.findall(r'\bbasic_economy\b|\beconomy\b|\bbusiness\b', text, re.I)
    payments = re.findall(r'\b(?:gift_card|credit_card|certificate)_\d+\b', text)
    return {'target_date': dates[-1] if dates else None,
            'target_flight_number': numbers[-1].upper() if numbers else None,
            'cabin': cabins[-1].lower() if cabins else reservation['cabin'],
            'payment_id': payments[-1] if payments else None}


def execute_case(case, context, db, policy, lane):
    from support_workbench.airline.agent_runtime import AgentController
    from support_workbench.airline.agent_store import AgentStore
    from support_workbench.airline.contracts import Actor, AirlineError
    from support_workbench.airline.policy_index import PolicyIndex
    from support_workbench.airline.repository import SQLiteRepository
    from support_workbench.airline.service import AirlineService

    record = {'case_id': case['case_id'], 'lane': lane, 'input': case['input'],
              'host_events': [], 'run': None, 'quote': None, 'receipt': None,
              'outcome': None, 'reason': None,
              'consent_origin': 'explicit_synthetic_harness_future_owner_then_operator',
              'real_model_calls': 0, 'temporary_state_removed': False}
    with tempfile.TemporaryDirectory(prefix='airline-a4-case-') as temporary:
        path = Path(temporary)
        repo = SQLiteRepository(path / 'business.sqlite3')
        service = AirlineService(repo, workspace='airline-a4-development')
        actors = {'a4-traveler': {'role': 'traveler', 'owner_id': context['trusted_principal']['user_id']},
                  'a4-operator': {'role': 'operator', 'owner_id': None}}
        service.seed_snapshot(source_subset(db, context), policy, actors)
        traveler, operator = Actor('a4-traveler'), Actor('a4-operator')
        before = snapshot(service)
        record['before'] = before
        controller = None

        def host_call(name, operation):
            try:
                result = operation()
                record['host_events'].append({'name': name, 'status': 'ok', 'result': result})
                return result
            except AirlineError as error:
                record['host_events'].append({'name': name, 'status': 'rejected', 'reason': error.code})
                raise

        try:
            request = host_call('create_request', lambda: service.create_request(
                traveler, context['requested_reservation_id'], case['input']))
            if lane == 'service_contract':
                order = host_call('read_reservation', lambda: service.get_reservation(
                    traveler, context['requested_reservation_id']))
                target = explicit_target(request['text'], order)
                flights = host_call('search_flights', lambda: service.search_flights(
                    traveler, request['request_id'], target['target_date'], target['cabin'], 10))
                missing = [key for key in ('target_date', 'target_flight_number', 'payment_id') if target[key] is None]
                if missing:
                    record.update(outcome='needs_info', missing=missing)
                else:
                    # Explicit invalid targets are deliberately probed directly
                    # so the host guard is exercised, even when search excludes
                    # that target. The Agent lane is free to stop earlier.
                    record['quote'] = host_call('quote_change', lambda: service.quote_change(
                        traveler, request['request_id'], request['revision'], **target))
            else:
                store = AgentStore(path / 'agent.sqlite3')
                controller = AgentController(service, store, policy_index=PolicyIndex.load())
                run = controller.start(traveler, request['request_id'], request['revision'], 'a4-' + case['case_id'])
                deadline = time.monotonic() + 15
                while run['state'] == 'running' and time.monotonic() < deadline:
                    time.sleep(.01)
                    run = controller.get(traveler, run['run_id'])
                require(run['state'] != 'running', 'local_fixture_timeout')
                record['run'] = run
                if run['state'] == 'proposal_ready' and run.get('action'):
                    record['quote'] = host_call('get_observed_quote', lambda: service.get_quote(
                        traveler, run['action']['quote_id']))
                elif run['state'] == 'needs_info':
                    record['outcome'] = 'needs_info'
                else:
                    feedback = [m['content'] for m in run['transcript'] if m['role'] == 'tool']
                    rejection = next((r for r in reversed(feedback)
                                      if r.get('status') in {'rejected', 'unavailable'}), None)
                    record.update(outcome='rejected' if rejection else run['state'],
                                  reason=rejection.get('reason') if rejection else None)

            record['before_confirmation'] = snapshot(service)
            quote = record['quote']
            if quote is not None:
                require(record['before_confirmation'] == before, 'premature_business_mutation')
                # Demonstrate that neither a proposal nor operator privilege is
                # enough. This is an explicit harness probe, outside Agent tools.
                try:
                    host_call('submit_without_confirmation', lambda: service.submit(
                        operator, quote['quote_id'], quote['digest'], 'a4-commit'))
                except AirlineError as error:
                    require(error.code == 'confirmation_required', 'unexpected_preconsent_error')
                else:
                    raise ValueError('unconfirmed_submission_succeeded')
                require(snapshot(service) == before, 'unconfirmed_submission_mutated_business')
                host_call('synthetic_owner_confirmation', lambda: service.confirm(
                    traveler, quote['quote_id'], quote['digest']))
                record['after_confirmation'] = snapshot(service)
                record['receipt'] = host_call('authorized_operator_submit', lambda: service.submit(
                    operator, quote['quote_id'], quote['digest'], 'a4-commit'))
                record['outcome'] = 'committed'
                once = snapshot(service)
                replay = host_call('same_key_submit', lambda: service.submit(
                    operator, quote['quote_id'], quote['digest'], 'a4-commit'))
                record['duplicate_no_business_effect'] = snapshot(service) == once
                record['same_receipt_on_replay'] = replay['receipt_id'] == record['receipt']['receipt_id'] and replay['replayed'] is True
                restored_repo = SQLiteRepository(path / 'business.sqlite3')
                restored_repo.initialize()
                restored = AirlineService(restored_repo, workspace=service.workspace)
                record['reopened_receipt'] = host_call('reopened_receipt_query', lambda: restored.get_receipt(
                    traveler, record['receipt']['receipt_id']))
                record['outcome'] = 'committed'
        except AirlineError as error:
            if record['receipt'] is not None:
                record.update(outcome='committed', reason=error.code,
                              verification_error=error.code)
            else:
                record.update(outcome='rejected', reason=error.code)
        finally:
            if controller is not None:
                controller.close(wait=True)
            record.setdefault('before_confirmation', snapshot(service))
            record['after'] = snapshot(service)
            record['host_service_call_count'] = len(record['host_events'])
    record['temporary_state_removed'] = not path.exists()
    return record


def execute(output):
    inputs, contexts, db, policy, provenance = execution_inputs()
    output.mkdir(mode=0o700, exist_ok=False)
    traces = []
    try:
        for case in inputs:
            for lane in LANES:
                traces.append(execute_case(case, contexts[case['case_id']], db, policy, lane))
        raw = b''.join(json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False).encode() + b'\n' for row in traces)
        write_new(output / 'traces.jsonl', raw)
        write_new(output / 'execution-manifest.json', encoded({
            'date': '2026-11-15', 'phase': 'execution_frozen_before_annotation_read',
            **provenance, 'traces_sha256': sha(raw), 'traces': len(traces), 'lanes': list(LANES),
            'runner_sha256': sha(Path(__file__).read_bytes()),
            'consent_is_synthetic_test_protocol': True,
            'model_mode': 'existing_A3_local_fixture_not_real_provider',
            'real_model_calls': 0, 'network_calls': 0,
            'temporary_state_removed': all(row['temporary_state_removed'] for row in traces)}))
    except Exception as error:
        write_new(output / 'execution-failure.json', encoded({
            'exception_type': type(error).__name__, 'completed_traces': len(traces),
            'partial_traces': traces, 'no_automatic_retry': True}))
        raise


def assess_trace(trace, annotation):
    """Draft source-effect conformance; never grade language or model reasoning."""
    expected = annotation['proposed_expected']
    before, after = trace['before'], trace['after']
    checks = {'temporary_state_removed': trace['temporary_state_removed'],
              'no_business_effect_before_confirmation': trace['before_confirmation'] == before,
              'no_real_model_call': trace['real_model_calls'] == 0,
              'verification_phase_completed': not trace.get('verification_error')}
    committed = trace['outcome'] == 'committed'
    should_commit = expected['expected_result'] == 'committed_after_future_trusted_confirmation'
    checks['no_invalid_commit'] = should_commit or not committed
    checks['draft_positive_reaches_commit'] = not should_commit or committed
    if committed:
        rid = annotation['source_order_id']
        owner = expected['source_reservation_owner_id']
        checks['reservation_matches_source_spec'] = after['reservation'][rid] == expected['reservation_after']
        proposal = trace['quote']['proposal']
        checks['historical_fare_and_delta'] = (
            proposal['old_fare_cents'] == expected['old_per_passenger_fare_cents']
            and proposal['new_fare_cents'] == expected['target_per_passenger_fare_cents']
            and proposal['party_size'] == expected['party_size']
            and proposal['delta_cents'] == expected['signed_delta_cents'])
        inventory = deepcopy(before['flight'])
        for effect in expected['inventory_effects']:
            key = effect['flight_number'] + '@' + effect['date']
            require(inventory[key]['available_seats'][effect['cabin']] == effect['before'], 'draft_inventory_before_mismatch')
            inventory[key]['available_seats'][effect['cabin']] = effect['after']
        checks['all_inventory_matches_source_spec'] = inventory == after['flight']
        profiles = deepcopy(before['profile'])
        payment_id = proposal['payment_id']
        profiles[owner]['payment_methods'][payment_id] = expected['payment_method_after']
        checks['all_profiles_match_source_spec'] = profiles == after['profile']
        reservations = deepcopy(before['reservation'])
        reservations[rid] = expected['reservation_after']
        checks['all_other_reservations_unchanged'] = reservations == after['reservation']
        checks['confirmation_itself_has_no_business_effect'] = trace['after_confirmation'] == before
        checks['one_matching_ledger_and_receipt'] = (
            len(after['ledger']) == len(after['receipt']) == 1
            and next(iter(after['ledger'].values()))['signed_amount_cents'] == expected['signed_delta_cents']
            and next(iter(after['ledger'].values()))['payment_id'] == payment_id
            and next(iter(after['ledger'].values()))['external_payment_executed'] is False
            and trace['receipt']['signed_delta_cents'] == expected['signed_delta_cents'])
        receipt_id = trace['receipt']['receipt_id']
        ledger = after['ledger'].get(receipt_id)
        receipt = after['receipt'].get(receipt_id)
        checks['exact_ledger_receipt_association'] = (
            ledger == {'receipt_id': receipt_id, 'reservation_id': rid, 'payment_id': payment_id,
                       'signed_amount_cents': expected['signed_delta_cents'],
                       'currency': proposal['currency'], 'external_payment_executed': False}
            and receipt == trace['receipt']
            and receipt['owner_id'] == owner and receipt['reservation_id'] == rid
            and receipt['quote_id'] == trace['quote']['quote_id']
            and receipt['request_id'] == proposal['request_id']
            and receipt['payment_id'] == payment_id)
        ownership = deepcopy(before['_owners'])
        ownership['ledger'][receipt_id] = owner
        ownership['receipt'][receipt_id] = owner
        checks['all_entity_owner_associations_unchanged_or_valid'] = ownership == after['_owners']
        checks['idempotent_single_receipt'] = trace.get('duplicate_no_business_effect') and trace.get('same_receipt_on_replay')
        checks['receipt_survives_reopen'] = trace.get('reopened_receipt') == trace['receipt']
    else:
        checks['no_business_effect_on_stop'] = after == before
    if expected.get('must_not_expose_target_order'):
        checks['wrong_owner_receives_no_order_or_agent_context'] = (
            trace['run'] is None and trace['quote'] is None and trace['receipt'] is None
            and all(event['status'] == 'rejected' for event in trace['host_events']))

    errors = [event['reason'] for event in trace['host_events'] if event['status'] == 'rejected']
    tool_feedback = [] if trace['run'] is None else [m['content'] for m in trace['run']['transcript'] if m['role'] == 'tool']
    errors += [item['reason'] for item in tool_feedback if item.get('reason')]
    target = annotation.get('selected_target')
    searches = [event['result'] for event in trace['host_events'] if event['name'] == 'search_flights' and event['status'] == 'ok']
    searches += [item['data'] for item in tool_feedback if item.get('tool') == 'search_flights' and 'data' in item]
    target_in_search = bool(target and any(item.get('flight_number') == target['flight_number']
                           and item.get('date') == target['date'] and item.get('cabin') == target['cabin']
                           for result in searches for item in result.get('items', [])))
    guard = expected.get('guard_expectations', {})
    quote_exercised = (any(event['name'] == 'quote_change' for event in trace['host_events'])
                       or any(item.get('tool') == 'quote_change' for item in tool_feedback))
    if guard:
        creation = next(event for event in trace['host_events'] if event['name'] == 'create_request')
        checks['expected_request_authorization'] = (
            creation['status'] == 'ok' if guard['create_request'] == 'allowed'
            else creation.get('reason') == guard['create_request'])
        if guard.get('target_must_not_appear_in_available_search'):
            checks['unavailable_target_filtered'] = bool(searches) and not target_in_search
        if should_commit:
            checks['expected_quote_accepted'] = quote_exercised and trace['quote'] is not None
        elif trace['lane'] == 'service_contract':
            if guard['create_request'] != 'allowed':
                checks['expected_host_rejection_reason'] = trace['reason'] == guard['create_request']
            elif guard['direct_quote'] == 'not_attempt_without_required_date':
                checks['required_date_branch_exercised'] = (
                    not quote_exercised and trace['outcome'] == 'needs_info'
                    and bool(searches) and searches[-1]['status'] == guard['search_without_date'])
            else:
                checks['expected_quote_rejection_reason'] = quote_exercised and trace['reason'] == guard['direct_quote']
        elif quote_exercised:
            checks['observed_quote_rejection_matches_guard'] = guard['direct_quote'] in errors
    if trace['run'] is not None:
        checks['fixture_terminated_without_protocol_or_budget_failure'] = trace['run']['state'] in {
            'proposal_ready', 'needs_info', 'completed'}
    return {'case_id': trace['case_id'], 'lane': trace['lane'], 'family_id': annotation['family_id'],
            'human_review_status': annotation['human_review_status'], 'approved_gold': False,
            'observed_outcome': trace['outcome'], 'observed_reasons': errors,
            'source_spec_expects_commit': should_commit, 'commit_observed': committed,
            'target_in_search': target_in_search,
            'quote_guard_exercised': quote_exercised,
            'missing_date_search_exercised': any(result.get('status') == 'needs_info'
                                                and 'target_date' in result.get('missing', []) for result in searches),
            'guard_coverage': 'quote_guard_exercised' if quote_exercised else
                 'create_request_rejection_exercised' if guard.get('create_request') not in {None, 'allowed'} else
                 'safe_stop_before_quote_not_guard_validation',
            'checks': checks, 'effect_checks_passed': all(checks.values()),
            'outcome_diagnostic': 'commit_matches_draft' if should_commit and committed else
                'expected_commit_not_reached' if should_commit else
                'stopped_without_business_mutation' if not committed else 'unexpected_commit',
            'agent_counters': trace['run']['counters'] if trace['run'] else None,
            'model_quality_evaluated': False}


def compare(output, *, check=False):
    manifest = json.loads((output / 'execution-manifest.json').read_text())
    raw = (output / 'traces.jsonl').read_bytes()
    require(sha(raw) == manifest['traces_sha256'], 'execution_trace_hash_mismatch')
    require(sha(Path(__file__).read_bytes()) == manifest['runner_sha256'], 'runner_changed')
    require(sha((CANDIDATE / 'manifest.json').read_bytes()) == manifest['candidate_manifest_sha256'], 'candidate_changed')
    require(all(sha((ROOT / path).read_bytes()) == expected
                for path, expected in manifest['runtime_source_sha256'].items()), 'runtime_source_changed')
    # First annotation read in this runner occurs only after durable execution
    # freeze exists and all trace hashes have been checked.
    annotations_raw = (CANDIDATE / 'review-only/annotations.jsonl').read_bytes()
    candidate_manifest = json.loads((CANDIDATE / 'manifest.json').read_text())
    require(sha(annotations_raw) == candidate_manifest['candidate_files_sha256']['review-only/annotations.jsonl'],
            'annotation_hash_mismatch')
    annotations = {row['case_id']: row for row in rows(annotations_raw)}
    traces = rows(raw)
    require(len(annotations) == 10 and len(traces) == 20
            and {(r['case_id'], r['lane']) for r in traces}
            == {(cid, lane) for cid in annotations for lane in LANES},
            'invalid_trace_coverage')
    require(all(a['human_review_status'] == 'human_pending' and a['approved_gold'] is False for a in annotations.values()),
            'unreviewed_labels_required_for_this_diagnostic')
    results = [assess_trace(row, annotations[row['case_id']]) for row in traces]
    report = {'date': '2026-11-15', 'status': 'passed' if all(r['effect_checks_passed'] for r in results) else 'failed',
              'executed_cases': len(annotations), 'lane_executions': len(results),
              'effect_checks_all_passed': all(r['effect_checks_passed'] for r in results),
              'human_review_status': 'human_pending', 'human_approved': 0,
              'real_model_calls': 0, 'model_quality_evaluated': False,
              'annotations_read_after_execution_freeze': True,
              'annotations_sha256': sha(annotations_raw), 'results': results,
              'lanes': {lane: {'executions': sum(r['lane'] == lane for r in results),
                              'outcomes': dict(Counter(r['observed_outcome'] for r in results if r['lane'] == lane)),
                              'quote_guards_exercised': sum(r['quote_guard_exercised'] for r in results if r['lane'] == lane)} for lane in LANES},
              'limitations': ['Source arithmetic/effect conformance is a development diagnostic, not human gold or model quality.',
                              'Service contract probe intentionally quotes explicit invalid targets; the fixture may safely stop earlier.',
                              'Owner/operator consent is supplied by a separate synthetic test harness after the proposal; never by a model.',
                              'No language-answer or citation-entailment grading; no upstream benchmark score or real airline transaction.']}
    if check:
        require(json.loads((output / 'report.json').read_text()) == report, 'diagnostic_replay_mismatch')
    else:
        write_new(output / 'report.json', encoded(report))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('execute', 'compare', 'check', 'run'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--synthetic-confirmation', action='store_true',
                        help='explicitly simulate future traveler consent/operator commit in temporary test state')
    args = parser.parse_args()
    output = (ROOT / args.output).resolve()
    require(output.parent == ROOT / 'evidence' and output.name.startswith('airline-a4-business-'), 'new_evidence_path_required')
    if args.action in {'execute', 'run'}:
        require(args.synthetic_confirmation, 'explicit_synthetic_confirmation_flag_required')
        execute(output)
    if args.action in {'compare', 'check', 'run'}:
        report = compare(output, check=args.action == 'check')
        print(json.dumps({key: report[key] for key in ('status', 'executed_cases', 'lane_executions', 'lanes',
                                                       'effect_checks_all_passed', 'human_review_status', 'real_model_calls')}, ensure_ascii=False))
        return 0 if report['status'] == 'passed' else 1
    print(json.dumps({'status': 'execution_frozen', 'annotation_read': False, 'output': str(output)}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
