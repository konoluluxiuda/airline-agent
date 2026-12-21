"""A17 canonical retrieval and fixture graph boundaries, never QA scoring."""
from contextlib import ExitStack
from copy import deepcopy
import builtins
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from support_workbench.airline import candidate_policy
from support_workbench.airline.candidate_policy import CandidatePolicyIndex
from support_workbench.airline.candidate_runtime import CandidateAgentController
from support_workbench.airline.policy_index import PolicyIndex, PolicyIndexError
from support_workbench.airline.agent_store import AgentStore
from support_workbench.airline.contracts import Actor, AirlineError
from support_workbench.airline.repository import SQLiteRepository
from support_workbench.airline.service import AirlineService


class CandidatePolicyBoundaries(unittest.TestCase):
    def test_legacy_postgres_booking_evidence_can_only_reopen_as_its_original_search(self):
        canonical = PolicyIndex.load()
        index = CandidatePolicyIndex.from_index(canonical, profile="bilingual_glossary_v0")
        long_query = "flight change " + "签" * 1800
        self.assertEqual(index.search_literal(long_query), canonical.search(long_query))
        query = "改签 政策关键词: Modify flight"
        stored = canonical.search(query) | {"query": query}
        self.assertTrue(index.validate_search_trace(stored, allow_legacy_booking=True))
        with self.assertRaises(PolicyIndexError):
            index.validate_search_trace(stored)
        with self.assertRaises(PolicyIndexError):
            index.validate_search_trace(stored | {"query": "cancel"}, allow_legacy_booking=True)
        expanded = index.search("请改签") | {"query": "请改签"}
        self.assertTrue(expanded["parents"])
        del expanded["input_query"]
        with self.assertRaises(PolicyIndexError):
            index.validate_search_trace(expanded, allow_legacy_booking=True)

    def test_raw_and_english_passthrough_preserve_canonical_rank_scores_and_verbatim_evidence(self):
        canonical = PolicyIndex.load()
        raw = CandidatePolicyIndex.load(profile="raw_bm25")
        bilingual = CandidatePolicyIndex.load(profile="bilingual_glossary_v0")
        for query in ("insurance cancellation", "What payment methods can I use to book a flight?", "!!!", "unknownzzzz"):
            with self.subTest(query=query):
                expected = canonical.search(query)
                actual = raw.search(query)
                self.assertEqual({key: actual[key] for key in expected}, expected)
                translated = bilingual.search(query)
                self.assertEqual({key: translated[key] for key in expected}, expected)
                self.assertEqual(translated["query_used"], query)
                self.assertEqual(translated["query_expansion"]["added_terms"], [])
                for hit in actual["hits"]:
                    self.assertEqual(raw.read(hit["evidence_id"]), canonical.read(hit["evidence_id"]))
        self.assertEqual(raw.full_policy(), canonical.full_policy())
        self.assertEqual(bilingual.full_policy(), canonical.full_policy())

    def test_candidate_replays_existing_frozen_a15_query_results_without_review_labels(self):
        # Only frozen query-only retrieval, never annotations or diagnostics.
        path = PROJECT / "evidence/airline-a15-rag-diagnostics-20261117-run2/retrieval.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        expected = [row for row in rows if row["method"] == "bilingual_glossary_bm25"]
        self.assertEqual(len(expected), 16)
        index = CandidatePolicyIndex.load(profile="bilingual_glossary_v0")
        for row in expected:
            actual = index.search(row["input"])
            self.assertEqual(actual["query_used"], row["query_used"])
            self.assertEqual(actual["query_expansion"], row["query_expansion"])
            self.assertEqual([{"evidence_id": hit["evidence_id"], "score": hit["score"]} for hit in actual["hits"]],
                             [{"evidence_id": hit["evidence_id"], "score": hit["score"]} for hit in row["hits"]])
            self.assertEqual([parent["evidence_id"] for parent in actual["parents"]], row["expanded_parent_ids"])
            self.assertEqual(actual["context_characters"], row["expanded_context_characters"])

    def test_profiles_limits_and_saved_trace_cannot_silently_fallback_or_accept_tamper(self):
        for profile in (None, False, {}, "automatic", "BILINGUAL"):
            with self.subTest(profile=profile), self.assertRaises(PolicyIndexError):
                CandidatePolicyIndex.load(profile=profile)
        for profile, maximum in (("raw_bm25", 2048), ("bilingual_glossary_v0", 1024)):
            index = CandidatePolicyIndex.load(profile=profile)
            self.assertEqual(index.search("x" * maximum)["hits"], [])
            for query in (None, False, {}, "x" * (maximum + 1)):
                with self.subTest(profile=profile, query_type=type(query).__name__), self.assertRaises(PolicyIndexError):
                    index.search(query)
            for limit in (True, 0, 4, "3"):
                with self.subTest(limit=limit), self.assertRaises(PolicyIndexError):
                    index.search("insurance", limit=limit)
            result = index.search("insurance")
            self.assertTrue(index.validate_search_trace(result))
            changed = deepcopy(result)
            changed["query_adapter"]["profile"] = "other-profile"
            with self.assertRaises(PolicyIndexError):
                index.validate_search_trace(changed)

    def test_pinned_configuration_drift_blocks_existing_index_and_new_load_without_source_changes(self):
        with tempfile.TemporaryDirectory(prefix="a17-public-assets-") as temporary:
            root = Path(temporary)
            for relative in (candidate_policy.ADAPTER_PATH, candidate_policy.GLOSSARY_PATH):
                destination = root / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes((PROJECT / relative).read_bytes())
            with patch.object(candidate_policy, "PROJECT_ROOT", root):
                index = CandidatePolicyIndex.load(profile="bilingual_glossary_v0")
                evidence_id = index.search("insurance")["hits"][0]["evidence_id"]
                path = root / candidate_policy.GLOSSARY_PATH
                path.write_bytes(path.read_bytes() + b"\n")
                for operation in (index.metadata, lambda: index.search("insurance"),
                                  lambda: index.read(evidence_id), index.full_policy,
                                  lambda: CandidatePolicyIndex.load(profile="raw_bm25")):
                    with self.subTest(operation=operation), self.assertRaises(PolicyIndexError):
                        operation()

    def test_runtime_index_has_no_review_development_private_state_or_network_reads(self):
        original_builtin, original_io, original_os = builtins.open, io.open, os.open
        def guard(original, path, *args, **kwargs):
            if not isinstance(path, int):
                value = Path(os.fsdecode(os.fspath(path)))
                if (set(value.parts) & {"review-only", "development", "runtime"}
                        or value.suffix == ".key" or value.name.startswith(".env")):
                    raise AssertionError("candidate runtime read forbidden data")
            return original(path, *args, **kwargs)
        with patch.object(builtins, "open", lambda path, *a, **k: guard(original_builtin, path, *a, **k)), \
                patch.object(io, "open", lambda path, *a, **k: guard(original_io, path, *a, **k)), \
                patch.object(os, "open", lambda path, *a, **k: guard(original_os, path, *a, **k)), \
                patch.object(socket, "socket", side_effect=AssertionError("network forbidden")), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("process forbidden")):
            index = CandidatePolicyIndex.load(profile="bilingual_glossary_v0")
            result = index.search("保险")
            self.assertEqual(result["query_adapter"]["profile"], "bilingual_glossary_v0")
            self.assertTrue(result["hits"])
            index.read(result["hits"][0]["evidence_id"])


class CandidateActualGraphBoundaries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = json.loads((PROJECT / "reference/data-first-audit-20261114/tau/data/tau2/domains/airline/db.json").read_bytes())
        reservations = {key: deepcopy(source["reservations"][key]) for key in ("0BMOWC", "00GMVN")}
        owners = {value["user_id"] for value in reservations.values()}
        cls.seed = {"users": {key: deepcopy(source["users"][key]) for key in owners},
                    "reservations": reservations,
                    "flights": {key: deepcopy(source["flights"][key]) for key in ("HAT250", "HAT008", "HAT204")}}
        cls.policy = (PROJECT / "reference/data-first-audit-20261114/tau/data/tau2/domains/airline/policy.md").read_text()
        cls.members = {"owner": {"role": "traveler", "owner_id": reservations["0BMOWC"]["user_id"]},
                       "other": {"role": "traveler", "owner_id": reservations["00GMVN"]["user_id"]}}

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="a17-graph-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = SQLiteRepository(self.root / "business.sqlite3")
        self.service = AirlineService(self.repo, clock=lambda: 1800000000.0)
        self.service.seed_snapshot(deepcopy(self.seed), self.policy, self.members)
        self.store = AgentStore(self.root / "agent.sqlite3", clock=lambda: 1800000000.0)
        self.controllers = []
        self.addCleanup(lambda: [controller.close(wait=True) for controller in self.controllers])
        self.owner, self.other = Actor("owner"), Actor("other")
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(socket, "socket", side_effect=AssertionError("network forbidden")))
        self.stack.enter_context(patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden")))
        self.stack.enter_context(patch.object(subprocess, "Popen", side_effect=AssertionError("process forbidden")))

    def controller(self, profile="bilingual_glossary_v0", store=None):
        controller = CandidateAgentController(self.service, store or self.store,
                                              policy_index=CandidatePolicyIndex.load(profile=profile))
        self.controllers.append(controller)
        return controller

    def request(self, text="保险取消", actor=None):
        actor = actor or self.owner
        return self.service.create_request(actor, "0BMOWC" if actor == self.owner else "00GMVN", text)

    def wait(self, controller, run_id):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            result = controller.get(self.owner, run_id)
            if result["state"] != "running":
                return result
            time.sleep(.01)
        self.fail("candidate fixture graph did not finish")

    def effects(self):
        with self.repo.transaction(self.service.workspace) as transaction:
            return {kind: transaction.list(kind) for kind in ("reservation", "profile", "flight", "ledger", "receipt", "quote")}

    def test_actual_graph_prefetches_searches_reads_observed_parent_and_finishes_without_business_write(self):
        controller, request = self.controller(), self.request()
        before = self.effects()
        run = self.wait(controller, controller.start(self.owner, request["request_id"], 1, "mechanism")["run_id"])
        self.assertEqual(run["state"], "completed")
        self.assertFalse(run.get("delivery_blocked", False))
        self.assertEqual(run["counters"], {"models": 3, "tools": 3, "total_models": 3, "total_tools": 3})
        self.assertEqual([item["kind"] for item in run["dispatches"]], ["tool", "model", "tool", "model", "tool", "model"])
        feedback = [item for item in run["transcript"] if item["role"] == "tool"]
        self.assertEqual([item["name"] for item in feedback], ["read_reservation", "search_policy", "read_policy"])
        searched = feedback[1]["content"]["data"]
        read = feedback[2]["content"]["data"]["evidence"]
        self.assertEqual(read, searched["parents"][0])
        self.assertEqual(searched["input_query"], request["text"])
        self.assertEqual(searched["query_adapter"]["profile"], "bilingual_glossary_v0")
        self.assertEqual(self.effects(), before)
        self.assertTrue(controller.capabilities()["mechanism_only"])
        self.assertFalse(controller.capabilities()["business_execution_performed"])

    def test_raw_empty_result_stops_with_needs_info_without_readback_or_fallback(self):
        controller, request = self.controller("raw_bm25"), self.request("完全未知中文用词")
        run = self.wait(controller, controller.start(self.owner, request["request_id"], 1, "raw-empty")["run_id"])
        self.assertEqual(run["state"], "needs_info")
        self.assertEqual((run["counters"]["models"], run["counters"]["tools"]), (2, 2))
        feedback = [item for item in run["transcript"] if item["role"] == "tool"]
        self.assertEqual([item["name"] for item in feedback], ["read_reservation", "search_policy"])
        self.assertIsNone(feedback[1]["content"]["data"]["query_expansion"])

    def test_manual_observed_readback_is_bound_to_request_revision_and_owner(self):
        controller, first = self.controller(), self.request()
        second, foreign = self.request(), self.request(actor=self.other)
        result = controller.policy_search(self.owner, first["request_id"], 1, "insurance")
        evidence_id = result["parents"][0]["evidence_id"]
        self.assertEqual(controller.policy_read(self.owner, first["request_id"], 1, evidence_id)["evidence"]["evidence_id"], evidence_id)
        for actor, request, revision in ((self.owner, second, 1), (self.other, foreign, 1), (self.other, first, 1)):
            with self.subTest(actor=actor, request=request["request_id"]), self.assertRaises(AirlineError):
                controller.policy_read(actor, request["request_id"], revision, evidence_id)
        self.service.supplement(self.owner, first["request_id"], 1, "insurance revised")
        for revision in (1, 2):
            with self.subTest(revision=revision), self.assertRaises(AirlineError):
                controller.policy_read(self.owner, first["request_id"], revision, evidence_id)

    def test_reopening_ledger_preserves_idempotency_and_cumulative_budget_without_reset(self):
        request, controller = self.request(), self.controller()
        first = self.wait(controller, controller.start(self.owner, request["request_id"], 1, "first")["run_id"])
        controller.close(wait=True)
        reopened = AgentStore(self.store.path, clock=lambda: 1800000000.0)
        second_controller = self.controller(store=reopened)
        replay = second_controller.start(self.owner, request["request_id"], 1, "first")
        self.assertEqual(replay["run_id"], first["run_id"])
        self.assertFalse(replay["created"])
        self.assertEqual(replay["counters"], first["counters"])
        for number in range(1, 4):
            run = self.wait(second_controller, second_controller.start(self.owner, request["request_id"], 1, "next-" + str(number))["run_id"])
            self.assertEqual(run["state"], "completed")
            self.assertEqual(run["counters"]["total_models"], 3 * (number + 1))
        limited = self.wait(second_controller, second_controller.start(self.owner, request["request_id"], 1, "over-budget")["run_id"])
        self.assertEqual(limited["state"], "limit")
        self.assertEqual(limited["counters"]["models"], 0)
        self.assertEqual(limited["counters"]["total_models"], 12)
        self.assertEqual(reopened.get(self.service.workspace, self.owner.user_id, first["run_id"])["counters"]["total_models"], 12)

    def test_saved_delivery_rejects_missing_readback_or_profile_trace_without_new_dispatch(self):
        controller, request = self.controller(), self.request()
        run = self.wait(controller, controller.start(self.owner, request["request_id"], 1, "trace")["run_id"])
        original_counters = deepcopy(run["counters"])
        variants = []
        missing_read = deepcopy(run)
        missing_read["transcript"] = [item for item in missing_read["transcript"] if item.get("name") != "read_policy"]
        variants.append(missing_read)
        bad_profile = deepcopy(run)
        search = next(item for item in bad_profile["transcript"] if item.get("role") == "tool" and item.get("name") == "search_policy")
        search["content"]["data"]["query_adapter"]["profile"] = "raw_bm25"
        variants.append(bad_profile)
        for variant in variants:
            blocked = controller._deliver(self.owner, variant)
            self.assertTrue(blocked["delivery_blocked"])
            self.assertIsNone(blocked["action"])
            self.assertEqual(blocked["transcript"], [])
        self.assertEqual(controller.get(self.owner, run["run_id"])["counters"], original_counters)


if __name__ == "__main__":
    unittest.main()
