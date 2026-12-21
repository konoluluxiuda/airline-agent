"""Independent provider budget tests; no provider, credentials or network."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from support_workbench.airline.provider_store import (
    CONTEXT_INPUT_TOKEN_LIMIT, DEFAULT_RESERVATION_MICROUSD,
    ProviderBudgetError, ProviderBudgetStore, estimate_microusd,
)


class AirlineProviderStore(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="airline-provider-store-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.path = self.directory / "provider.sqlite3"
        self.store = ProviderBudgetStore(self.path, workspace="instance")
        self.usage = {"input_tokens": 100, "output_tokens": 10, "cached_input_tokens": 20}

    def reserve(self, dispatch="dispatch", *, store=None, actor="owner", request="request", run="run"):
        return (store or self.store).reserve(actor, request, run, dispatch)

    def complete(self, attempt, *, store=None, usage=None, **kwargs):
        return (store or self.store).complete(attempt["attempt_id"],
                                               usage=self.usage if usage is None else usage,
                                               response_model="deepseek-flash", **kwargs)

    def reject(self, code, operation):
        with self.assertRaises(ProviderBudgetError) as raised:
            operation()
        self.assertEqual(raised.exception.code, code)
        self.assertEqual(str(raised.exception), code)

    def file_snapshot(self):
        return {str(path.relative_to(self.directory)): (path.stat().st_mode & 0o777,
                                                       hashlib.sha256(path.read_bytes()).hexdigest(),
                                                       path.stat().st_mtime_ns)
                for path in self.directory.rglob("*") if path.is_file()}

    def test_exact_conservative_bound_and_integer_decimal_rounding(self):
        self.assertEqual(DEFAULT_RESERVATION_MICROUSD, 315802)
        self.assertEqual(estimate_microusd(CONTEXT_INPUT_TOKEN_LIMIT, 1024), 315802)
        self.assertEqual(estimate_microusd(100, 10, 20), 37)
        self.assertEqual(estimate_microusd(1, 0, 1), 1)
        self.assertEqual(estimate_microusd(1000, 0, 1000), 6)
        self.assertEqual(estimate_microusd(0, 0), 0)
        for args in ((True, 0), (1.1, 1), (-1, 1), (1, 1, 2), (1048577, 1), (1, 1025)):
            self.reject("invalid_argument", lambda values=args: estimate_microusd(*values))

    def test_reserve_counts_before_result_and_summary_is_safe_global_metadata(self):
        attempt = self.reserve()
        self.assertEqual(attempt["state"], "reserved_unknown")
        self.assertEqual(attempt["reserved_microusd"], 315802)
        self.assertEqual(attempt["charged_microusd"], 315802)
        self.assertEqual(len(attempt["attempt_id"]), 32)
        summary = self.store.summary()
        self.assertEqual(summary["attempts_reserved"], 1)
        self.assertEqual(summary["pending_attempts"], 1)
        self.assertEqual(summary["unresolved_reserved_microusd"], 315802)
        self.assertFalse(summary["spending_authorized_by_store"])
        self.assertFalse(summary["automatic_retry"])
        for forbidden in ("prompt", "response", "api_key", "token", "request_id", "actor_id"):
            self.assertNotIn(forbidden, summary)
        self.assertIn("bound_assumptions", summary)
        self.assertEqual(summary["pricing"]["estimate_kind"], "peak_unit_rate_estimate_not_provider_invoice")
        summary["pricing"]["input_cache_miss"] = "mutated"
        self.assertEqual(self.store.summary()["pricing"]["input_cache_miss"], "0.30")

    def test_valid_usage_settles_exact_peak_estimate_and_retains_attempt_count(self):
        attempt = self.reserve()
        completed = self.complete(attempt, request_id="chatcmpl-public-id")
        self.assertEqual(completed["state"], "settled")
        self.assertEqual(completed["charged_microusd"], 37)
        self.assertEqual(completed["usage"], self.usage)
        self.assertEqual(completed["provider_request_id"], "chatcmpl-public-id")
        self.assertFalse(completed["estimate_is_provider_invoice"])
        summary = self.store.summary()
        self.assertEqual((summary["attempts_reserved"], summary["settled_attempts"]), (1, 1))
        self.assertEqual((summary["charged_microusd"], summary["unresolved_reserved_microusd"]), (37, 0))
        self.assertEqual(self.store.attempts_for_run("owner", "run"), [completed])

    def test_same_completion_is_idempotent_changed_usage_or_metadata_is_rejected(self):
        attempt = self.reserve()
        first = self.complete(attempt, request_id="response-1")
        self.assertEqual(first, self.complete(attempt, request_id="response-1"))
        for kwargs in ({"usage": self.usage | {"output_tokens": 11}, "request_id": "response-1"},
                       {"request_id": "response-2"}, {"request_id": "response-1", "outcome": "invalid_action"}):
            self.reject("completion_conflict", lambda options=kwargs: self.complete(attempt, **options))
        self.assertEqual(self.store.summary()["charged_microusd"], 37)

    def test_duplicate_dispatch_never_grants_another_attempt_even_after_settlement_or_restart(self):
        attempt = self.reserve()
        self.reject("duplicate_dispatch_do_not_replay", lambda: self.reserve(actor="someone", request="other", run="other"))
        self.complete(attempt)
        reopened = ProviderBudgetStore(self.path, workspace="instance")
        self.reject("duplicate_dispatch_do_not_replay", lambda: self.reserve(store=reopened))
        self.assertEqual(reopened.summary()["attempts_reserved"], 1)

    def test_missing_usage_or_response_model_keeps_full_reservation_and_has_safe_reason(self):
        for number, usage, model, reason in (
                (1, None, "deepseek-flash", "provider_usage_missing"),
                (2, self.usage, None, "provider_model_missing"),
                (3, self.usage, "untrusted-provider-text", "provider_model_mismatch")):
            with self.subTest(reason=reason):
                attempt = self.reserve(str(number))
                completed = self.store.complete(attempt["attempt_id"], usage=usage, response_model=model,
                                                request_id="safe-request")
                self.assertEqual((completed["state"], completed["reason"]), ("unknown", reason))
                self.assertEqual(completed["charged_microusd"], 315802)
                self.assertIsNone(completed["usage"])
                self.assertNotIn("untrusted-provider-text", str(completed))
                self.assertEqual(completed, self.store.complete(attempt["attempt_id"], usage=usage,
                                                               response_model=model, request_id="safe-request"))
        self.assertEqual(self.store.summary()["unknown_attempts"], 3)

    def test_invalid_usage_never_releases_reservation_or_stores_untrusted_fields(self):
        malformed = [self.usage | {"input_tokens": True}, self.usage | {"input_tokens": -1},
                     self.usage | {"output_tokens": 1025}, self.usage | {"input_tokens": 1048577},
                     self.usage | {"cached_input_tokens": 101}, {"input_tokens": 1},
                     self.usage | {"private_body": "SENSITIVE_PROVIDER_TEXT"}, []]
        for number, usage in enumerate(malformed):
            completed = self.store.complete(self.reserve(str(number))["attempt_id"],
                                            usage=usage, response_model="deepseek-flash")
            self.assertEqual((completed["state"], completed["reason"]), ("unknown", "provider_usage_invalid"))
            self.assertEqual(completed["charged_microusd"], 315802)
        self.assertEqual(self.store.summary()["charged_microusd"], 315802 * 8)
        self.assertNotIn(b"SENSITIVE_PROVIDER_TEXT", self.path.read_bytes())

    def test_non_json_or_oversized_completion_cannot_refund_the_preexisting_charge(self):
        for number, usage in enumerate(({"input_tokens": float("nan")}, {"large": "x" * 9000}, object())):
            attempt = self.reserve(str(number))
            self.reject("invalid_completion", lambda a=attempt, u=usage: self.store.complete(
                a["attempt_id"], usage=u, response_model="deepseek-flash"))
        self.assertEqual(self.store.summary()["pending_attempts"], 3)
        self.assertEqual(self.store.summary()["charged_microusd"], 315802 * 3)

    def test_unsafe_provider_request_id_is_not_persisted_or_refunded(self):
        attempt = self.reserve()
        result = self.complete(attempt, request_id="unsafe\nSECRET_BODY")
        self.assertEqual(result["reason"], "provider_request_id_invalid")
        self.assertIsNone(result["provider_request_id"])
        self.assertEqual(result["charged_microusd"], 315802)
        self.assertNotIn(b"SECRET_BODY", self.path.read_bytes())

    def test_explicit_unknown_is_durable_and_late_usage_cannot_refund_it(self):
        attempt = self.reserve()
        unknown = self.store.mark_unknown(attempt["attempt_id"], "provider_timeout")
        self.assertEqual(unknown["state"], "unknown")
        self.assertEqual(unknown, self.store.mark_unknown(attempt["attempt_id"], "provider_timeout"))
        self.reject("completion_conflict", lambda: self.store.mark_unknown(attempt["attempt_id"], "different_reason"))
        self.reject("attempt_unknown_do_not_settle", lambda: self.complete(attempt))
        reopened = ProviderBudgetStore(self.path, workspace="instance")
        self.assertEqual(reopened.attempts_for_run("owner", "run"), [unknown])
        self.assertEqual(reopened.summary()["charged_microusd"], 315802)

    def test_settled_attempt_cannot_be_changed_to_unknown(self):
        attempt = self.reserve()
        self.complete(attempt)
        self.reject("attempt_already_settled", lambda: self.store.mark_unknown(attempt["attempt_id"], "provider_timeout"))
        self.assertEqual(self.store.summary()["charged_microusd"], 37)

    def test_global_attempt_cap_does_not_reset_for_actors_requests_or_reopen(self):
        for number in range(8):
            attempt = self.reserve(str(number), actor="actor" + str(number), request="request" + str(number), run="run" + str(number))
            self.complete(attempt, usage={"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0})
        reopened = ProviderBudgetStore(self.path, workspace="instance")
        self.reject("provider_attempt_budget", lambda: self.reserve("ninth", store=reopened, request="other", run="other"))
        self.assertEqual(reopened.summary()["attempts_reserved"], 8)
        self.assertEqual(reopened.summary()["charged_microusd"], 0)

    def test_cost_cap_is_atomic_and_only_trusted_settlement_reduces_reserved_cost(self):
        path = self.directory / "cost.sqlite3"
        store = ProviderBudgetStore(path, workspace="instance", max_cost_microusd=315902)
        attempt = self.reserve(store=store)
        self.reject("provider_cost_budget", lambda: self.reserve("next", store=store))
        self.complete(attempt, store=store)
        second = self.reserve("next", store=store)
        self.assertEqual(second["charged_microusd"], 315802)
        self.assertEqual(store.summary()["charged_microusd"], 315839)
        self.assertEqual(store.summary()["remaining_microusd"], 63)

    def test_final_slot_race_across_store_instances_grants_exactly_one_reservation(self):
        path = self.directory / "race.sqlite3"
        first = ProviderBudgetStore(path, workspace="instance", max_attempts=1)
        second = ProviderBudgetStore(path, workspace="instance", max_attempts=1)
        barrier = threading.Barrier(2)
        def operation(number):
            barrier.wait(timeout=3)
            try:
                return self.reserve(str(number), store=(first, second)[number])["state"]
            except ProviderBudgetError as error:
                return error.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(operation, range(2)))
        self.assertCountEqual(result, ["reserved_unknown", "provider_attempt_budget"])
        self.assertEqual(first.summary()["attempts_reserved"], 1)
        self.assertEqual(first.summary()["charged_microusd"], 315802)

    def test_cost_only_race_grants_one_attempt_when_attempt_slots_still_remain(self):
        path = self.directory / "cost-race.sqlite3"
        stores = [ProviderBudgetStore(path, workspace="instance", max_cost_microusd=315802)
                  for _ in range(2)]
        barrier = threading.Barrier(2)
        def operation(number):
            barrier.wait(timeout=3)
            try:
                return self.reserve(str(number), store=stores[number])["state"]
            except ProviderBudgetError as error:
                return error.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(operation, range(2)))
        self.assertCountEqual(result, ["reserved_unknown", "provider_cost_budget"])
        self.assertEqual(stores[0].summary()["attempts_remaining"], 7)
        self.assertEqual(stores[0].summary()["remaining_microusd"], 0)

    def test_smaller_output_cap_is_persisted_and_usage_above_it_stays_unknown(self):
        path = self.directory / "small-output.sqlite3"
        store = ProviderBudgetStore(path, workspace="instance", max_output_tokens=32)
        attempt = self.reserve(store=store)
        self.assertEqual(attempt["reserved_microusd"], 314612)
        result = self.complete(attempt, store=store, usage=self.usage | {"output_tokens": 33})
        self.assertEqual((result["state"], result["reason"]), ("unknown", "provider_usage_invalid"))
        self.assertEqual(result["charged_microusd"], 314612)
        self.reject("provider_configuration_mismatch", lambda: ProviderBudgetStore.check(path, workspace="instance"))
        self.assertEqual(ProviderBudgetStore.check(path, workspace="instance", max_output_tokens=32)["max_output_tokens"], 32)

    def test_scope_associations_cannot_change_or_expose_other_actor_attempts(self):
        self.reserve()
        self.assertEqual(self.store.attempts_for_run("owner", "missing"), [])
        self.reject("access_denied", lambda: self.store.attempts_for_run("other", "run"))
        self.reject("access_denied", lambda: self.reserve("other", actor="other"))
        self.reject("access_denied", lambda: self.reserve("other", request="different-request"))
        self.assertEqual(self.store.summary()["attempts_reserved"], 1)

    def test_check_is_readonly_checks_config_and_does_not_create_missing_state(self):
        self.reserve()
        before = self.file_snapshot()
        self.assertEqual(ProviderBudgetStore.check(self.path, workspace="instance"), self.store.summary())
        self.assertEqual(before, self.file_snapshot())
        self.reject("provider_configuration_mismatch", lambda: ProviderBudgetStore.check(self.path, workspace="other"))
        self.reject("provider_configuration_mismatch", lambda: ProviderBudgetStore.check(self.path, workspace="instance", max_attempts=7))
        self.assertEqual(before, self.file_snapshot())
        missing = self.directory / "missing" / "provider.sqlite3"
        self.reject("provider_store_unavailable", lambda: ProviderBudgetStore.check(missing, workspace="instance"))
        self.assertFalse(missing.parent.exists())

    def test_check_rejects_wal_header_before_sqlite_can_create_wal_or_shm(self):
        with closing(sqlite3.connect(self.path)) as raw:
            self.assertEqual(raw.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            raw.execute("PRAGMA user_version=0")
            raw.commit()
        before = self.file_snapshot()
        self.assertEqual(set(before), {"provider.sqlite3"})
        self.reject("provider_store_busy", lambda: ProviderBudgetStore.check(self.path, workspace="instance"))
        self.assertEqual(before, self.file_snapshot())

    def test_check_rejects_all_existing_companions_without_writing_them(self):
        for suffix in ("-wal", "-shm", "-journal", "-mjABCD"):
            with self.subTest(suffix=suffix):
                companion = Path(str(self.path) + suffix)
                companion.touch(mode=0o600)
                before = self.file_snapshot()
                self.reject("provider_store_busy", lambda: ProviderBudgetStore.check(self.path, workspace="instance"))
                self.assertEqual(before, self.file_snapshot())
                companion.unlink()

    def test_companion_symlink_hardlink_or_public_mode_is_rejected_before_open(self):
        for suffix in ("-wal", "-shm", "-journal", "-mjABCD"):
            for kind in ("symlink", "hardlink", "public"):
                with self.subTest(suffix=suffix, kind=kind):
                    companion = Path(str(self.path) + suffix)
                    if kind == "symlink":
                        companion.symlink_to(self.directory / "nonexistent-target")
                    elif kind == "hardlink":
                        # Separate private sentinel, not the DB: its hardlink
                        # count proves companion validation itself is reached.
                        target = self.directory / "private-sentinel"
                        target.touch(mode=0o600)
                        os.link(target, companion)
                    else:
                        companion.touch(mode=0o644)
                    self.reject("private_store_required", lambda: ProviderBudgetStore.check(self.path, workspace="instance"))
                    self.reject("private_store_required", self.store.summary)
                    companion.unlink()
                    if kind == "hardlink":
                        target.unlink()
        self.assertEqual(self.store.summary()["attempts_reserved"], 0)

    def test_check_refuses_live_rollback_journal_and_does_not_recover_it(self):
        with closing(sqlite3.connect(self.path)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("PRAGMA user_version=7")
            journal = Path(str(self.path) + "-journal")
            self.assertTrue(journal.exists())
            before = self.file_snapshot()
            self.reject("provider_store_busy", lambda: ProviderBudgetStore.check(self.path, workspace="instance"))
            self.assertEqual(before, self.file_snapshot())
            writer.rollback()

    def test_check_immutable_verification_detects_concurrent_main_file_change(self):
        original = ProviderBudgetStore._verify
        changed = []
        def concurrent_change(store, raw):
            original(store, raw)
            if not changed:
                changed.append(True)
                with closing(sqlite3.connect(self.path)) as writer:
                    writer.execute("PRAGMA user_version=7")
                    writer.commit()
        with patch.object(ProviderBudgetStore, "_verify", concurrent_change):
            self.reject("provider_store_changed", lambda: ProviderBudgetStore.check(self.path, workspace="instance"))
        self.assertEqual(changed, [True])
        self.assertEqual(self.store.summary()["attempts_reserved"], 0)

    def test_lost_live_store_is_never_recreated_by_read_or_write_methods(self):
        self.reserve()
        self.path.unlink()
        self.reject("provider_store_unavailable", self.store.summary)
        self.reject("provider_store_unavailable", lambda: self.reserve("other"))
        self.assertFalse(self.path.exists())

    def test_existing_empty_foreign_or_modified_schema_is_rejected_without_repair(self):
        for name, mutation in (("empty", None), ("foreign", "CREATE TABLE other(x)"),
                               ("changed", "DROP INDEX airline_provider_run")):
            with self.subTest(name=name):
                path = self.directory / (name + ".sqlite3")
                if name == "changed":
                    ProviderBudgetStore(path, workspace="instance")
                else:
                    path.touch(mode=0o600)
                if mutation:
                    with closing(sqlite3.connect(path)) as raw:
                        raw.execute(mutation)
                        raw.commit()
                before = path.read_bytes()
                self.reject("provider_schema_mismatch", lambda p=path: ProviderBudgetStore(p, workspace="instance"))
                self.assertEqual(path.read_bytes(), before)

    def test_corrupted_accounting_is_rejected_and_never_normalized(self):
        attempt = self.reserve()
        with closing(sqlite3.connect(self.path)) as raw:
            raw.execute("UPDATE airline_provider_attempts SET charged_microusd=0 WHERE attempt_id=?", (attempt["attempt_id"],))
            raw.commit()
        self.reject("provider_accounting_mismatch", self.store.summary)
        self.reject("provider_accounting_mismatch", lambda: ProviderBudgetStore.check(self.path, workspace="instance"))

    def test_private_file_parent_hardlink_and_ancestor_symlink_boundaries(self):
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
        os.chmod(self.path, 0o644)
        self.reject("private_store_required", self.store.summary)
        os.chmod(self.path, 0o600)
        os.chmod(self.directory, 0o755)
        self.reject("private_parent_required", self.store.summary)
        os.chmod(self.directory, 0o700)
        link = self.directory / "hard.sqlite3"
        os.link(self.path, link)
        self.reject("private_store_required", self.store.summary)
        link.unlink()
        alias = self.directory / "alias"
        alias.symlink_to(self.directory, target_is_directory=True)
        self.reject("private_store_required", lambda: ProviderBudgetStore(alias / "new" / "other.sqlite3", workspace="instance"))
        self.assertFalse((self.directory / "new").exists())

    def test_strict_configuration_and_identifiers_reject_bool_and_unsupported_model(self):
        for kwargs, code in (({"max_attempts": True}, "invalid_argument"), ({"max_cost_microusd": 0}, "invalid_argument"),
                             ({"max_output_tokens": 1025}, "invalid_argument"), ({"max_output_tokens": True}, "invalid_argument"),
                             ({"model": "other-model"}, "unsupported_model")):
            self.reject(code, lambda options=kwargs: ProviderBudgetStore(self.path, workspace="instance", **options))
        self.reject("invalid_argument", lambda: self.reserve(actor=" owner "))
        self.reject("invalid_argument", lambda: self.reserve(request="hidden\ntext"))
        self.reject("invalid_argument", lambda: self.store.mark_unknown("missing", "unsafe error: SECRET"))
        self.assertEqual(self.store.summary()["attempts_reserved"], 0)


if __name__ == "__main__":
    unittest.main()
