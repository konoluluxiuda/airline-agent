"""Loop-worker readiness contract with composed lightweight bootstrap helpers.

No helper TestCase is inherited or imported into this module's global namespace;
the old 13 cases are not repeated. All service/server/worker callbacks stay
mocked, and only new temporary small QueueStore files are created.
"""
import json
import sys
import unittest
from unittest.mock import patch

import test_airline_queue_bootstrap as assembly


class AirlineQueueReadinessTests(unittest.TestCase):
    def setUp(self):
        helper_type = assembly.AirlineQueueBootstrapTests
        helper_type.setUpClass()
        self.helper = helper_type(methodName='runTest')
        self.helper.setUp()
        self.addCleanup(self.helper.doCleanups)

    def test_loop_ready_is_flushed_once_before_every_observed_claim_and_has_safe_fields(self):
        helper = self.helper
        helper.prepare()
        observed_before_claim = []

        def process_one(*_args, **_kwargs):
            observed_before_claim.append([json.loads(line) for line in sys.stdout.getvalue().splitlines()])
            return None

        class LoopControl:
            def __init__(self):
                self.iterations, self.waits = 0, []

            def is_set(self):
                self.iterations += 1
                helper.boundaries.worker.side_effect = process_one
                return self.iterations > 2

            def wait(self, duration):
                self.waits.append(duration)
                return False

            def set(self):
                self.iterations = 3

        control = LoopControl()
        with (patch.object(helper.cli.threading, 'Event', return_value=control),
              patch('builtins.print', wraps=print) as printed):
            self.assertEqual(helper.invoke('worker', '--loop', '--worker-id', 'ready-worker'), 0)
        expected = {'status': 'worker-ready', 'provider_calls': 0, 'execution_mode': helper.cli.MODE}
        self.assertEqual([json.loads(line) for line in helper.stdout.splitlines()], [expected])
        self.assertEqual(observed_before_claim, [[expected], [expected]])
        self.assertEqual(helper.boundaries.worker.call_count, 2)
        self.assertEqual(control.waits, [1, 1])
        printed.assert_called_once()
        self.assertTrue(printed.call_args.kwargs['flush'])
        self.assertEqual(set(expected), {'status', 'provider_calls', 'execution_mode'})
        for forbidden in ('token', 'actor', 'request', 'lease', helper.state.workspace, 'ready-worker'):
            self.assertNotIn(forbidden, helper.stdout)
        helper.boundaries.bind.assert_not_called()
        helper.boundaries.server.assert_not_called()

    def test_once_retains_exactly_one_job_json_without_readiness(self):
        helper = self.helper
        helper.prepare()
        self.assertEqual(helper.invoke('worker', '--once', '--worker-id', 'once-worker'), 0)
        self.assertEqual([json.loads(line) for line in helper.stdout.splitlines()],
                         [{'status': 'idle', 'job': None, 'provider_calls': 0}])
        helper.boundaries.worker.assert_called_once()
        self.assertNotIn('worker-ready', helper.stdout)

    def test_failed_bootstrap_never_emits_readiness_or_claims(self):
        helper = self.helper
        helper.prepare()
        (helper.path / helper.cli.MARKER).unlink()
        helper.expect_exit('worker', 'state_file_unavailable', '--loop')
        self.assertEqual(helper.stdout, '')
        helper.boundaries.store.assert_not_called()
        helper.boundaries.worker.assert_not_called()
        helper.boundaries.bind.assert_not_called()

    def test_init_and_mock_api_start_do_not_emit_worker_readiness(self):
        helper = self.helper
        helper.prepare()
        self.assertEqual([json.loads(line)['status'] for line in helper.stdout.splitlines()], ['initialized'])
        self.assertNotIn('worker-ready', helper.stdout)
        self.assertEqual(helper.invoke('api', '--port', '18210'), 0)
        self.assertEqual([json.loads(line)['status'] for line in helper.stdout.splitlines()], ['starting'])
        self.assertNotIn('worker-ready', helper.stdout)
        helper.boundaries.worker.assert_not_called()


if __name__ == '__main__':
    unittest.main()
