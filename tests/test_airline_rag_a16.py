"""A16 phase, provenance and pending-support boundaries with synthetic inputs.

The 24 temporary questions below exercise the runner contract, not the actual
contrast set or its rankings. Only PolicyIndex.load is replaced; candidate
freezing, adapter construction, artifact writing, review parsing and replay are
real local operations. No provider, old runtime or network is used.
"""
import builtins
from contextlib import ExitStack
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from experiments.airline_rag import run_a16_contrasts as runner

SOURCE = ("Synthetic policy.\n"
          "## Book flight\n"
          "Book flight uses one payment method.\n"
          "说明：待审测试原文。\n"
          "## Modify flight\n"
          "Modify flight changes use a payment method.\n"
          "Global fixture rule applies to all sections.\n"
          "No live inventory is provided here.")


class SyntheticIndex:
    def __init__(self):
        self.queries = []

    def full_policy(self):
        return {"evidence_id": "full", "text": SOURCE, "text_sha256": hashlib.sha256(SOURCE.encode()).hexdigest(),
                "source_id": runner.policy_index.SOURCE_ID, "policy_version": runner.policy_index.POLICY_VERSION,
                "char_start": 0, "char_end": len(SOURCE), "line_start": 1, "line_end": 8}

    def metadata(self):
        return {"fixture": True, "source_sha256": self.full_policy()["text_sha256"]}

    def read(self, evidence_id):
        if evidence_id not in {"parent", "child"}:
            raise AssertionError("unknown synthetic evidence")
        return {**self.full_policy(), "evidence_id": evidence_id, "parent_evidence_id": "parent",
                "title_path": ["Synthetic policy", "Modify flight"]}

    def search(self, query, limit):
        self.queries.append(query)
        if type(query) is not str or limit != 3:
            raise AssertionError("retrieval must receive text and fixed top-k")
        hit = bool(set(runner.a15.tokens(query)) & {"payment", "modify", "book"})
        return {"hits": [{**self.read("child"), "score": 1.0}] if hit else [],
                "parents": [self.read("parent")] if hit else [], "omitted_parent_ids": [],
                "query_processing": {"tokens": runner.a15.tokens(query)},
                "context_characters": len(SOURCE) if hit else 0, "complete_for_selected_parents": True,
                "all_hit_parents_included": True, "policy_version": runner.policy_index.POLICY_VERSION,
                "source_sha256": self.full_policy()["text_sha256"], "index_version": "synthetic-index",
                "retriever": "deterministic-test-fixture"}


class A16ContrastBoundaries(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="a16t-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "project"
        self.root.mkdir(mode=0o700)
        (self.root / "evidence").mkdir(mode=0o700)
        self.candidate = self.root / "data/candidates/airline-rag-a16"
        self.inputs = self.candidate / "development/inputs.jsonl"
        self.expectations = self.candidate / "review-only/expectations.json"
        self.freeze = self.root / "evidence/candidate/candidate-freeze.json"
        self.registry = self.root / "experiments/airline_rag/bilingual_glossary_v0.json"
        self.code = self.root / "experiments/airline_rag/run_a16_contrasts.py"
        self.output = self.root / "evidence/a16-test"
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name, value in (("ROOT", self.root), ("CANDIDATE", self.candidate), ("INPUTS", self.inputs),
                            ("EXPECTATIONS", self.expectations), ("FREEZE", self.freeze), ("REGISTRY", self.registry),
                            ("__file__", str(self.code))):
            self.stack.enter_context(patch.object(runner, name, value))
        self.index = SyntheticIndex()
        self.index_load = self.stack.enter_context(patch.object(runner.PolicyIndex, "load", return_value=self.index))
        self.stack.enter_context(patch.object(socket, "socket", side_effect=AssertionError("network forbidden")))
        self.stack.enter_context(patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden")))
        self.stack.enter_context(patch.object(subprocess, "Popen", side_effect=AssertionError("process forbidden")))
        self.questions = [{"case_id": "SYNTHETIC-" + str(n),
                           "input": ("改签", "付款", "Modify flight 实时库存")[n % 3]} for n in range(24)]
        glossary = {"format_version": 1, "profile_id": "synthetic-frozen-profile",
                    "source_sha256": hashlib.sha256(SOURCE.encode()).hexdigest(),
                    "translation_origin": "ai_authored_human_pending", "author_saw_development_inputs": True,
                    "candidate_only": True, "description": "Synthetic fixture only.", "limitations": [],
                    "entries": [{"concept_id": "modify", "zh_aliases": ["改签"], "english_phrase": "Modify flight"},
                                {"concept_id": "payment", "zh_aliases": ["付款"], "english_phrase": "payment"}]}
        for path in runner.public_paths():
            self.write(path, b"synthetic public file " + path.name.encode())
        self.registry.write_bytes(runner.encoded(glossary))
        self.inputs.write_bytes(runner.jsonl_bytes(self.questions))
        self.document = {"format_version": 1, "status": "human_pending", "author_saw_development_inputs": True,
                         "holdout": False, "cases": []}
        for number, question in enumerate(self.questions):
            scope = ("source_supported", "clarification_needed", "out_of_scope")[number % 3]
            group = self.group("positive", [[self.anchor(6)]])
            self.document["cases"].append({"case_id": question["case_id"], "family": "fixture-" + str(number // 3),
                "language": "mixed" if number % 3 == 2 else "zh", "status": "human_pending", "scope": scope,
                "intended_operation": "synthetic fixture; no operation executed", "fact_groups": [] if scope == "out_of_scope" else [group],
                "context_groups": [self.group("context", [[self.anchor(8)]])],
                "forbidden_inferences": ["Do not infer live inventory or authorization."], "notes": "Synthetic test only."})
        self.write(self.expectations, runner.encoded(self.document))
        self.refreeze()

    @staticmethod
    def write(path, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)

    @staticmethod
    def anchor(start, end=None):
        end = start if end is None else end
        return {"line_start": start, "line_end": end,
                "quote": "".join(SOURCE.splitlines(keepends=True)[start - 1:end])}

    @staticmethod
    def group(identifier, alternatives):
        return {"group_id": identifier, "description": "Pending synthetic support proposal.", "alternatives": alternatives}

    @staticmethod
    def snapshot(path):
        return {str(item.relative_to(path)): (item.read_bytes(), item.stat().st_mtime_ns)
                for item in path.rglob("*") if item.is_file()}

    def refreeze(self):
        paths = [*runner.public_paths(), self.expectations]
        self.write(self.freeze, runner.encoded({"format_version": 1,
            "bindings": {str(path.relative_to(self.root)): runner.file_binding(path) for path in paths}}))

    def test_retrieve_and_frozen_never_stat_or_open_review_and_only_forward_query_strings(self):
        read_bytes, stat = Path.read_bytes, Path.stat
        def public_read(path):
            if path == self.expectations:
                raise AssertionError("review read before retrieval freeze")
            return read_bytes(path)
        def public_stat(path, *args, **kwargs):
            if path == self.expectations:
                raise AssertionError("review stat before retrieval freeze")
            return stat(path, *args, **kwargs)
        seen, original = [], runner.BilingualQueryAdapter.expand
        def expand(adapter, query):
            self.assertIs(type(query), str)
            seen.append(query)
            return original(adapter, query)
        with patch.object(Path, "read_bytes", public_read), patch.object(Path, "stat", public_stat), \
                patch.object(runner.BilingualQueryAdapter, "expand", expand), \
                patch.object(runner, "load_expectations", side_effect=AssertionError("review loader during retrieval")) as review:
            self.assertEqual(runner.retrieve(self.output)["rows"], 48)
            manifest, rows = runner.frozen(self.output)
        review.assert_not_called()
        self.assertEqual(seen, [row["input"] for row in self.questions] * 2)
        self.assertEqual(len(rows), 48)
        self.assertFalse(manifest["expectations_read"])
        self.assertFalse(manifest["case_id_forwarded_to_adapter"])
        self.assertFalse(manifest["glossary_retuned"])

    def test_query_case_renaming_and_reordering_leave_rankings_and_frozen_glossary_unchanged(self):
        before = self.registry.read_bytes()
        index, questions, adapter, _ = runner.load_retrieval_inputs()
        with patch.object(builtins, "open", side_effect=AssertionError("query-time file access")), \
                patch.object(io, "open", side_effect=AssertionError("query-time file access")):
            first = runner.retrieval_rows(index, questions, adapter)
            changed = [{**row, "case_id": "RENAMED-" + str(n)} for n, row in enumerate(reversed(questions))]
            second = runner.retrieval_rows(index, changed, adapter)
        def stripped(rows):
            return sorted((runner.encoded({key: value for key, value in row.items() if key != "case_id"}) for row in rows))
        self.assertEqual(stripped(first), stripped(second))
        self.assertEqual(self.registry.read_bytes(), before)

    def test_frozen_registry_code_and_inputs_drift_stop_before_loading_index(self):
        for number, path in enumerate((self.registry, self.code, self.inputs)):
            with self.subTest(path=path):
                original = path.read_bytes()
                path.write_bytes(original + b"changed after freeze")
                calls = self.index_load.call_count
                target = self.root / "evidence" / ("rejected-" + str(number))
                with self.assertRaisesRegex(runner.ContrastError, "^freeze_binding_changed$"):
                    runner.retrieve(target)
                self.assertEqual(self.index_load.call_count, calls)
                self.assertFalse(target.exists())
                path.write_bytes(original)

    def test_line_anchors_keep_exact_newlines_and_verify_codepoint_and_utf8_positions(self):
        value = runner.line_anchor(self.anchor(3, 4), SOURCE)
        self.assertEqual(SOURCE[value["char_start"]:value["char_end"]], self.anchor(3, 4)["quote"])
        self.assertEqual(SOURCE.encode()[value["utf8_byte_start"]:value["utf8_byte_end"]].decode(), value["quote"])
        self.assertTrue(value["quote"].endswith("\n"))
        self.assertEqual(runner.line_anchor(self.anchor(8), SOURCE)["quote"], "No live inventory is provided here.")
        bad = (self.anchor(3) | {"quote": self.anchor(3)["quote"].rstrip("\n")},
               self.anchor(3) | {"line_start": True}, self.anchor(3) | {"line_end": 99},
               self.anchor(3) | {"char_start": 0}, self.anchor(3) | {"utf8_byte_end": 0},
               self.anchor(3) | {"quote": self.anchor(6)["quote"]})
        for anchor in bad:
            with self.subTest(anchor=anchor), self.assertRaisesRegex(runner.ContrastError, "^anchor_invalid$"):
                runner.line_anchor(anchor, SOURCE)

    def test_all_of_alternative_or_span_union_and_unknown_groups_do_not_create_success(self):
        first, second = [runner.line_anchor(self.anchor(line), SOURCE) for line in (3, 6)]
        groups = runner.normalize_groups([self.group("choice", [[self.anchor(3), self.anchor(6)], [self.anchor(3)]])], SOURCE)
        records = [{**first, "char_end": first["char_start"] + 5}, {**first, "char_start": first["char_start"] + 5}]
        available = runner.group_availability(groups, records, runner.policy_index.POLICY_VERSION)
        self.assertEqual([alternative["all_proposed_present"] for alternative in available["groups"][0]["alternatives"]], [False, True])
        self.assertTrue(available["all_groups_available"])
        gap = [records[0], {**records[1], "char_start": records[1]["char_start"] + 1}]
        self.assertFalse(runner.group_availability(groups, gap, runner.policy_index.POLICY_VERSION)["all_groups_available"])
        unknown = self.group("pending", [])
        self.assertIsNone(runner.group_availability([unknown], [first, second], runner.policy_index.POLICY_VERSION))
        self.assertIsNone(runner.group_availability([], [first], runner.policy_index.POLICY_VERSION))
        mixed = runner.group_availability([*groups, unknown], [first], runner.policy_index.POLICY_VERSION)
        self.assertIsNone(mixed["all_groups_available"])
        self.assertEqual(mixed["groups_without_source_alternatives"], 1)

    def test_out_of_scope_positive_support_stays_null_while_context_support_can_exist(self):
        groups = runner.normalize_groups([self.group("available", [[self.anchor(6)]])], SOURCE)
        record = runner.line_anchor(self.anchor(6), SOURCE)
        case = {"scope": "out_of_scope", "fact_groups": [], "context_groups": groups}
        self.assertIsNone(runner.case_support_availability(case, [record], runner.policy_index.POLICY_VERSION))
        self.assertTrue(runner.group_availability(case["context_groups"], [record], runner.policy_index.POLICY_VERSION)["all_groups_available"])
        with self.assertRaisesRegex(runner.ContrastError, "^expectation_invalid$"):
            runner.case_support_availability({**case, "fact_groups": groups}, [record], runner.policy_index.POLICY_VERSION)
        case["scope"] = "source_supported"
        case["fact_groups"] = groups
        self.assertTrue(runner.case_support_availability(case, [record], runner.policy_index.POLICY_VERSION)["all_groups_available"])

    def test_expectation_pending_exposure_holdout_and_out_of_scope_schema_are_required(self):
        original = deepcopy(self.document)
        for changes in ({"status": "approved"}, {"author_saw_development_inputs": False}, {"holdout": True}):
            with self.subTest(changes=changes):
                self.expectations.write_bytes(runner.encoded({**original, **changes}))
                self.refreeze()
                with self.assertRaisesRegex(runner.ContrastError, "^expectation_invalid$"):
                    runner.load_expectations(self.index, self.questions, runner.load_freeze())
        changed = deepcopy(original)
        changed["cases"][2]["fact_groups"] = [self.group("unsupported-positive", [[self.anchor(6)]])]
        self.expectations.write_bytes(runner.encoded(changed))
        self.refreeze()
        with self.assertRaisesRegex(runner.ContrastError, "^expectation_invalid$"):
            runner.load_expectations(self.index, self.questions, runner.load_freeze())

    def test_existing_output_or_partial_diagnosis_is_preserved_without_loading_inputs(self):
        runner.retrieve(self.output)
        before = self.snapshot(self.output)
        with patch.object(runner, "load_retrieval_inputs", side_effect=AssertionError("collision read inputs")):
            with self.assertRaisesRegex(runner.ContrastError, "^output_already_exists$"):
                runner.retrieve(self.output)
        self.assertEqual(self.snapshot(self.output), before)
        (self.output / "diagnostics.jsonl").write_bytes(b"existing partial diagnosis\n")
        before = self.snapshot(self.output)
        with patch.object(runner, "load_expectations", side_effect=AssertionError("collision read review")):
            with self.assertRaisesRegex(runner.ContrastError, "^artifact_collision$"):
                runner.diagnose(self.output)
        self.assertEqual(self.snapshot(self.output), before)

    def test_phase_artifact_freeze_and_config_drift_reject_before_review_without_writes(self):
        runner.retrieve(self.output)
        paths = [self.output / "retrieval.jsonl", self.output / "glossary-source-anchors.json",
                 self.output / "full-policy-reference.json", self.freeze,
                 self.output / "executed-source/experiments/airline_rag/run_a16_contrasts.py"]
        with patch.object(runner, "load_expectations", side_effect=AssertionError("review before gate")) as review:
            for path in paths:
                with self.subTest(path=path):
                    original = path.read_bytes()
                    path.write_bytes(original + b" \n")
                    before = self.snapshot(self.output)
                    with self.assertRaises(runner.ContrastError):
                        runner.diagnose(self.output)
                    self.assertEqual(self.snapshot(self.output), before)
                    path.write_bytes(original)
            with patch.object(runner, "CONFIG", {**runner.CONFIG, "top_k": 4}):
                with self.assertRaisesRegex(runner.ContrastError, "^retrieval_manifest_invalid$"):
                    runner.diagnose(self.output)
            marker = self.output / "execution-manifest.json"
            body = marker.read_bytes()
            marker.unlink()
            with self.assertRaisesRegex(runner.ContrastError, "^retrieval_phase_missing$"):
                runner.diagnose(self.output)
            marker.write_bytes(body)
        review.assert_not_called()

    def test_check_recomputes_read_only_and_nonempty_out_of_scope_candidates_are_not_positive_support(self):
        runner.retrieve(self.output)
        runner.diagnose(self.output)
        before = self.snapshot(self.output)
        self.assertTrue(runner.check(self.output)["read_only"])
        self.assertEqual(self.snapshot(self.output), before)
        rows = [json.loads(line) for line in (self.output / "diagnostics.jsonl").read_text().splitlines()]
        out_of_scope = [row for row in rows if row["scope"] == "out_of_scope"]
        self.assertEqual(len(out_of_scope), 16)
        self.assertTrue(all(row["nonempty_candidates"] for row in out_of_scope))
        for row in out_of_scope:
            self.assertIsNone(row["formal_retrieval_or_answer_score"])
            self.assertIsNone(row["contexts"]["expanded_parent"]["positive_source_support"])
            self.assertTrue(row["contexts"]["expanded_parent"]["context_group_availability"]["all_groups_available"])
        artifact = self.output / "diagnostics.jsonl"
        artifact.write_bytes(artifact.read_bytes() + b"\n")
        before = self.snapshot(self.output)
        with patch.object(runner, "load_expectations", side_effect=AssertionError("tampered check read review")) as review:
            with self.assertRaisesRegex(runner.ContrastError, "^diagnosis_artifact_changed$"):
                runner.check(self.output)
        review.assert_not_called()
        self.assertEqual(self.snapshot(self.output), before)


if __name__ == "__main__":
    unittest.main()
