"""Regression checks for one-shot G01 execution, using offline HTTP transport."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch

import httpx


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts"), str(ROOT / "experiments/airline_business")]

import run_aftersales_live_batch as batch
from run_aftersales_holdout import make_mock_handler
from support_workbench.airline.aftersales_provider import AftersalesDeepSeekAdapter
from support_workbench.airline.provider_store import DEFAULT_RESERVATION_MICROUSD


class AirlineAftersalesLiveBatchTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.directory = self.root / "airline-aftersales-live-batch-test"
        self.requests = []
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(
            httpx.HTTPTransport, "handle_request", side_effect=AssertionError("unexpected network transport"),
        ))

    def prepare(self, *, mode="mock"):
        result = batch.prepare(self.directory, mode=mode)
        self.approval = result["approval"]
        self.assertRegex(self.approval, "^[a-f0-9]{64}$")
        return result

    def adapter_factory(self, case, *, timeout=False, interrupt=False, usage=None):
        case_id = case["id"]
        delegate = make_mock_handler([], set())

        def reply(request):
            self.requests.append(case_id)
            if timeout:
                raise httpx.ReadTimeout("local-only timeout marker", request=request)
            if interrupt:
                raise KeyboardInterrupt()
            response = delegate(request)
            if usage is None:
                return response
            body = response.json()
            body["usage"] = usage
            return httpx.Response(200, json=body)

        return AftersalesDeepSeekAdapter(transport=httpx.MockTransport(reply))

    def execute(self, factory=None):
        return batch.execute(self.directory, approval=self.approval, adapter_factory=factory or self.adapter_factory)

    def test_same_batch_cannot_dispatch_twice_and_status_does_not_mutate_it(self):
        self.prepare()
        prepared = self.file_digests()
        self.assertEqual(batch.preflight(self.directory)["approval"], self.approval)
        self.assertEqual(batch.inspect(self.directory)["status"], "prepared")
        self.assertEqual(self.file_digests(), prepared)
        report = self.execute()
        self.assertEqual(report["status"], "passed")
        self.assertEqual(self.requests, ["AFTERSALES-HOLDOUT-01"] * 4 + ["AFTERSALES-HOLDOUT-02"] * 3)
        before_read = self.file_digests()
        status = batch.inspect(self.directory)
        self.assertEqual(status["status"], "passed")
        self.assertEqual(status["provider_budget"]["settled_attempts"], 7)
        self.assertLessEqual(status["provider_budget"]["charged_microusd"], 1_000_000)
        self.assertEqual(self.file_digests(), before_read)
        number = len(self.requests)
        with self.assertRaisesRegex(ValueError, "batch_already_claimed"):
            self.execute()
        self.assertEqual(len(self.requests), number)
        self.assertEqual(self.file_digests(), before_read)

    def test_concurrent_execute_observes_claim_before_constructing_second_adapter(self):
        self.prepare()
        ready, release = Event(), Event()

        def blocking_adapter(case):
            if case["id"].endswith("-01"):
                ready.set()
                if not release.wait(5):
                    raise TimeoutError("test did not release first claimant")
            return self.adapter_factory(case)

        contender = Mock(side_effect=AssertionError("unclaimed contender constructed an adapter"))
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.execute, blocking_adapter)
            try:
                self.assertTrue(ready.wait(5))
                with self.assertRaisesRegex(ValueError, "batch_already_claimed"):
                    self.execute(contender)
            finally:
                release.set()
            self.assertEqual(first.result()["status"], "passed")
        contender.assert_not_called()
        self.assertEqual(len(self.requests), 7)

    def test_wrong_approval_is_rejected_before_factory_or_claim(self):
        self.prepare()
        factory = Mock(side_effect=AssertionError("constructed adapter before approval"))
        with self.assertRaisesRegex(ValueError, "batch_approval_mismatch"):
            batch.execute(self.directory, approval="0" * 64, adapter_factory=factory)
        factory.assert_not_called()
        self.assertEqual(self.requests, [])
        self.assertFalse((self.directory / "claim.json").exists())

    def test_changed_plan_is_rejected_before_transport_or_claim(self):
        self.prepare()
        plan = self.directory / "plan.json"
        content = json.loads(plan.read_bytes())
        content["unauthorized_change"] = True
        plan.write_text(json.dumps(content), encoding="utf-8")
        self.approval = hashlib.sha256(plan.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "batch_plan_mismatch"):
            self.execute()
        self.assertEqual(self.requests, [])
        self.assertFalse((self.directory / "claim.json").exists())

    def test_changed_prepared_snapshot_is_rejected_before_any_attempt(self):
        self.prepare()
        path = self.directory / "case-01/booking.sqlite3"
        with closing(sqlite3.connect(path)) as connection:
            with connection:
                changed = connection.execute("""UPDATE airline_entities SET version=version+1
                    WHERE kind='reservation' AND entity_id='4WEVK0'""").rowcount
        self.assertEqual(changed, 1)
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(self.requests, [])
        self.assertFalse((self.directory / "claim.json").exists())

    def test_unknown_first_request_halts_second_case_and_retains_full_reserve(self):
        self.prepare()
        report = self.execute(lambda case: self.adapter_factory(case, timeout=True))
        self.assertEqual(report["status"], "stopped")
        self.assertEqual(self.requests, ["AFTERSALES-HOLDOUT-01"])
        self.assertNotIn("local-only timeout marker", json.dumps(report))
        before_read = self.file_digests()
        status = batch.inspect(self.directory)
        self.assertEqual(status["status"], "stopped")
        budget = status["provider_budget"]
        self.assertEqual((budget["attempts_reserved"], budget["unknown_attempts"]), (1, 1))
        self.assertEqual(budget["unresolved_reserved_microusd"], DEFAULT_RESERVATION_MICROUSD)
        with self.assertRaisesRegex(ValueError, "batch_already_claimed"):
            self.execute()
        self.assertEqual(self.requests, ["AFTERSALES-HOLDOUT-01"])
        self.assertEqual(self.file_digests(), before_read)

    def test_second_case_unknown_retains_first_case_result_and_does_not_retry(self):
        self.prepare()
        report = self.execute(lambda case: self.adapter_factory(case, timeout=case["id"].endswith("-02")))
        self.assertEqual(report["status"], "stopped")
        self.assertEqual(self.requests, ["AFTERSALES-HOLDOUT-01"] * 4 + ["AFTERSALES-HOLDOUT-02"])
        budget = batch.inspect(self.directory)["provider_budget"]
        self.assertEqual((budget["settled_attempts"], budget["unknown_attempts"]), (4, 1))
        outcome = json.loads((self.directory / "case-01-result.json").read_bytes())
        self.assertEqual(outcome["id"], "AFTERSALES-HOLDOUT-01")
        self.assertEqual(outcome["candidate"]["state"], "answer")

    def test_interrupted_process_readback_does_not_replay_claim_or_pending_attempt(self):
        self.prepare()
        with self.assertRaises(KeyboardInterrupt):
            self.execute(lambda case: self.adapter_factory(case, interrupt=True))
        self.assertEqual(self.requests, ["AFTERSALES-HOLDOUT-01"])
        self.assertTrue((self.directory / "claim.json").is_file())
        before_read = self.file_digests()
        status = batch.inspect(self.directory)
        self.assertEqual(status["status"], "claimed")
        budget = status["provider_budget"]
        self.assertEqual((budget["attempts_reserved"], budget["pending_attempts"]), (1, 1))
        self.assertEqual(budget["unresolved_reserved_microusd"], DEFAULT_RESERVATION_MICROUSD)
        with self.assertRaisesRegex(ValueError, "batch_already_claimed"):
            self.execute()
        self.assertEqual(self.requests, ["AFTERSALES-HOLDOUT-01"])
        self.assertEqual(self.file_digests(), before_read)

    def test_cost_cap_blocks_fourth_dispatch_after_three_maximum_settlements(self):
        self.prepare()
        # Three fully consumed reservations fit below the $1 cap. There is
        # insufficient headroom to reserve the fourth physical request.
        usage = {"prompt_tokens": 1_048_576, "completion_tokens": 1024, "total_tokens": 1_049_600,
                 "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 1_048_576}
        report = self.execute(lambda case: self.adapter_factory(case, usage=usage))
        self.assertEqual(report["status"], "stopped")
        self.assertEqual(self.requests, ["AFTERSALES-HOLDOUT-01"] * 3)
        budget = batch.inspect(self.directory)["provider_budget"]
        self.assertEqual((budget["attempts_reserved"], budget["settled_attempts"]), (3, 3))
        self.assertEqual(budget["charged_microusd"], 3 * DEFAULT_RESERVATION_MICROUSD)
        self.assertLess(budget["remaining_microusd"], DEFAULT_RESERVATION_MICROUSD)

    def test_live_batch_contract_uses_fixed_endpoint_and_never_persists_credential(self):
        dummy_key = "sk-offline-batch-placeholder"
        reader = Mock(return_value=dummy_key)
        calls = []
        delegate = None

        def fake_network(_transport, request):
            nonlocal delegate
            self.assertEqual(str(request.url), "https://api.deepseek.com/chat/completions")
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.headers["authorization"], f"Bearer {dummy_key}")
            self.assertTrue((self.directory / "claim.json").is_file())
            body = request.read()
            for value in (dummy_key, "4WEVK0", "credit_card_5787244", "refund_cents", "reservation_id"):
                self.assertNotIn(value.encode(), body)
            messages = json.loads(body)["messages"]
            # The new case starts a new prompt, so each simulated provider
            # conversation begins with its own action history.
            if not any(row["role"] == "assistant" for row in messages):
                delegate = make_mock_handler([], set())
            calls.append(request)
            request.headers.pop("authorization")
            self.assertIsNotNone(delegate)
            return delegate(request)

        with patch.object(batch, "LIVE_DIRECTORY", self.directory):
            self.prepare(mode="live")
            self.assertEqual(batch.preflight(self.directory)["mode"], "live")
            reader.assert_not_called()
            with patch.object(httpx.HTTPTransport, "handle_request", fake_network):
                report = batch.execute(self.directory, approval=self.approval, key_reader=reader)
                with self.assertRaisesRegex(ValueError, "batch_already_claimed"):
                    batch.execute(self.directory, approval=self.approval, key_reader=reader)
        reader.assert_called_once_with()
        self.assertEqual((report["status"], report["mode"]), ("passed", "live"))
        self.assertEqual(report["real_request_upper_bound"], 7)
        self.assertEqual(len(calls), 7)
        for path in self.directory.rglob("*"):
            if path.is_file():
                self.assertNotIn(dummy_key.encode(), path.read_bytes())

    def file_digests(self):
        return {str(path.relative_to(self.directory)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in self.directory.rglob("*") if path.is_file()}
