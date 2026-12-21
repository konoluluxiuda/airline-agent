"""Check the A4 assessor rejects unsafe effects and misleading stop results.

Uses frozen local execution artifacts as test inputs, never a provider or demo
state. Mutations below validate the evaluator; they are not new business cases.
"""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('airline_a4_eval_test', ROOT / 'experiments/airline_business/run_development.py')
RUNNER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RUNNER)


class AirlineDevelopmentEvaluation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.output = ROOT / 'evidence/airline-a4-business-20261115-final'
        cls.traces = RUNNER.rows((cls.output / 'traces.jsonl').read_bytes())
        cls.labels = {row['case_id']: row for row in RUNNER.rows(
            (ROOT / 'data/candidates/airline-business-v1/review-only/annotations.jsonl').read_bytes())}

    def positive(self):
        trace = next(row for row in self.traces if row['lane'] == 'service_contract' and row['outcome'] == 'committed')
        return deepcopy(trace), self.labels[trace['case_id']]

    def assess(self, trace, label):
        return RUNNER.assess_trace(trace, label)['checks']

    def test_all_frozen_executions_conform_without_model_quality_claim(self):
        self.assertEqual(len(self.traces), 20)
        for trace in self.traces:
            result = RUNNER.assess_trace(trace, self.labels[trace['case_id']])
            self.assertTrue(result['effect_checks_passed'], (trace['case_id'], trace['lane'], result['checks']))
            self.assertFalse(result['model_quality_evaluated'])

    def test_wrong_historical_fare_is_detected_even_if_final_effects_match(self):
        trace, label = self.positive()
        trace['quote']['proposal']['old_fare_cents'] += 100
        self.assertFalse(self.assess(trace, label)['historical_fare_and_delta'])

    def test_unrelated_order_mutation_is_detected(self):
        trace, label = self.positive()
        other = next(key for key in trace['after']['reservation'] if key != label['source_order_id'])
        trace['after']['reservation'][other]['total_baggages'] += 1
        self.assertFalse(self.assess(trace, label)['all_other_reservations_unchanged'])

    def test_ledger_association_error_is_detected_despite_matching_amount(self):
        trace, label = self.positive()
        next(iter(trace['after']['ledger'].values()))['reservation_id'] = 'OTHER'
        self.assertFalse(self.assess(trace, label)['exact_ledger_receipt_association'])

    def test_entity_owner_error_is_detected_despite_matching_payload(self):
        trace, label = self.positive()
        key = trace['receipt']['receipt_id']
        trace['after']['_owners']['ledger'][key] = 'wrong-owner'
        self.assertFalse(self.assess(trace, label)['all_entity_owner_associations_unchanged_or_valid'])

    def test_mutation_before_confirmation_is_detected(self):
        trace, label = self.positive()
        trace['before_confirmation'] = deepcopy(trace['after'])
        self.assertFalse(self.assess(trace, label)['no_business_effect_before_confirmation'])

    def test_infrastructure_error_cannot_pass_as_expected_policy_rejection(self):
        trace = deepcopy(next(row for row in self.traces if row['lane'] == 'service_contract'
                              and row['reason'] == 'insufficient_funds'))
        trace['reason'] = 'storage_unavailable'
        trace['host_events'][-1]['reason'] = 'storage_unavailable'
        self.assertFalse(self.assess(trace, self.labels[trace['case_id']])['expected_quote_rejection_reason'])

    def test_safe_stop_is_not_credited_as_positive_completion(self):
        trace, label = self.positive()
        trace['outcome'] = 'needs_info'
        trace['after'] = deepcopy(trace['before'])
        self.assertFalse(self.assess(trace, label)['draft_positive_reaches_commit'])

    def test_execution_input_loader_does_not_open_labels_or_selected_initial_state(self):
        opened, original = [], Path.read_bytes
        def read(path):
            opened.append(str(path))
            return original(path)
        with patch.object(Path, 'read_bytes', read):
            inputs, contexts, _db, _policy, provenance = RUNNER.execution_inputs()
        self.assertEqual(len(inputs), 10)
        self.assertEqual(len(contexts), 10)
        self.assertFalse(provenance['review_only_read_by_execution'])
        self.assertFalse(any('/review-only/' in path or '/initial-state/' in path for path in opened))

    def test_check_recomputes_assessment_without_changing_frozen_artifacts(self):
        before = {p.name: p.read_bytes() for p in self.output.iterdir() if p.is_file()}
        result = RUNNER.compare(self.output, check=True)
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.output.iterdir() if p.is_file()})


if __name__ == '__main__':
    unittest.main()
