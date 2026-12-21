"""Run the real aftersales provider protocol against an offline HTTP transport."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx

import test_airline_business as fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from airline_aftersales import ChineseAftersalesService
from airline_aftersales_agent import initialize_aftersales_runs
from airline_aftersales_provider_host import AftersalesProviderAgent, initialize_aftersales_provider_runs
from airline_chinese_web import ChineseAgentStore, ChineseBusinessController, chinese_app
from support_workbench.airline.aftersales_provider import AftersalesDeepSeekAdapter
from support_workbench.airline.aftersales_run_store import AftersalesRunStore
from support_workbench.airline.candidate_policy import CandidatePolicyIndex
from support_workbench.airline.contracts import Actor
from support_workbench.airline.manual_review_store import initialize_review_tasks
from support_workbench.airline.provider_store import ProviderBudgetStore, estimate_microusd
from support_workbench.airline.repository import SQLiteRepository


ORDER = "00GMVN"
START = f"/reservations/{ORDER}/aftersales-runs"
TARGET = {"target_date": "2024-05-16", "flight_number": "HAT204", "cabin": "business",
          "reason": "change_of_plan"}
TOOL_FIELDS = ("target_date", "flight_number", "cabin")
RAW_PROVIDER_TEXT = "offline-provider-marker: 已自动退款 12345.67"
FEEDBACK_PREFIX = "HOST TOOL FEEDBACK DATA"
USAGE = {"input_tokens": 100, "output_tokens": 20, "cached_input_tokens": 10}


def completion(action, number):
    return httpx.Response(200, json={
        "object": "chat.completion", "id": f"offline-completion-{number}", "model": "deepseek-flash",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(action, ensure_ascii=False)},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
                  "prompt_cache_hit_tokens": 10, "prompt_cache_miss_tokens": 90},
    })


def tool(name, **arguments):
    return {"type": "tool", "name": name, "arguments": arguments}


def last_tool_feedback(body):
    messages = body["messages"]
    latest = messages[-1]["content"]
    if not latest.startswith(FEEDBACK_PREFIX):
        return None
    return json.loads(latest.split("\n", 1)[1])


class AirlineAftersalesProviderHostTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.AirlineBusinessAcceptance.setUpClass()
        cls.source = fixture.AirlineBusinessAcceptance
        cls.index = CandidatePolicyIndex.load(profile="bilingual_glossary_v0")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.workspace = "aftersales-provider-test"
        self.repository = SQLiteRepository(self.root / "booking.sqlite3")
        self.service = ChineseAftersalesService(self.repository, self.workspace, "2024-05-30")
        self.service.seed_snapshot(deepcopy(self.source.source_subset), self.source.policy, self.source.actors)
        initialize_review_tasks(self.repository, self.workspace)
        initialize_aftersales_runs(self.repository, self.workspace)
        initialize_aftersales_provider_runs(self.repository, self.workspace)
        self.tokens = {hashlib.sha256(actor.encode()).hexdigest(): actor for actor in self.source.actors}

    def client(self, budget, handler, *, reopened=False):
        service = self.service
        if reopened:
            repository = SQLiteRepository(self.root / "booking.sqlite3")
            repository.initialize()
            service = ChineseAftersalesService(repository, self.workspace, "2024-05-30")
        controller = ChineseBusinessController(service, ChineseAgentStore(self.root / "agent.sqlite3"), self.index)
        self.addCleanup(controller.close, wait=True)
        agent = AftersalesProviderAgent(
            service, budget, adapter_factory=lambda: AftersalesDeepSeekAdapter(transport=httpx.MockTransport(handler)),
        )
        return TestClient(chinese_app(
            service, self.tokens, controller, cancellation=True, manual_review=True, aftersales_agent=agent,
        ))

    def budget(self, name="provider.sqlite3", **limits):
        return ProviderBudgetStore(self.root / name, workspace=self.workspace, **limits)

    def checked(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    @staticmethod
    def auth(actor="refund"):
        return {"Authorization": f"Bearer {actor}"}

    def start(self, client, payload):
        return self.checked(client.post(START, headers=self.auth(), json=payload))

    def protected_state(self):
        kinds = ("reservation", "flight", "profile", "request", "quote", "confirmation", "ledger", "receipt")
        with self.repository.transaction(self.workspace) as tx:
            return {kind: tx.list(kind) for kind in kinds}

    def test_actual_tool_feedback_reaches_mock_provider_without_sensitive_fields(self):
        budget = self.budget()
        before = self.protected_state()
        requests = []
        observed_reservations = []
        fields = {**TARGET, "flight_number": "HAT999", "reason": "airline_cancelled"}
        payload = {"turn_key": str(uuid4()), **fields}

        def mock_reply(request):
            body = json.loads(request.content)
            requests.append(body)
            observed_reservations.append(budget.summary()["pending_attempts"])
            number = len(requests)
            feedback = last_tool_feedback(body)
            if number == 1:
                action = tool("check_cancellation", reason=fields["reason"])
            elif number == 2 and feedback and feedback["result"].get("code") == "cancellation_airline_review":
                action = tool("read_cancellation_policy")
            elif number == 3 and feedback and feedback["result"].get("evidence_count", 0) > 0:
                action = tool("preview_change", **{k: fields[k] for k in TOOL_FIELDS})
            elif number == 4 and feedback and feedback["result"].get("code") == "flight_unavailable":
                action = tool("find_alternatives", target_date=fields["target_date"], cabin=fields["cabin"])
            elif number == 5 and feedback and feedback["result"].get("alternative_count") == 1:
                action = {"type": "answer", "message": RAW_PROVIDER_TEXT}
            else:
                action = {"type": "submit", "message": "feedback absent"}
            return completion(action, number)

        with self.client(budget, mock_reply) as client:
            result = self.start(client, payload)
            self.assertEqual(result["state"], "answer")
            self.assertEqual(result["provider_mode"], "mock_transport")
            self.assertEqual(result["counters"], {"model_calls": 5, "tool_calls": 4})
            self.assertEqual([step["tool"] for step in result["trace"]], [
                "check_cancellation", "read_cancellation_policy", "preview_change", "find_alternatives",
            ])
            self.assertEqual(result["comparison"]["change"]["code"], "flight_unavailable")
            self.assertEqual(result["comparison"]["cancellation"]["status"], "needs_review")
            self.assertEqual(result["alternatives"][0]["flight_number"], "HAT204")
            self.assertEqual(result["alternatives"][0]["delta_cents"], -64300)
            self.assertNotIn(RAW_PROVIDER_TEXT, str(result))
            self.assertNotIn("12345.67", str(result))
            self.assertEqual(self.checked(client.get("/review-tasks", headers=self.auth()))["items"], [])
            path = f"/aftersales-runs/{payload['turn_key']}"
            self.checked(client.get(path, headers=self.auth("charge")), 403)
            self.assertEqual(self.start(client, payload), result)
            self.assertEqual(self.checked(client.get(path, headers=self.auth())), result)

        self.assertEqual(len(requests), 5)
        self.assertEqual(observed_reservations, [1] * 5)
        self.assertEqual([last_tool_feedback(body)["tool"] for body in requests[1:]], [
            "check_cancellation", "read_cancellation_policy", "preview_change", "find_alternatives",
        ])
        saved = budget.attempts_for_run("refund", payload["turn_key"])
        attempts = result["provider_attempts"]
        self.assertEqual(len(attempts), 5)
        self.assertEqual({row["attempt_id"] for row in attempts}, {row["attempt_id"] for row in saved})
        self.assertEqual({row["dispatch_id"] for row in attempts}, {row["dispatch_id"] for row in saved})
        self.assertEqual(len({row["dispatch_id"] for row in attempts}), 5)
        self.assertEqual(
            [(row["dispatch_id"], row["attempt_id"]) for row in result["provider_dispatches"]],
            [(row["dispatch_id"], row["attempt_id"]) for row in attempts],
        )
        self.assertEqual([row["model_step"] for row in result["provider_dispatches"]], [1, 2, 3, 4, 5])
        for row in attempts:
            self.assertEqual((row["state"], row["usage"]), ("settled", USAGE))
            self.assertEqual(row["charged_microusd"], estimate_microusd(**USAGE))
        self.assertEqual(result["provider_budget"]["attempts_reserved"], 5)
        self.assertEqual(budget.summary()["settled_attempts"], 5)

        wire = json.dumps(requests, ensure_ascii=False)
        for token in (ORDER, "aarav_brown_5556", "gift_card_7654035", "Aarav", "1981-04-19",
                      payload["turn_key"], "refund_cents", "payment_id", "reservation_id", "owner_id", "HAT204"):
            self.assertNotIn(token, wire)
        self.assertEqual(self.protected_state(), before)

    def test_timeout_retains_reserved_amount_across_reopen_and_does_not_retry(self):
        budget = self.budget()
        calls = []
        before = self.protected_state()
        payload = {"turn_key": str(uuid4()), **TARGET}

        def timeout(request):
            calls.append(request.url.host)
            raise httpx.ReadTimeout("raw transport failure must not be displayed", request=request)

        with self.client(budget, timeout) as client:
            result = self.start(client, payload)
            self.assert_stopped(result, "aftersales_provider_unknown")
            self.assertNotIn("raw transport failure", str(result))

        reopened_budget = self.budget()
        with self.client(reopened_budget, timeout, reopened=True) as client:
            path = f"/aftersales-runs/{payload['turn_key']}"
            self.assertEqual(self.checked(client.get(path, headers=self.auth())), result)
            self.assertEqual(self.start(client, payload), result)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["provider_attempts"][0]["state"], "unknown")
        self.assertEqual(result["provider_attempts"][0]["charged_microusd"], budget.reservation_microusd)
        counters = reopened_budget.summary()
        self.assertEqual(counters["unknown_attempts"], 1)
        self.assertEqual(counters["unresolved_reserved_microusd"], budget.reservation_microusd)
        self.assertEqual(self.protected_state(), before)

    def test_attempt_and_cost_caps_block_additional_transport(self):
        def run_capped(name, **limits):
            budget = self.budget(name, **limits)
            calls = []

            def reply(request):
                calls.append(request)
                return completion(tool("check_cancellation", reason=TARGET["reason"]), len(calls))

            payload = {"turn_key": str(uuid4()), **TARGET}
            with self.client(budget, reply) as client:
                result = self.start(client, payload)
                self.assertEqual(self.start(client, payload), result)
            self.assert_stopped(result, "aftersales_provider_budget")
            self.assertEqual(len(calls), 1)
            self.assertEqual(result["trace"][0]["tool"], "check_cancellation")
            self.assertEqual(len(result["provider_attempts"]), 1)
            self.assertEqual(budget.summary()["settled_attempts"], 1)

        before = self.protected_state()
        run_capped("attempt.sqlite3", max_attempts=1)
        reservation = self.budget().reservation_microusd
        run_capped("cost.sqlite3", max_cost_microusd=reservation)
        self.assertEqual(self.protected_state(), before)

    def test_mutating_action_settles_usage_but_cannot_run_a_tool(self):
        budget = self.budget()
        before = self.protected_state()
        calls = []

        def mutate(request):
            calls.append(request)
            return completion(tool("submit", quote_id="made-up-quote"), 1)

        with self.client(budget, mutate) as client:
            result = self.start(client, {"turn_key": str(uuid4()), **TARGET})
        self.assert_stopped(result, "aftersales_provider_rejected")
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["counters"]["tool_calls"], 0)
        self.assertEqual(result["trace"], [])
        self.assertEqual(result["provider_attempts"][0]["state"], "settled")
        self.assertEqual(result["provider_attempts"][0]["usage"], USAGE)
        self.assertNotIn("made-up-quote", str(result))
        self.assertEqual(self.protected_state(), before)

    def test_order_version_changes_after_budget_reserve_without_dispatch(self):
        budget = self.budget()
        calls = []
        original_reserve = budget.reserve
        payload = {"turn_key": str(uuid4()), **TARGET}

        def reserve_then_advance_order(*args):
            attempt = original_reserve(*args)
            with self.repository.transaction(self.workspace, write=True) as tx:
                row = tx.get("reservation", ORDER)
                tx.update("reservation", ORDER, row["data"], row["version"])
            return attempt

        def handler(request):
            calls.append(request)
            return completion(tool("check_cancellation", reason=TARGET["reason"]), 1)

        with self.client(budget, handler) as client, patch.object(budget, "reserve", side_effect=reserve_then_advance_order):
            self.assertEqual(self.checked(client.post(START, headers=self.auth(), json=payload), 409)["detail"], "stale_state")
            path = f"/aftersales-runs/{payload['turn_key']}"
            self.assertEqual(self.checked(client.get(path, headers=self.auth()), 409)["detail"], "stale_state")
            self.assertEqual(self.checked(client.post(START, headers=self.auth(), json=payload), 409)["detail"], "stale_state")

        self.assertEqual(calls, [])
        rows = budget.attempts_for_run("refund", payload["turn_key"])
        self.assertEqual(len(rows), 1)
        self.assertIn(rows[0]["state"], {"reserved_unknown", "unknown"})
        self.assertEqual(rows[0]["charged_microusd"], budget.reservation_microusd)

    def test_reopen_after_interrupted_dispatch_keeps_reserve_without_replaying(self):
        class Interrupted(BaseException):
            pass

        budget = self.budget()
        run_id = str(uuid4())
        calls = []

        def interrupt(request):
            calls.append(request.url.host)
            raise Interrupted()

        # Invoke the actual host directly so the injected interruption does
        # not cancel the TestClient event loop and obscure the database state.
        agent = AftersalesProviderAgent(
            self.service, budget, adapter_factory=lambda: AftersalesDeepSeekAdapter(transport=httpx.MockTransport(interrupt)),
        )
        with self.assertRaises(Interrupted):
            agent.start(Actor("refund"), ORDER, run_id, TARGET)
        attempts = budget.attempts_for_run("refund", run_id)
        self.assertEqual(len(attempts), 1)
        attempt = attempts[0]
        self.assertEqual(attempt["state"], "reserved_unknown")

        future = time.time() + 60
        with self.client(self.budget(), interrupt, reopened=True) as client:
            with patch("airline_aftersales_agent.time.time", return_value=future):
                result = self.checked(client.get(f"/aftersales-runs/{run_id}", headers=self.auth()))
                self.assert_stopped(result, "aftersales_provider_unknown")
                self.assertEqual(self.start(client, {"turn_key": run_id, **TARGET}), result)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["provider_attempts"][0]["attempt_id"], attempt["attempt_id"])
        self.assertEqual(result["provider_attempts"][0]["dispatch_id"], attempt["dispatch_id"])
        self.assertEqual(result["provider_attempts"][0]["state"], "reserved_unknown")
        self.assertEqual(result["provider_dispatches"][0]["state"], "reserved")
        self.assertEqual(result["provider_budget"]["unresolved_reserved_microusd"], budget.reservation_microusd)

    def test_final_write_discards_expired_response_but_retains_settled_usage(self):
        budget = self.budget()
        run_id = str(uuid4())
        calls = []
        actions = [
            tool("check_cancellation", reason=TARGET["reason"]),
            tool("preview_change", **{key: TARGET[key] for key in TOOL_FIELDS}),
            {"type": "answer", "message": RAW_PROVIDER_TEXT},
        ]
        original_run = AftersalesProviderAgent._run

        def provider(request):
            calls.append(request)
            return completion(actions[len(calls) - 1], len(calls))

        def complete_then_expire(agent, actor, value):
            result = original_run(agent, actor, value)
            with self.repository.transaction(self.workspace, write=True) as tx:
                store = AftersalesRunStore(tx)
                row = store.get(run_id)
                store.update(run_id, {**row["data"], "expires_at": time.time() - 1}, row["version"])
            return result

        with self.client(budget, provider) as client, patch.object(
            AftersalesProviderAgent, "_run", complete_then_expire,
        ):
            late = self.start(client, {"turn_key": run_id, **TARGET})
            self.assert_stopped(late, "aftersales_deadline")
            result = self.checked(client.get(f"/aftersales-runs/{run_id}", headers=self.auth()))
            self.assertEqual(result, late)
            self.assert_stopped(result, "aftersales_deadline")
            self.assertNotIn(RAW_PROVIDER_TEXT, str(result))
            self.assertEqual(len(result["provider_attempts"]), 3)
            self.assertTrue(all(attempt["state"] == "settled" for attempt in result["provider_attempts"]))
            self.assertEqual(self.start(client, {"turn_key": run_id, **TARGET}), result)
        self.assertEqual(len(calls), 3)

    def assert_stopped(self, result, reason):
        self.assertEqual((result["state"], result["stop_reason"]), ("stopped", reason))
        self.assertIsNone(result["comparison"])
        self.assertEqual(result["action"]["type"], "answer")
        self.assertTrue(result["action"]["message"])
