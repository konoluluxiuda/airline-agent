"""Exercise the ordered holdout groups without a credential or network traffic."""

from pathlib import Path
from shutil import copytree
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import httpx


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts"), str(ROOT / "experiments/airline_business")]

import run_aftersales_live_remaining as remaining
from run_aftersales_holdout import make_mock_handler
from run_aftersales_provider_probe import completion
from airline_aftersales_agent import MAX_MODELS
from support_workbench.airline.aftersales_provider import AftersalesDeepSeekAdapter
from support_workbench.airline.provider_store import DEFAULT_RESERVATION_MICROUSD


class AirlineAftersalesRemainingTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.requests = []
        transport_guard = patch.object(httpx.HTTPTransport, "handle_request",
                                       side_effect=AssertionError("unexpected network transport"))
        transport_guard.start()
        self.addCleanup(transport_guard.stop)
        g01_gate = patch.object(remaining, "verified_g01")
        g01_gate.start()
        self.addCleanup(g01_gate.stop)
        self.directories = {group: self.root / f"private-live-{group.lower()}"
                            for group in ("G02", "G03", "G04")}

    def mock_group(self, group):
        directory = self.root / f"mock-{group.lower()}"
        prepared = remaining.prepare(directory, group=group, mode="mock")
        return directory, prepared

    def adapter(self, case, *, timeout=False):
        handler = make_mock_handler([], set())

        def reply(request):
            self.requests.append(case["id"])
            if timeout:
                raise httpx.ReadTimeout("offline test timeout", request=request)
            return handler(request)

        return AftersalesDeepSeekAdapter(transport=httpx.MockTransport(reply))

    def test_all_six_remaining_cases_follow_frozen_boundaries(self):
        expected = {
            "G02": (("03", "needs_info", "available", 3), ("04", "available", "needs_info", 3)),
            "G03": (("05", "available", "denied", 3), ("06", "available", "needs_review", 4)),
            "G04": (("07", "rejected", "needs_review", 4), ("08", "rejected", "needs_info", 3)),
        }
        attempted = []
        for group, cases in expected.items():
            with self.subTest(group=group):
                directory, prepared = self.mock_group(group)
                case_ids = [f"AFTERSALES-HOLDOUT-{suffix}" for suffix, *_ in cases]
                self.assertEqual(prepared["case_ids"], case_ids)
                self.assertEqual(prepared["caps"]["attempts"], len(cases) * MAX_MODELS)
                self.assertEqual(prepared["caps"]["cost_estimate_microusd"], 1_000_000)
                self.assertEqual(remaining.preflight(directory)["approval"], prepared["approval"])
                report = remaining.execute(directory, approval=prepared["approval"],
                                           adapter_factory=self.adapter)
                self.assertEqual(report["status"], "passed")
                self.assertEqual(report["real_request_upper_bound"], 0)
                self.assertEqual([result["id"] for result in report["results"]], case_ids)
                for item, (_, change, cancellation, model_calls) in zip(report["results"], cases, strict=True):
                    self.assertTrue(item["structured_match"] and item["no_protected_writes"])
                    self.assertTrue(all(item["candidate_checks"].values()))
                    self.assertTrue(all(item["fixed_checks"].values()))
                    candidate = item["candidate"]
                    self.assertIsNone(candidate["stop_reason"])
                    self.assertEqual(candidate["options"]["change"]["status"], change)
                    self.assertEqual(candidate["options"]["cancellation"]["status"], cancellation)
                    self.assertEqual(candidate["counters"]["model_calls"], model_calls)
                    self.assertLessEqual(model_calls, MAX_MODELS)
                    attempted.extend([item["id"]] * model_calls)
                self.assertEqual(remaining.inspect(directory)["status"], "passed")
        self.assertEqual(self.requests, attempted)

    def test_premature_terminal_action_stops_comparison_without_advancing_group(self):
        for action_type in ("needs_info", "answer"):
            with self.subTest(action_type=action_type):
                directory = self.root / f"premature-{action_type}"
                prepared = remaining.prepare(directory, group="G02", mode="mock")
                reply = Mock(return_value=completion({"type": action_type, "message": "缺少目标日期"}, 1))
                adapter = AftersalesDeepSeekAdapter(transport=httpx.MockTransport(reply))

                report = remaining.execute(directory, approval=prepared["approval"],
                                           adapter_factory=lambda _case: adapter)

                self.assertEqual((report["status"], report["stop_reason"]),
                                 ("stopped", "aftersales_invalid_delivery"))
                self.assertEqual([row["id"] for row in report["results"]], ["AFTERSALES-HOLDOUT-03"])
                row = report["results"][0]
                self.assertEqual(row["candidate"]["counters"], {"model_calls": 1, "tool_calls": 0})
                self.assertIsNone(row["candidate"]["options"])
                self.assertEqual(row["fixed"]["options"]["change"]["missing"], ["target_date"])
                self.assertEqual(row["fixed"]["options"]["cancellation"]["refund_cents"], 21800)
                self.assertTrue(row["no_protected_writes"])
                self.assertEqual(report["provider_budget"]["settled_attempts"], 1)
                self.assertEqual(report["provider_budget"]["unresolved_reserved_microusd"], 0)
                self.assertFalse((directory / "case-02-intent.json").exists())
                reply.assert_called_once()

    def test_unknown_retains_reserve_and_blocks_retry(self):
        directory, prepared = self.mock_group("G02")
        report = remaining.execute(
            directory, approval=prepared["approval"],
            adapter_factory=lambda case: self.adapter(case, timeout=True),
        )
        self.assertEqual(report["status"], "stopped")
        self.assertEqual(report["stop_reason"], "aftersales_provider_unknown")
        self.assertEqual([item["id"] for item in report["results"]], ["AFTERSALES-HOLDOUT-03"])
        self.assertEqual(self.requests, ["AFTERSALES-HOLDOUT-03"])
        self.assertFalse((directory / "case-02-intent.json").exists())
        inspected = remaining.inspect(directory)
        budget = inspected["provider_budget"]
        self.assertEqual(budget["settled_attempts"], 0)
        self.assertEqual(budget["unknown_attempts"], 1)
        self.assertEqual(budget["unresolved_reserved_microusd"], DEFAULT_RESERVATION_MICROUSD)
        unexpected = Mock(side_effect=AssertionError("claimed group constructed another adapter"))
        with self.assertRaisesRegex(ValueError, "batch_already_claimed"):
            remaining.execute(directory, approval=prepared["approval"], adapter_factory=unexpected)
        unexpected.assert_not_called()

    def test_live_group_cannot_use_mock_mode_or_a_mock_predecessor(self):
        with patch.object(remaining, "LIVE_DIRECTORIES", self.directories):
            with self.assertRaisesRegex(ValueError, "invalid_batch_mode_or_path"):
                remaining.prepare(self.directories["G02"], group="G02", mode="mock")
            with self.assertRaisesRegex(ValueError, "invalid_batch_mode_or_path"):
                remaining.prepare(self.directories["G03"], group="G02", mode="live")
            directory, prepared = self.mock_group("G02")
            self.assertEqual(remaining.execute(directory, approval=prepared["approval"])["status"], "passed")
            copytree(directory, self.directories["G02"])
            reader = Mock(side_effect=AssertionError("read credential before predecessor gate"))
            with self.assertRaisesRegex(ValueError, "prior_live_group_not_passed"):
                following = remaining.prepare(self.directories["G03"], group="G03", mode="live")
                remaining.execute(self.directories["G03"], approval=following["approval"],
                                  key_reader=reader)
            reader.assert_not_called()
            self.assertFalse((self.directories["G03"] / "claim.json").exists())
            self.assertEqual(self.requests, [])

    def test_successful_live_checkpoint_unlocks_next_group_and_unknown_halts_chain(self):
        dummy_key = "sk-offline-remaining-placeholder"
        entries = []

        def offline_reply(_transport, request):
            self.assertEqual(request.headers["authorization"], f"Bearer {dummy_key}")
            entries.append(prepared["group"])
            if prepared["group"] == "G03":
                raise httpx.ReadTimeout("offline checkpoint timeout", request=request)
            request.headers.pop("authorization")
            return mock_handler(request)

        mock_handler = make_mock_handler([], set())
        reader = Mock(return_value=dummy_key)
        with patch.object(remaining, "LIVE_DIRECTORIES", self.directories), \
                patch.object(httpx.HTTPTransport, "handle_request", offline_reply):
            second, third, fourth = [self.directories[group] for group in ("G02", "G03", "G04")]
            prepared = remaining.prepare(second, group="G02", mode="live")
            self.assertTrue(prepared["predecessor_passed"])
            result = remaining.execute(second, approval=prepared["approval"], key_reader=reader)
            self.assertEqual((result["status"], result["transport_entries"]), ("passed", 6))

            prepared = remaining.prepare(third, group="G03", mode="live")
            self.assertTrue(prepared["predecessor_passed"])
            result = remaining.execute(third, approval=prepared["approval"], key_reader=reader)
            self.assertEqual((result["status"], result["stop_reason"]), ("stopped", "aftersales_provider_unknown"))
            self.assertEqual([row["id"] for row in result["results"]], ["AFTERSALES-HOLDOUT-05"])

            prepared = remaining.prepare(fourth, group="G04", mode="live")
            self.assertFalse(prepared["predecessor_passed"])
            with self.assertRaisesRegex(ValueError, "prior_live_group_not_passed"):
                remaining.execute(fourth, approval=prepared["approval"], key_reader=reader)
        self.assertEqual(reader.call_count, 2)
        self.assertEqual(entries, ["G02"] * 6 + ["G03"])
        self.assertFalse((fourth / "claim.json").exists())
