"""Verify the live worker boundary with synthetic credentials and offline transport."""

from contextlib import nullcontext, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / name) for name in ("src", "scripts", "experiments/airline_business")]

import airline_postgres_aftersales as worker
import airline_postgres_web as cli
from run_aftersales_pair import ACTOR, KEYS, WORKSPACE, business_digest, seed
from run_aftersales_provider_probe import completion
from support_workbench.airline.aftersales_provider_dispatch import (
    initialize_aftersales_provider_runs, list_dispatches,
)
from support_workbench.airline.bootstrap import SetupError, validate_sources
from support_workbench.airline.policy_index import PolicyIndex
from support_workbench.airline.provider_store import ProviderBudgetStore
from support_workbench.airline_postgres import PostgresQueueStore
from support_workbench.airline_postgres_state import AFTERSALES_BUDGET_FILE, AFTERSALES_LIVE_BUDGET_CONFIG


SYNTHETIC_KEY = "sk-" + "synthetic-aftersales-test-key"
FLAGS = ("--postgres", "--agent-fixture", "--policy-index")


class PostgresAftersalesLiveCLI(unittest.TestCase):
    @staticmethod
    def invoke(command, *flags):
        return cli.main([command, "--state", "runtime/airline-a12-unit-boundary", *FLAGS, *flags])

    def test_invalid_live_flags_refuse_before_state_or_secret_access(self):
        with patch.object(cli, "state_path") as path, patch.object(cli, "_read_provider_key") as read:
            for command, flags in (
                ("worker", ("--aftersales-live", "--once")),
                ("worker", ("--aftersales-fixture", "--once", "--provider-key-stdin")),
                ("api", ("--aftersales-live", "--port", "18239", "--provider-key-stdin")),
                ("api", ("--aftersales-fixture", "--aftersales-live", "--port", "18239")),
            ):
                with self.subTest(command=command, flags=flags), redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as stopped:
                        self.invoke(command, *flags)
                    self.assertEqual(stopped.exception.code, 2)
            path.assert_not_called()
            read.assert_not_called()

    def test_live_worker_requires_matching_state_before_reading_credential(self):
        fake_path = ROOT / "runtime/airline-a12-unit-boundary"
        with patch.object(cli, "state_path", return_value=fake_path), \
                patch.object(cli, "_framework"), patch.object(PolicyIndex, "load", return_value=None), \
                patch.object(cli, "load_state", side_effect=SetupError("postgres_state_marker_mismatch")) as load, \
                patch.object(cli, "_read_provider_key") as read, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as stopped:
                self.invoke("worker", "--aftersales-live", "--once", "--provider-key-stdin")
            self.assertEqual(stopped.exception.code, 2)
            load.assert_called_once_with(fake_path, index=None, aftersales=True, aftersales_live=True)
            read.assert_not_called()

    def test_live_api_constructs_enqueue_side_without_worker_credential(self):
        state = SimpleNamespace(
            workspace=WORKSPACE, repository=Mock(), store=Mock(spec=PostgresQueueStore), token_hashes={},
            config={"dsn": "unused"},
            metadata={"booking_end": "2024-05-30", "aftersales_provider": "deepseek-v2"},
        )
        output = io.StringIO()
        with patch.object(cli, "state_path", return_value=Path("/unused")), \
                patch.object(cli, "_framework"), \
                patch.object(cli, "validate_dsn", return_value={"port": "18212"}), \
                patch.object(cli, "load_state", return_value=state), patch.object(cli, "_read_provider_key") as read, \
                patch.object(worker, "build_aftersales") as build, patch.object(cli, "api_lock", return_value=None), \
                patch.object(cli, "bind_listener"), patch("uvicorn.Server") as server, redirect_stdout(output):
            self.assertEqual(self.invoke("api", "--aftersales-live", "--port", "18239"), 0)
            read.assert_not_called()
            self.assertIs(build.call_args.args[0], state)
            self.assertEqual(build.call_args.kwargs, {"worker": False})
            app = server.call_args.args[0].app
            capabilities, = [route.endpoint() for route in app.routes if route.path == "/agent-capabilities"]
            self.assertTrue(capabilities["aftersales_real_model_configured"])
            self.assertEqual(capabilities["query_profile"], capabilities["policy_index"]["candidate_profile"])
            self.assertTrue(capabilities["policy_index"]["query_adapter_active"])
        self.assertEqual(json.loads(output.getvalue())["provider_calls"], 0)


class PostgresAftersalesLiveWorker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source, cls.policy, _, _ = validate_sources()
        cls.booking_end = max(day for flight in cls.source["flights"].values() for day in flight["dates"])

    def test_worker_reserves_before_send_and_timeout_keeps_unknown(self):
        order_id = "00GMVN"
        fields = dict.fromkeys(KEYS) | {"flight_number": "HAT204", "cabin": "business", "reason": "change_of_plan"}
        run_id = uuid4().hex
        with tempfile.TemporaryDirectory(prefix="aftersales-live-worker-test-") as directory:
            path = Path(directory)
            service = seed(path, {"order_id": order_id, "mutations": []}, self.source, self.policy, self.booking_end)
            initialize_aftersales_provider_runs(service.repository, WORKSPACE)
            before = business_digest(service)
            budget = ProviderBudgetStore(path / AFTERSALES_BUDGET_FILE, workspace=WORKSPACE,
                                         **AFTERSALES_LIVE_BUDGET_CONFIG)
            state = SimpleNamespace(
                workspace=WORKSPACE, path=path, metadata={"aftersales_provider": "deepseek-v2"},
                config={"dsn": "unused", "queue_schema": "unused"},
            )
            queue = Mock()
            queue.effect_guard.side_effect = nullcontext
            queue.bound.side_effect = lambda _claim: nullcontext()
            queue.current_claim.return_value = {"run_id": run_id}
            queue.reserve.return_value = "queue-dispatch"
            with patch.object(worker, "AftersalesQueueStore", return_value=queue):
                runtime = worker.build_aftersales(state, service, worker=True, api_key=SYNTHETIC_KEY)

            competing_budget = ProviderBudgetStore(path / AFTERSALES_BUDGET_FILE, workspace=WORKSPACE,
                                                   **AFTERSALES_LIVE_BUDGET_CONFIG)

            def reply(_transport, request):
                self.assertEqual(request.headers["authorization"], f"Bearer {SYNTHETIC_KEY}")
                self.assertNotIn(order_id.encode(), request.content)
                self.assertEqual(competing_budget.summary()["pending_attempts"], 1)
                with service.repository.transaction(WORKSPACE) as tx:
                    dispatches = list_dispatches(tx, run_id)
                self.assertEqual(dispatches[-1]["state"], "reserved")
                if len(dispatches) > 1:
                    raise httpx.ReadTimeout("simulated usage-unknown timeout", request=request)
                return completion({"type": "tool", "name": "preview_change",
                                   "arguments": {"flight_number": "HAT204", "cabin": "business"}}, 1)

            with service.repository.transaction(WORKSPACE) as tx:
                version = tx.get("reservation", order_id)["version"]
            run = {
                "run_id": run_id, "deadline_at": time.time() + 60,
                "events": [{"event": "aftersales_input", "data": {
                    "reservation_id": order_id, "reservation_version": version, "fields": fields}}],
            }
            with patch.object(httpx.HTTPTransport, "handle_request", autospec=True, side_effect=reply) as send:
                runtime._execute(ACTOR, run)
            self.assertEqual(send.call_count, 2)
            queue.complete.assert_not_called()
            queue.finish.assert_called_once_with(
                WORKSPACE + "-aftersales", ACTOR.user_id, run_id, "unknown",
                {"stop_reason": "aftersales_provider_unknown"}, [],
            )
            summary = budget.summary()
            self.assertEqual(summary["attempts_reserved"], 2)
            self.assertEqual(summary["settled_attempts"], 1)
            self.assertEqual(summary["unknown_attempts"], 1)
            self.assertEqual(summary["unresolved_reserved_microusd"], summary["attempt_reservation_microusd"])
            self.assertEqual(business_digest(service), before)
