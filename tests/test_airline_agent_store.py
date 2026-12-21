"""Agent bookkeeping contracts using isolated files, clocks and thread races.

No app, model, tool provider, graph, real credential or network is used.
"""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from uuid import uuid4


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from support_workbench.airline.agent_store import AgentStore, AgentStoreError


class AirlineAgentStore(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="airline-agent-store-")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "agent.sqlite3"
        self.at = 1000.0
        self.store = AgentStore(self.path, clock=lambda: self.at)
        self.scope = ("airline-test", "traveler-test")

    def start(self, request="request", revision=1, key=None, store=None):
        return (store or self.store).start(*self.scope, request, revision, key or uuid4().hex)

    def get(self, run, store=None):
        return (store or self.store).get(*self.scope, run["run_id"])

    def reserve(self, run, kind="model", store=None):
        return (store or self.store).reserve(*self.scope, run["run_id"], kind)

    def complete(self, run, dispatch, result=None, store=None):
        return (store or self.store).complete(*self.scope, run["run_id"], dispatch,
                                              {"ok": True} if result is None else result)

    def finish(self, run, state="completed", action=None, transcript=None):
        return self.store.finish(*self.scope, run["run_id"], state,
                                 {"type": "answer", "message": "done"} if action is None else action,
                                 [] if transcript is None else transcript)

    def charged_calls(self, run, kind, count):
        for _ in range(count):
            self.complete(run, self.reserve(run, kind))

    def reject(self, code, operation):
        with self.assertRaises(AgentStoreError) as raised:
            operation()
        self.assertEqual(raised.exception.code, code)
        self.assertEqual(str(raised.exception), code)

    def race(self, operations):
        barrier = threading.Barrier(len(operations))
        def perform(operation):
            barrier.wait(timeout=3)
            try:
                return {"value": operation()}
            except AgentStoreError as error:
                return {"error": error.code}
        with ThreadPoolExecutor(max_workers=len(operations)) as pool:
            return list(pool.map(perform, operations))

    def test_start_idempotence_created_flag_and_uninitialized_current(self):
        self.assertIsNone(self.store.current(*self.scope, "request", 1))
        first = self.start(key="same-start")
        replay = self.start(key="same-start")
        self.assertTrue(first["created"])
        self.assertFalse(replay["created"])
        self.assertEqual(first["run_id"], replay["run_id"])
        self.assertEqual(len(first["run_id"]), 32)
        self.assertEqual(first["counters"], {"models": 0, "tools": 0, "total_models": 0, "total_tools": 0})
        self.assertEqual(self.store.current(*self.scope, "request", 1)["run_id"], first["run_id"])

    def test_lookup_start_is_query_only_and_fences_existing_expired_key(self):
        self.assertIsNone(self.store.lookup_start(*self.scope, "request", 1, "lookup-key"))
        self.assertIsNone(self.store.current(*self.scope, "request", 1))
        run = self.start(key="lookup-key")
        self.reserve(run)
        found = self.store.lookup_start(*self.scope, "request", 1, "lookup-key")
        self.assertEqual(found["run_id"], run["run_id"])
        self.assertFalse(found["created"])
        self.assertEqual(found["counters"]["total_models"], 1)
        self.reject("idempotency_conflict", lambda: self.store.lookup_start(*self.scope, "other-request", 1, "lookup-key"))
        self.reject("idempotency_conflict", lambda: self.store.lookup_start(*self.scope, "request", 2, "lookup-key"))
        self.at = run["deadline_at"]
        expired = self.store.lookup_start(*self.scope, "request", 1, "lookup-key")
        self.assertEqual(expired["state"], "unknown")
        self.assertFalse(expired["created"])
        self.assertEqual(len(expired["dispatches"]), 1)

    def test_start_key_scope_is_actor_and_workspace_across_requests_and_revisions(self):
        first = self.start(key="unique-key")
        self.reject("idempotency_conflict", lambda: self.start(request="other-request", key="unique-key"))
        self.reject("idempotency_conflict", lambda: self.start(revision=2, key="unique-key"))
        self.assertEqual(self.get(first)["state"], "running")
        other = self.store.start("other-workspace", self.scope[1], "request", 1, "unique-key")
        self.assertNotEqual(first["run_id"], other["run_id"])

    def test_unknown_scope_and_different_actor_never_expose_run_or_request(self):
        run = self.start()
        for workspace, actor in (("other", self.scope[1]), (self.scope[0], "someone-else")):
            self.reject("access_denied", lambda w=workspace, a=actor: self.store.get(w, a, run["run_id"]))
        self.reject("access_denied", lambda: self.store.get(*self.scope, "missing-run"))
        self.reject("access_denied", lambda: self.store.start(self.scope[0], "someone-else", "request", 1, "new"))
        self.reject("access_denied", lambda: self.store.current(self.scope[0], "someone-else", "request", 1))

    def test_one_running_run_even_with_a_different_start_key(self):
        run = self.start(key="first")
        self.reject("run_already_active", lambda: self.start(key="second"))
        self.assertEqual(self.get(run)["state"], "running")
        self.assertEqual(len(self.get(run)["events"]), 1)

    def test_revision_increase_fences_prior_run_and_preserves_total_budget(self):
        first = self.start(key="revision-one")
        pending = self.reserve(first)
        second = self.start(revision=2, key="revision-two")
        self.assertEqual(self.get(first)["state"], "cancelled")
        self.assertEqual(second["counters"]["total_models"], 1)
        self.assertEqual(second["counters"]["models"], 0)
        self.reject("run_not_active", lambda: self.complete(first, pending, {"type": "answer", "message": "late"}))
        self.assertIsNone(self.get(first)["action"])
        self.assertEqual(self.get(first)["dispatches"][0]["state"], "reserved_unknown")
        self.reject("stale_revision", lambda: self.start(revision=1, key="new-old-revision"))
        replay = self.start(key="revision-one")
        self.assertFalse(replay["created"])
        self.assertEqual(replay["state"], "cancelled")
        self.assertEqual(self.get(second)["revision"], 2)

    def test_per_run_model_and_tool_budgets_are_exact_and_limit_is_durable(self):
        for kind, maximum in (("model", 4), ("tool", 6)):
            with self.subTest(kind=kind):
                run = self.start(request=kind)
                self.charged_calls(run, kind, maximum)
                self.reject("run_" + kind + "_budget", lambda: self.reserve(run, kind))
                result = self.get(run)
                self.assertEqual(result["state"], "limit")
                self.assertEqual(result["counters"][kind + "s"], maximum)
                self.assertEqual(len(result["dispatches"]), maximum)
                reopened = AgentStore(self.path, clock=lambda: self.at)
                self.assertEqual(self.get(run, reopened)["state"], "limit")

    def test_request_budgets_do_not_reset_after_revision_changes_or_new_runs(self):
        for kind, per_run, total in (("model", 4, 12), ("tool", 6, 18)):
            with self.subTest(kind=kind):
                for revision in (1, 2, 3):
                    run = self.start(request=kind, revision=revision)
                    self.charged_calls(run, kind, per_run)
                    self.finish(run)
                final = self.start(request=kind, revision=4)
                self.assertEqual(final["counters"]["total_" + kind + "s"], total)
                self.reject("request_" + kind + "_budget", lambda: self.reserve(final, kind))
                self.assertEqual(self.get(final)["counters"][kind + "s"], 0)
                self.assertEqual(self.get(final)["state"], "limit")

    def test_reservation_is_charged_before_completion_and_serializes_kinds(self):
        run = self.start()
        dispatch = self.reserve(run)
        self.assertEqual(len(dispatch), 32)
        result = self.get(run)
        self.assertEqual(result["counters"]["models"], 1)
        self.assertEqual(result["dispatches"][0]["state"], "reserved_unknown")
        self.reject("dispatch_pending", lambda: self.reserve(run, "tool"))
        self.assertEqual(self.get(run)["counters"]["tools"], 0)
        self.complete(run, dispatch)
        self.assertEqual(self.get(run)["dispatches"][0]["state"], "completed")

    def test_duplicate_feedback_is_idempotent_only_for_same_result(self):
        run = self.start()
        dispatch = self.reserve(run)
        self.complete(run, dispatch, {"ok": True})
        self.complete(run, dispatch, {"ok": True})
        self.reject("dispatch_mismatch", lambda: self.complete(run, dispatch, {"ok": False}))
        self.reject("dispatch_mismatch", lambda: self.complete(run, "not-the-dispatch"))
        self.assertEqual(self.get(run)["counters"]["models"], 1)

    def test_pending_dispatch_cannot_be_hidden_by_success_or_failed_finish(self):
        run = self.start()
        dispatch = self.reserve(run)
        self.reject("dispatch_pending", lambda: self.finish(run))
        self.reject("dispatch_pending", lambda: self.finish(run, state="failed"))
        self.assertEqual(self.get(run)["state"], "running")
        self.complete(run, dispatch)
        final = self.finish(run)
        self.assertEqual(final["state"], "completed")
        self.assertEqual(final["action"]["type"], "answer")

    def test_final_action_and_transcript_are_durable_copies_without_raw_dispatch_results(self):
        run = self.start()
        dispatch = self.reserve(run)
        self.complete(run, dispatch, {"private_feedback": "internal-only"})
        action = {"type": "answer", "message": "persisted"}
        transcript = [{"role": "assistant", "content": "persisted"}]
        final = self.finish(run, action=action, transcript=transcript)
        action["message"] = "mutated"
        transcript[0]["content"] = "mutated"
        final["action"]["message"] = "mutated-again"
        reopened = AgentStore(self.path, clock=lambda: self.at)
        stored = self.get(run, reopened)
        self.assertEqual(stored["action"]["message"], "persisted")
        self.assertEqual(stored["transcript"][0]["content"], "persisted")
        self.assertNotIn("result_json", stored["dispatches"][0])
        self.assertNotIn("internal-only", str(stored))
        self.reject("run_not_active", lambda: self.finish(run, action={"type": "answer", "message": "replacement"}))

    def test_cancel_fences_late_feedback_without_refunding_or_delivering(self):
        run = self.start(key="cancel-key")
        dispatch = self.reserve(run)
        cancelled = self.store.cancel(*self.scope, run["run_id"])
        self.assertEqual(cancelled["state"], "cancelled")
        self.reject("run_not_active", lambda: self.complete(run, dispatch, {"message": "must not deliver"}))
        result = self.get(run)
        self.assertIsNone(result["action"])
        self.assertEqual(result["dispatches"][0]["discard_count"], 1)
        self.assertIsNone(result["dispatches"][0]["result_bytes"])
        self.assertEqual(result["counters"]["total_models"], 1)
        self.reject("run_not_active", lambda: self.reserve(run))
        self.assertFalse(self.start(key="cancel-key")["created"])
        new = self.start(key="explicit-new-run")
        self.assertEqual(new["counters"]["total_models"], 1)

    def test_exact_deadline_without_pending_becomes_limit_and_same_key_never_restarts(self):
        run = self.start(key="deadline-key")
        self.at = run["deadline_at"]
        self.reject("run_not_active", lambda: self.reserve(run))
        result = self.get(run)
        self.assertEqual(result["state"], "limit")
        self.assertEqual(result["reason"], "deadline_exceeded")
        self.assertEqual(result["counters"]["models"], 0)
        replay = self.start(key="deadline-key")
        self.assertFalse(replay["created"])
        self.assertEqual(replay["run_id"], run["run_id"])

    def test_exact_deadline_with_pending_becomes_unknown_and_late_response_is_discarded(self):
        run = self.start()
        dispatch = self.reserve(run, "tool")
        self.at = run["deadline_at"]
        self.reject("run_not_active", lambda: self.complete(run, dispatch, {"ok": "late"}))
        result = self.get(run)
        self.assertEqual(result["state"], "unknown")
        self.assertEqual(result["dispatches"][0]["state"], "reserved_unknown")
        self.assertEqual(result["dispatches"][0]["discard_reason"], "unknown")
        self.assertEqual(result["counters"]["total_tools"], 1)
        self.reject("run_not_active", lambda: self.finish(run))

    def test_start_and_get_finalize_expired_without_creating_a_dispatch(self):
        run = self.start(key="expire-original")
        self.at += 61
        self.assertEqual(self.get(run)["state"], "limit")
        fresh = self.start(key="explicit-restart")
        self.assertTrue(fresh["created"])
        self.assertNotEqual(fresh["run_id"], run["run_id"])
        self.assertEqual(fresh["dispatches"], [])
        self.assertEqual(fresh["counters"]["total_models"], 0)

    def test_recover_classifies_pending_as_unknown_and_never_replays(self):
        pending = self.start(request="pending", key="original-pending")
        self.reserve(pending)
        empty = self.start(request="empty")
        finished = self.start(request="finished")
        self.finish(finished)
        other = self.store.start("other-workspace", "other-actor", "other-request", 1, "other-key")
        reopened = AgentStore(self.path, clock=lambda: self.at)
        report = reopened.recover(self.scope[0])
        self.assertEqual((report["recovered"], report["unknown"], report["failed"]), (2, 1, 1))
        self.assertEqual(self.get(pending, reopened)["state"], "unknown")
        self.assertEqual(self.get(empty, reopened)["state"], "failed")
        self.assertEqual(self.get(finished, reopened)["state"], "completed")
        self.assertEqual(reopened.get("other-workspace", "other-actor", other["run_id"])["state"], "running")
        replay = self.start(request="pending", key="original-pending", store=reopened)
        self.assertFalse(replay["created"])
        self.assertEqual(replay["state"], "unknown")
        self.assertEqual(len(replay["dispatches"]), 1)
        self.assertEqual(reopened.recover(self.scope[0])["recovered"], 0)

    def test_current_uses_latest_sequence_at_equal_clock_and_same_revision_only(self):
        first = self.start()
        self.store.cancel(*self.scope, first["run_id"])
        second = self.start()
        self.assertEqual(second["started_at"], first["started_at"])
        self.assertEqual(self.store.current(*self.scope, "request", 1)["run_id"], second["run_id"])
        self.assertIsNone(self.store.current(*self.scope, "request", 2))
        self.assertEqual(self.get(second)["counters"]["total_models"], 0)

    def test_result_and_transcript_byte_limits_are_utf8_not_character_counts(self):
        run = self.start()
        dispatch = self.reserve(run)
        self.reject("result_too_large", lambda: self.complete(run, dispatch, {"text": "汉" * 40000}))
        self.assertEqual(self.get(run)["dispatches"][0]["state"], "reserved_unknown")
        self.store.finish(*self.scope, run["run_id"], "unknown", None, [])
        other = self.start(request="other")
        self.reject("transcript_too_large", lambda: self.finish(other, transcript=[{"content": "汉" * 42000}]))
        self.reject("result_too_large", lambda: self.finish(other, action={"text": "a" * 103000}))
        self.assertEqual(self.get(other)["state"], "running")

    def test_invalid_json_parameters_and_clock_have_safe_errors(self):
        run = self.start()
        self.reject("invalid_argument", lambda: self.reserve(run, []))
        self.reject("invalid_argument", lambda: self.store.finish(*self.scope, run["run_id"], [], None, []))
        self.reject("invalid_argument", lambda: self.start(revision=True))
        self.reject("invalid_argument", lambda: self.start(revision=2 ** 80))
        self.reject("invalid_argument", lambda: self.start(key="\ud800"))
        dispatch = self.reserve(run)
        self.reject("invalid_argument", lambda: self.complete(run, dispatch, {"number": float("nan")}))
        self.at = float("nan")
        self.reject("clock_unavailable", lambda: self.get(run))
        self.at = 1000
        self.assertEqual(self.get(run)["counters"]["models"], 1)

    def test_runtime_operation_does_not_recreate_a_deleted_ledger(self):
        run = self.start()
        self.path.unlink()
        self.reject("store_unavailable", lambda: self.get(run))
        self.assertFalse(self.path.exists())

    def test_cross_instance_same_key_start_has_one_created_run(self):
        other = AgentStore(self.path, clock=lambda: self.at)
        results = self.race([lambda: self.start(key="racing-key"),
                             lambda: self.start(key="racing-key", store=other)])
        self.assertTrue(all("value" in result for result in results))
        runs = [result["value"] for result in results]
        self.assertEqual(len({run["run_id"] for run in runs}), 1)
        self.assertEqual(sum(run["created"] for run in runs), 1)

    def test_cross_instance_different_keys_still_allow_one_active_run(self):
        other = AgentStore(self.path, clock=lambda: self.at)
        results = self.race([lambda: self.start(key="first-key"),
                             lambda: self.start(key="second-key", store=other)])
        self.assertEqual(sum("value" in result for result in results), 1)
        self.assertEqual([result["error"] for result in results if "error" in result], ["run_already_active"])

    def test_cross_instance_last_budget_reservation_is_atomic(self):
        for _ in range(2):
            prior = self.start()
            self.charged_calls(prior, "model", 4)
            self.finish(prior)
        run = self.start()
        self.charged_calls(run, "model", 3)
        other = AgentStore(self.path, clock=lambda: self.at)
        results = self.race([lambda: self.reserve(run), lambda: self.reserve(run, store=other)])
        self.assertEqual(sum("value" in result for result in results), 1)
        self.assertEqual([result["error"] for result in results if "error" in result], ["dispatch_pending"])
        result = self.get(run)
        self.assertEqual(result["counters"], {"models": 4, "tools": 0, "total_models": 12, "total_tools": 0})
        winner = next(result["value"] for result in results if "value" in result)
        self.complete(run, winner)
        self.reject("run_model_budget", lambda: self.reserve(run))

    def test_cancel_complete_race_never_delivers_after_terminal_fence(self):
        run = self.start()
        dispatch = self.reserve(run)
        other = AgentStore(self.path, clock=lambda: self.at)
        self.race([lambda: self.store.cancel(*self.scope, run["run_id"]),
                   lambda: self.complete(run, dispatch, {"text": "received"}, other)])
        result = self.get(run)
        self.assertEqual(result["state"], "cancelled")
        self.assertIsNone(result["action"])
        self.assertEqual(result["counters"]["total_models"], 1)
        self.reject("run_not_active", lambda: self.finish(run))

    def test_private_file_and_foreign_business_database_are_not_reused(self):
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.reject("independent_file_required", lambda: AgentStore(":memory:"))
        foreign = self.path.parent / "business.sqlite3"
        descriptor = os.open(foreign, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(descriptor)
        connection = sqlite3.connect(foreign)
        connection.execute("CREATE TABLE airline_entities (id TEXT)")
        connection.commit()
        connection.close()
        before = hashlib.sha256(foreign.read_bytes()).hexdigest()
        self.reject("store_database_not_independent", lambda: AgentStore(foreign))
        self.assertEqual(hashlib.sha256(foreign.read_bytes()).hexdigest(), before)
        os.chmod(self.path, 0o644)
        self.reject("private_store_required", lambda: AgentStore(self.path))

    def test_existing_empty_file_or_deleted_ledger_cannot_reset_budgets(self):
        empty = self.path.parent / "existing-empty.sqlite3"
        descriptor = os.open(empty, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(descriptor)
        self.reject("store_schema_mismatch", lambda: AgentStore(empty))
        self.assertEqual(empty.stat().st_size, 0)
        run = self.start()
        self.complete(run, self.reserve(run))
        connection = sqlite3.connect(self.path)
        try:
            connection.execute("PRAGMA foreign_keys=OFF")
            for table in ("airline_agent_events", "airline_agent_dispatches", "airline_agent_runs",
                          "airline_agent_requests", "airline_agent_schema"):
                connection.execute("DROP TABLE " + table)
            connection.commit()
        finally:
            connection.close()
        before = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.reject("store_schema_mismatch", lambda: AgentStore(self.path))
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), before)

    def test_missing_table_or_unique_index_and_wrong_schema_version_are_rejected(self):
        connection = sqlite3.connect(self.path)
        connection.execute("UPDATE airline_agent_schema SET version=2")
        connection.commit()
        connection.close()
        self.reject("store_schema_mismatch", lambda: AgentStore(self.path))
        connection = sqlite3.connect(self.path)
        connection.execute("UPDATE airline_agent_schema SET version=1")
        connection.execute("DROP INDEX airline_agent_one_running")
        connection.commit()
        connection.close()
        self.reject("store_schema_mismatch", lambda: AgentStore(self.path))
        connection = sqlite3.connect(self.path)
        connection.execute("DROP TABLE airline_agent_dispatches")
        connection.commit()
        connection.close()
        self.reject("store_schema_mismatch", lambda: AgentStore(self.path))


if __name__ == "__main__":
    unittest.main()
