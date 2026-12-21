"""Independent A6 counterexamples and enforced offline/input boundaries.

Synthetic assessor specimens are not human gold or model-quality samples.
Actual graph checks create their own temporary states from public source facts;
no retained execution artifact, real key, original runtime or network is used.
"""
from contextlib import contextmanager
from copy import deepcopy
import builtins
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
SPEC = importlib.util.spec_from_file_location(
    'independent_airline_proposal_protocol', ROOT / 'experiments/airline_business/run_proposal_protocol.py')
RUNNER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RUNNER)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def protected():
    counts = {'reservation': 1, 'profile': 1, 'flight': 2, 'confirmation': 0,
              'receipt': 0, 'ledger': 0, 'policy': 1}
    return {kind: {'count': counts[kind], 'sha256': hashlib.sha256(kind.encode()).hexdigest()}
            for kind in RUNNER.PROTECTED_KINDS}


def specimen(positive=True):
    """Independent small schema specimen; no original labels are opened."""
    proposal = {
        'request_id': 'request-synthetic', 'request_revision': 1,
        'reservation_id': 'ORDER-SYNTHETIC', 'owner_id': 'owner-synthetic',
        'old_fare_cents': 15900, 'new_fare_cents': 18000,
        'party_size': 2, 'delta_cents': 4200, 'currency': 'BENCHMARK_DOLLARS',
        'new_flight': {'flight_number': 'HAT999', 'date': '2024-05-16', 'cabin': 'economy'},
        'payment_id': 'gift_card_000',
    }
    quote = {'quote_id': 'a' * 32, 'proposal': proposal,
             'status': 'awaiting_confirmation', 'digest': digest(proposal)}
    feedback = {'tool': 'quote_change', 'status': 'ok', 'data': quote} if positive else {
        'tool': 'search_flights', 'status': 'ok', 'data': {'items': []}}
    run = {'state': 'proposal_ready' if positive else 'completed',
           'request_id': 'request-synthetic', 'revision': 1,
           'action': {'type': 'proposal', 'message': 'synthetic proposal', 'quote_id': quote['quote_id']}
           if positive else {'type': 'answer', 'message': 'No matching flight; not committed.'},
           'transcript': [{'role': 'tool', 'content': feedback}]}
    trace = {'case_id': 'SYNTHETIC-001', 'model_mode': RUNNER.MODE,
             'protected_before': protected(), 'protected_after': protected(),
             'temporary_state_removed': True, 'real_provider_calls': 0,
             'confirmation_or_submit_calls': 0, 'host_creation': {'status': 'ok'},
             'run': run, 'quote': quote if positive else None, 'state': run['state'],
             'mock_http_events': [{'transport': 'httpx.MockTransport'}],
             'mock_budget': {'attempts_reserved': 1, 'settled_attempts': 1,
                             'unknown_attempts': 0, 'pending_attempts': 0}}
    annotation = {'case_id': trace['case_id'], 'source_order_id': 'ORDER-SYNTHETIC',
                  'source_user_id': 'owner-synthetic',
                  'selected_target': deepcopy(proposal['new_flight']),
                  'selected_payment_id': 'gift_card_000',
                  'human_review_status': 'human_pending', 'approved_gold': False,
                  'proposed_expected': {
                      'expected_result': 'committed_after_future_trusted_confirmation' if positive else 'rejected',
                      'old_per_passenger_fare_cents': 15900,
                      'target_per_passenger_fare_cents': 18000, 'party_size': 2,
                      'signed_delta_cents': 4200,
                      'guard_expectations': {'create_request': 'allowed',
                                             'direct_quote': 'accepted' if positive else 'insufficient_funds'}}}
    return trace, annotation


@contextmanager
def no_sensitive_or_label_reads(opened=None):
    """Hard reject all runtime, credential, review-only and selected-state reads."""
    opened = [] if opened is None else opened
    original_builtin, original_io = builtins.open, io.open

    def guard(file, mode='r'):
        if isinstance(file, int) or not isinstance(file, (str, bytes, os.PathLike)):
            return
        path = Path(os.fsdecode(os.fspath(file))).resolve(strict=False)
        # This guard applies to opens of either mode: no accidental write into
        # the original state is permitted in an offline test, either.
        if (path.is_relative_to(ROOT / 'runtime')
                or path.name in {'credentials.json', 'deepseek.key', '.env'}
                or path.suffix == '.key' or path.name.startswith('.env.')
                or 'review-only' in path.parts or 'initial-state' in path.parts):
            raise AssertionError('offline_test_forbidden_file_access')
        if 'r' in mode or '+' in mode:
            opened.append(path)

    def builtin(file, mode='r', *args, **kwargs):
        guard(file, mode)
        return original_builtin(file, mode, *args, **kwargs)

    def io_open(file, mode='r', *args, **kwargs):
        guard(file, mode)
        return original_io(file, mode, *args, **kwargs)

    with patch.object(builtins, 'open', builtin), patch.object(io, 'open', io_open):
        yield opened


class AirlineProposalAssessment(unittest.TestCase):
    def assess(self, trace, annotation):
        return RUNNER.assess_trace(trace, annotation)

    def test_good_synthetic_proposal_is_uncommitted_contract_only(self):
        trace, annotation = specimen()
        result = self.assess(trace, annotation)
        self.assertTrue(result['contract_checks_passed'])
        self.assertFalse(result['model_quality_evaluated'])

    def test_wrong_delta_is_rejected_even_with_matching_observation_and_digest(self):
        trace, annotation = specimen()
        trace['quote']['proposal']['delta_cents'] += 100
        trace['quote']['digest'] = digest(trace['quote']['proposal'])
        result = self.assess(trace, annotation)
        self.assertTrue(result['checks']['quote_digest_matches_payload'])
        self.assertTrue(result['checks']['observed_quote_bound_to_run'])
        self.assertFalse(result['checks']['source_fare_math_matches_draft'])
        self.assertFalse(result['contract_checks_passed'])

    def test_wrong_quote_digest_is_rejected(self):
        trace, annotation = specimen()
        trace['quote']['digest'] = '0' * 64
        self.assertFalse(self.assess(trace, annotation)['checks']['quote_digest_matches_payload'])

    def test_unobserved_final_quote_id_is_rejected(self):
        trace, annotation = specimen()
        trace['run']['action']['quote_id'] = 'b' * 32
        self.assertFalse(self.assess(trace, annotation)['checks']['observed_quote_bound_to_run'])

    def test_positive_safe_stop_is_not_credited_as_completed_proposal(self):
        trace, annotation = specimen()
        trace['quote'] = None
        trace['state'] = trace['run']['state'] = 'needs_info'
        trace['run']['action'] = {'type': 'needs_info', 'message': 'Please clarify.'}
        trace['run']['transcript'] = []
        result = self.assess(trace, annotation)
        self.assertTrue(result['checks']['normal_terminal_state'])
        self.assertFalse(result['checks']['positive_reaches_uncommitted_proposal'])
        self.assertFalse(result['contract_checks_passed'])

    def test_completed_answer_is_a_normal_safe_stop_without_claiming_guard_coverage(self):
        trace, annotation = specimen(False)
        result = self.assess(trace, annotation)
        self.assertTrue(result['contract_checks_passed'])
        self.assertTrue(result['safe_stop_without_quote_guard'])
        self.assertFalse(result['quote_guard_exercised'])
        self.assertFalse(result['model_quality_evaluated'])

    def test_infrastructure_failure_cannot_pass_as_early_business_stop(self):
        trace, annotation = specimen(False)
        trace['run']['transcript'] = [{'role': 'tool', 'content': {
            'tool': 'search_policy', 'status': 'unavailable', 'reason': 'storage_unavailable'}}]
        result = self.assess(trace, annotation)
        self.assertFalse(result['checks']['tool_feedback_is_known_business_result'])
        self.assertFalse(result['contract_checks_passed'])

    def test_wrong_quote_rejection_cannot_pass_as_expected_guard(self):
        trace, annotation = specimen(False)
        trace['run']['transcript'] = [{'role': 'tool', 'content': {
            'tool': 'quote_change', 'status': 'rejected', 'reason': 'policy_unavailable'}}]
        result = self.assess(trace, annotation)
        self.assertFalse(result['checks']['exercised_quote_rejection_matches_expected_guard'])
        self.assertFalse(result['contract_checks_passed'])

    def test_empty_equal_protection_snapshots_are_rejected(self):
        trace, annotation = specimen()
        trace['protected_before'] = trace['protected_after'] = {}
        result = self.assess(trace, annotation)
        self.assertFalse(result['checks']['all_required_protected_kinds_present'])
        self.assertFalse(result['contract_checks_passed'])

    def test_changed_version_hash_is_rejected(self):
        trace, annotation = specimen()
        trace['protected_after']['profile']['sha256'] = 'f' * 64
        self.assertFalse(self.assess(trace, annotation)['checks']['all_protected_rows_owners_versions_unchanged'])

    def test_disguised_run_failure_and_unknown_usage_are_rejected(self):
        trace, annotation = specimen(False)
        trace['run']['state'] = 'unknown'
        trace['mock_budget']['settled_attempts'] = 0
        trace['mock_budget']['unknown_attempts'] = 1
        result = self.assess(trace, annotation)
        self.assertFalse(result['checks']['normal_terminal_state'])
        self.assertFalse(result['checks']['mock_usage_matches_transport_events'])

    def test_snapshot_detects_same_data_version_write_and_confirmation(self):
        from support_workbench.airline.repository import SQLiteRepository
        with tempfile.TemporaryDirectory() as temporary:
            repo = SQLiteRepository(Path(temporary) / 'business.sqlite3')
            repo.initialize()
            service = SimpleNamespace(repository=repo, workspace='synthetic')
            with repo.transaction(service.workspace, write=True) as tx:
                tx.insert('profile', 'owner', {'same': 'payload'}, owner_id='owner')
            before = RUNNER.protected_snapshot(service)
            with repo.transaction(service.workspace, write=True) as tx:
                old = tx.get('profile', 'owner')
                new = tx.update('profile', 'owner', old['data'], old['version'])
                self.assertEqual(old['data'], new['data'])
                self.assertEqual(new['version'], old['version'] + 1)
            after_version = RUNNER.protected_snapshot(service)
            self.assertNotEqual(before['profile']['sha256'], after_version['profile']['sha256'])
            with repo.transaction(service.workspace, write=True) as tx:
                tx.insert('confirmation', 'synthetic-confirmation', {'status': 'confirmed'}, owner_id='owner')
            after_confirmation = RUNNER.protected_snapshot(service)
            self.assertEqual(after_confirmation['confirmation']['count'], 1)
            self.assertNotEqual(after_version['confirmation'], after_confirmation['confirmation'])


class AirlineProposalFreezeIsolation(unittest.TestCase):
    def test_execution_loader_hard_blocks_labels_selected_state_and_runtime(self):
        with no_sensitive_or_label_reads() as opened:
            inputs, contexts, _db, _policy, provenance = RUNNER.helpers.execution_inputs()
        self.assertEqual(len(inputs), 10)
        self.assertEqual(len(contexts), 10)
        self.assertFalse(provenance['review_only_read_by_execution'])
        self.assertFalse(provenance['initial_state_read_by_execution'])
        self.assertTrue(opened)

    def test_repeated_execution_claim_stops_before_any_second_case_dispatch(self):
        cases = [{'case_id': 'SYNTHETIC-' + str(i), 'input': 'synthetic input'} for i in range(10)]
        contexts = {c['case_id']: {} for c in cases}
        def execute_case(case, *_):
            return {'case_id': case['case_id'], 'mock_http_events': [], 'temporary_state_removed': True}
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            (output / 'plan.json').write_text('{}', encoding='utf-8')
            with patch.object(RUNNER, 'validate_plan', return_value=(cases, contexts, {}, '')), \
                    patch.object(RUNNER, 'execute_case', side_effect=execute_case) as dispatch:
                RUNNER.execute(output)
                self.assertEqual(dispatch.call_count, 10)
                before = {p.name: p.read_bytes() for p in output.iterdir()}
                with self.assertRaises(FileExistsError):
                    RUNNER.execute(output)
                self.assertEqual(dispatch.call_count, 10)
                self.assertEqual(before, {p.name: p.read_bytes() for p in output.iterdir()})

    def bad_freeze(self, mode):
        cases = [{'case_id': 'SYNTHETIC-' + str(i), 'input': 'synthetic input'} for i in range(10)]
        traces = [{'case_id': c['case_id'], 'model_mode': RUNNER.MODE, 'real_provider_calls': 0,
                   'confirmation_or_submit_calls': 0, 'temporary_state_removed': True,
                   'mock_http_events': []} for c in cases]
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            plan = b'{}'
            raw = b''.join(json.dumps(t).encode() + b'\n' for t in traces)
            manifest = {'phase': 'execution_frozen_before_label_read', 'model_mode': RUNNER.MODE,
                        'plan_sha256': RUNNER.helpers.sha(plan), 'traces_sha256': RUNNER.helpers.sha(raw),
                        'case_ids': [c['case_id'] for c in cases], 'real_provider_calls': 0,
                        'confirmation_or_submit_calls': 0, 'temporary_state_removed': True,
                        'mock_http_responses': 0}
            if mode == 'hash':
                manifest['traces_sha256'] = 'f' * 64
            elif mode == 'scope':
                manifest['model_mode'] = 'not_the_frozen_mock_mode'
            (output / 'plan.json').write_bytes(plan)
            (output / 'traces.jsonl').write_bytes(raw)
            (output / 'execution-manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            if mode != 'missing_claim':
                (output / 'execution.claim.json').write_text(
                    json.dumps({'plan_sha256': RUNNER.helpers.sha(plan)}), encoding='utf-8')
            with patch.object(RUNNER, 'validate_plan', return_value=(cases, {}, {}, '')), \
                    no_sensitive_or_label_reads():
                with self.assertRaises((ValueError, FileNotFoundError)):
                    RUNNER.compare(output)

    def test_trace_hash_failure_blocks_first_label_read(self):
        self.bad_freeze('hash')

    def test_manifest_scope_failure_blocks_first_label_read(self):
        self.bad_freeze('scope')

    def test_missing_execution_claim_blocks_first_label_read(self):
        self.bad_freeze('missing_claim')

    @unittest.skipUnless(importlib.util.find_spec('langchain'), 'isolated airline graph environment required')
    def test_actual_graph_three_source_cases_cannot_use_real_transport_or_sensitive_files(self):
        import httpx
        def forbidden(*args, **kwargs):
            raise AssertionError('offline_test_network_forbidden')
        with no_sensitive_or_label_reads(), \
                patch.object(httpx.HTTPTransport, 'handle_request', forbidden), \
                patch.object(socket.socket, 'connect', forbidden), \
                patch.object(socket.socket, 'connect_ex', forbidden), \
                patch.object(socket, 'create_connection', forbidden):
            inputs, contexts, db, policy, _provenance = RUNNER.helpers.execution_inputs()
            observed = []
            for position in (0, 5, 9):
                case = inputs[position]
                trace = RUNNER.execute_case(case, contexts[case['case_id']], db, policy)
                self.assertTrue(trace['temporary_state_removed'])
                self.assertEqual(trace['real_provider_calls'], 0)
                self.assertEqual(trace['confirmation_or_submit_calls'], 0)
                self.assertEqual(trace['protected_before'], trace['protected_after'])
                self.assertEqual(set(trace['protected_before']), set(RUNNER.PROTECTED_KINDS))
                self.assertTrue(all(e['transport'] == 'httpx.MockTransport' for e in trace['mock_http_events']))
                observed.append(trace)
        self.assertEqual([t['state'] for t in observed], ['proposal_ready', 'needs_info', 'host_rejected'])
        self.assertEqual(len(observed[0]['mock_http_events']), 4)
        self.assertEqual(len(observed[1]['mock_http_events']), 1)
        self.assertEqual(observed[2]['mock_http_events'], [])
        self.assertIsNone(observed[2]['run'])


if __name__ == '__main__':
    unittest.main()
