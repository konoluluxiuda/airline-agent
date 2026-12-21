"""Verify the ordered V2 coverage gates without sending provider requests."""

from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import httpx


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts"), str(ROOT / "experiments/airline_business")]

import run_aftersales_protocol_v2_coverage as coverage
from run_aftersales_holdout import make_mock_handler


class AftersalesProtocolV2CoverageTest(unittest.TestCase):
    def test_g04_requires_passing_settled_v2_g03(self):
        dummy_key = "sk-offline-v2-coverage-placeholder"
        observed = []
        handler = make_mock_handler(observed, set())

        def offline_reply(_transport, request):
            self.assertEqual(request.headers.pop("authorization"), f"Bearer {dummy_key}")
            return handler(request)

        with tempfile.TemporaryDirectory(prefix="aftersales-v2-coverage-") as temporary, ExitStack() as patches:
            root = Path(temporary)
            missing_fields = root / "live-missing-fields"
            third = root / "live-g03"
            fourth = root / "live-g04"
            patches.enter_context(patch.object(coverage.v2, "LIVE_DIRECTORY", missing_fields))
            patches.enter_context(patch.object(coverage, "LIVE_DIRECTORIES", {"G03": third, "G04": fourth}))
            patches.enter_context(patch.object(httpx.HTTPTransport, "handle_request", offline_reply))
            # Build the prerequisite with the source revision under test and a
            # simulated transport. Its frozen evidence is verified by the real gate.
            with patch.object(coverage.remaining, "verified_g01"):
                prepared = coverage.v2.prepare(missing_fields, "live")
                prerequisite = coverage.v2.execute(missing_fields, prepared["approval"], key_reader=lambda: dummy_key)
            self.assertEqual(prerequisite["status"], "passed")
            self.assertEqual(len(observed), 6)
            observed.clear()
            prerequisite_hash = coverage.original.digest((missing_fields / "report.json").read_bytes())
            patches.enter_context(patch.object(coverage, "MISSING_FIELDS_SHA", prerequisite_hash))

            fourth_plan = coverage.prepare(fourth, group="G04", mode="live")
            self.assertFalse(fourth_plan["predecessor_passed"])
            reader = Mock(return_value=dummy_key)
            with self.assertRaisesRegex(ValueError, "prior_v2_group_not_passed"):
                coverage.execute(fourth, fourth_plan["approval"], key_reader=reader)
            reader.assert_not_called()
            self.assertFalse((fourth / "claim.json").exists())
            self.assertEqual(coverage.inspect(fourth)["provider_budget"]["attempts_reserved"], 0)
            self.assertEqual(observed, [])

            third_plan = coverage.prepare(third, group="G03", mode="live")
            self.assertTrue(third_plan["predecessor_passed"])
            third_report = coverage.execute(third, third_plan["approval"], key_reader=reader)
            self.assertEqual(third_report["status"], "passed")
            self.assertEqual(third_report["group"], "G03")
            self.assertEqual(third_report["protocol"], "aftersales-json-v2")
            self.assertEqual(third_report["provider_budget"]["settled_attempts"], 7)
            self.assertEqual(len(observed), 7)
            self.assertTrue(coverage.preflight(fourth)["predecessor_passed"])

            report_path = third / "report.json"
            for change in (
                {"mode": "mock"},
                {"protocol": "aftersales-json-v1"},
                {"provider_budget": {**third_report["provider_budget"], "settled_attempts": 6}},
            ):
                with self.subTest(change=list(change)):
                    report_path.write_text(json.dumps({**third_report, **change}))
                    with self.assertRaisesRegex(ValueError, "v2_coverage_report_mismatch"):
                        coverage.preflight(fourth)
                    with self.assertRaisesRegex(ValueError, "v2_coverage_report_mismatch"):
                        coverage.execute(fourth, fourth_plan["approval"], key_reader=reader)
            self.assertEqual(reader.call_count, 1)
            self.assertFalse((fourth / "claim.json").exists())
            self.assertEqual(len(observed), 7)

            report_path.write_text(json.dumps(third_report))
            fourth_report = coverage.execute(fourth, coverage.preflight(fourth)["approval"], key_reader=reader)
            self.assertEqual(fourth_report["status"], "passed")
            self.assertEqual(fourth_report["provider_budget"]["settled_attempts"], 7)
            self.assertEqual(reader.call_count, 2)
            self.assertEqual(len(observed), 14)
