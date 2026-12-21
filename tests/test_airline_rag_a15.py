"""A15 seen-development lexical diagnostics; no QA or model quality claims.

Small synthetic policies establish adapter boundaries. Runner fixtures exercise
phase separation and coverage accounting without accessing old evidence, labels,
private runtime state, a provider, or the network.
"""
import builtins
from contextlib import ExitStack
from copy import deepcopy
import hashlib
import json
import io
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from experiments.airline_rag.bilingual_query import BilingualQueryAdapter, QueryExpansionError
from experiments.airline_rag import bilingual_query as bilingual
from experiments.airline_rag import run_a15_diagnostics as diagnostics


POLICY = ("前言\nInsurance applies. Travel Certificate is accepted.\n"
          "Certificate and travel appear here. Basic economy has restrictions.\n")


def registry(policy=POLICY, entries=None):
    return {"format_version": 1, "profile_id": "synthetic-test-profile",
            "source_sha256": hashlib.sha256(policy.encode()).hexdigest(),
            "translation_origin": "ai_authored_human_pending", "author_saw_development_inputs": True,
            "candidate_only": True, "description": "Synthetic test vocabulary; not a policy decision.",
            "limitations": ["Translations are test proposals, not human reviewed."],
            "entries": entries if entries is not None else [
                {"concept_id": "insurance", "zh_aliases": ["保险"], "english_phrase": "insurance"},
                {"concept_id": "travel-certificate", "zh_aliases": ["旅行券", "旅行凭证"], "english_phrase": "travel certificate"},
                {"concept_id": "certificate", "zh_aliases": ["券"], "english_phrase": "certificate"},
                {"concept_id": "travel", "zh_aliases": ["旅行"], "english_phrase": "travel"},
                {"concept_id": "basic-economy", "zh_aliases": ["基础经济舱"], "english_phrase": "basic economy"}]}


class BilingualQueryBoundaries(unittest.TestCase):
    def setUp(self):
        self.adapter = BilingualQueryAdapter(registry(), POLICY)

    def test_longest_nonoverlap_keeps_original_negation_and_uses_only_matched_concepts(self):
        query = "不要使用旅行券，也不使用券；保险不代表获准取消。"
        result = self.adapter.expand(query)
        self.assertEqual(result["raw_query"], query)
        self.assertEqual(result["expanded_query"], query + "\ntravel certificate insurance")
        self.assertEqual([row["alias"] for row in result["matched_aliases"]], ["旅行券", "券", "保险"])
        self.assertNotIn("travel", result["matched_concepts"])
        self.assertEqual(result["added_terms"], ["travel", "certificate", "insurance"])
        self.assertFalse(result["policy_decision"])
        self.assertFalse(result["semantic_translation"])
        self.assertIn("不代表获准取消", "".join(row["text"] for row in result["unmapped_han_spans"]))
        for left, right in zip(result["matched_aliases"], result["matched_aliases"][1:]):
            self.assertLessEqual(left["normalized_end"], right["normalized_start"])

    def test_match_offsets_explicitly_use_nfkc_casefold_and_never_rewrite_raw_query(self):
        query = "ﬁ保险：ＢＡＳＩＣ 基础经济舱"
        result = self.adapter.expand(query)
        self.assertEqual(result["raw_query"], query)
        self.assertTrue(result["expanded_query"].startswith(query + "\n"))
        self.assertEqual(result["offset_basis"], "nfkc_casefold_query_codepoints")
        self.assertEqual(result["normalized_query"], "fi保险:basic 基础经济舱")
        match = result["matched_aliases"][0]
        self.assertEqual((match["normalized_start"], match["normalized_end"]), (2, 4))
        self.assertEqual(result["normalized_query"][match["normalized_start"]:match["normalized_end"]], "保险")
        self.assertEqual(query.index("保险"), 1)
        self.assertEqual(result["added_terms"], ["insurance", "economy"])

    def test_english_unknown_chinese_empty_and_punctuation_queries_pass_unchanged(self):
        for query in ("Can Insurance cover this?", "payment and weather", "完全没有词典中的概念", "", "!!!", "  \n"):
            with self.subTest(query=query):
                result = self.adapter.expand(query)
                self.assertEqual(result["expanded_query"], query)
                self.assertEqual(result["matched_aliases"], [])
                self.assertEqual(result["added_terms"], [])

    def test_repeated_aliases_and_existing_english_tokens_do_not_amplify_added_terms(self):
        query = "certificate 旅行券 旅行凭证 券 旅行券 保险 保险"
        first = self.adapter.expand(query)
        self.assertEqual(first, self.adapter.expand(query))
        self.assertEqual(first["added_terms"], ["travel", "insurance"])
        self.assertEqual(len(first["added_terms"]), len(set(first["added_terms"])))
        self.assertEqual(first["matched_concepts"], ["travel-certificate", "certificate", "insurance"])
        reversed_registry = registry()
        reversed_registry["entries"].reverse()
        self.assertEqual(BilingualQueryAdapter(reversed_registry, POLICY).expand(query), first)

    def test_english_expansions_bind_literal_policy_codepoints_bytes_lines_and_safe_copy(self):
        bindings = self.adapter.glossary_bindings()
        for binding in bindings:
            span = binding["first_source_occurrence"]
            start, end = span["char_start"], span["char_end"]
            self.assertEqual(POLICY[start:end], span["quote"])
            self.assertEqual(span["quote"].casefold(), binding["english_phrase"].casefold())
            self.assertEqual(POLICY.encode()[span["utf8_byte_start"]:span["utf8_byte_end"]].decode(), span["quote"])
            self.assertEqual(span["line_start"], POLICY.count("\n", 0, start) + 1)
            self.assertEqual(binding["source_sha256"], hashlib.sha256(POLICY.encode()).hexdigest())
            self.assertEqual(binding["translation_status"], "ai_authored_human_pending_not_source_translation")
        insurance = next(row for row in bindings if row["concept_id"] == "insurance")
        self.assertGreater(insurance["first_source_occurrence"]["utf8_byte_start"], insurance["first_source_occurrence"]["char_start"])
        bindings[0]["first_source_occurrence"]["quote"] = "forged"
        self.assertNotEqual(self.adapter.glossary_bindings()[0]["first_source_occurrence"]["quote"], "forged")

    def test_malformed_unicode_and_oversized_queries_reject_without_echo(self):
        for query in (None, False, 42, [], {}, b"insurance", "x" * (bilingual.MAX_INPUT_CHARACTERS + 1), "\ud800"):
            with self.subTest(type=type(query).__name__):
                with self.assertRaises(QueryExpansionError) as raised:
                    self.adapter.expand(query)
                self.assertEqual(str(raised.exception), "invalid_query")

    def test_wrong_source_unsupported_phrase_and_ambiguous_alias_registry_reject(self):
        candidates = []
        changed = registry()
        changed["source_sha256"] = "0" * 64
        candidates.append(changed)
        changed = registry()
        changed["entries"][0]["english_phrase"] = "weather"
        candidates.append(changed)
        changed = registry()
        changed["entries"][0]["english_phrase"] = "surance"  # A substring is not a literal word occurrence.
        candidates.append(changed)
        changed = registry()
        changed["entries"][1]["zh_aliases"].append("保险")
        candidates.append(changed)
        changed = registry()
        changed["entries"][0]["zh_aliases"] = ["insurance"]
        candidates.append(changed)
        changed = registry()
        changed["candidate_only"] = False
        candidates.append(changed)
        changed = registry()
        changed["answer_condition"] = "An unsupported answer must never become expansion configuration."
        candidates.append(changed)
        for candidate in (None, [], {}, *candidates):
            with self.subTest(candidate=candidate):
                with self.assertRaises(QueryExpansionError):
                    BilingualQueryAdapter(candidate, POLICY)

    def test_registry_and_added_term_limits_are_enforced_before_large_expansion(self):
        oversized = registry()
        oversized["entries"] = oversized["entries"] * 10
        with self.assertRaises(QueryExpansionError):
            BilingualQueryAdapter(oversized, POLICY)
        entries, phrases, aliases = [], [], []
        for number in range(17):
            suffix = chr(ord("a") + number)
            phrase = " ".join(prefix + suffix for prefix in ("alpha", "beta", "gamma", "delta"))
            alias = chr(0x4e00 + number)
            entries.append({"concept_id": "term-" + suffix, "zh_aliases": [alias], "english_phrase": phrase})
            phrases.append(phrase)
            aliases.append(alias)
        policy = ". ".join(phrases)
        adapter = BilingualQueryAdapter(registry(policy, entries), policy)
        with self.assertRaisesRegex(QueryExpansionError, "^query_expansion_limit$"):
            adapter.expand(" ".join(aliases))
        # The character budget is independent of term count: these 26 literal
        # words stay below 64 terms but would exceed the expanded query size.
        entries = [{"concept_id": "long-" + chr(97 + n), "zh_aliases": [chr(0x4e00 + n)],
                    "english_phrase": "a" * 79 + chr(97 + n)} for n in range(26)]
        policy = ". ".join(row["english_phrase"] for row in entries)
        adapter = BilingualQueryAdapter(registry(policy, entries), policy)
        with self.assertRaisesRegex(QueryExpansionError, "^query_expansion_limit$"):
            adapter.expand(" ".join(row["zh_aliases"][0] for row in entries))


class SyntheticIndex:
    """One explicit text fixture; only an English insurance token has a hit."""

    def full_policy(self):
        return {"evidence_id": "full", "text": POLICY, "text_sha256": hashlib.sha256(POLICY.encode()).hexdigest(),
                "source_id": "synthetic", "policy_version": "synthetic-v1", "char_start": 0, "char_end": len(POLICY)}

    def metadata(self):
        return {"fixture": True, "source_sha256": self.full_policy()["text_sha256"]}

    def read(self, evidence_id):
        if evidence_id not in {"parent", "child"}:
            raise AssertionError("unknown synthetic evidence")
        return {**self.full_policy(), "evidence_id": evidence_id, "parent_evidence_id": "parent",
                "title_path": ["Synthetic policy", "Terms"], "line_start": 1, "line_end": 3}

    def search(self, query, limit):
        if limit != 3:
            raise AssertionError("fixed top-k changed")
        hit = "insurance" in diagnostics.tokens(query)
        return {"hits": [{**self.read("child"), "score": 1.25}] if hit else [],
                "parents": [self.read("parent")] if hit else [], "omitted_parent_ids": [],
                "query_processing": {"tokens": diagnostics.tokens(query)},
                "context_characters": len(POLICY) if hit else 0, "complete_for_selected_parents": True,
                "all_hit_parents_included": True, "policy_version": "synthetic-v1",
                "source_sha256": self.full_policy()["text_sha256"], "index_version": "synthetic-index",
                "retriever": "deterministic-test-fixture"}


class A15DiagnosticPhaseBoundaries(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="a15t-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "project"
        self.root.mkdir(mode=0o700)
        (self.root / "evidence").mkdir(mode=0o700)
        self.output = self.root / "evidence/a15-test"
        self.candidate = self.root / "data/candidates/airline-rag-v1"
        self.registry_file = self.root / "experiments/airline_rag/bilingual_glossary_v0.json"
        self.runner_file = self.root / "experiments/airline_rag/run_a15_diagnostics.py"
        self.adapter_file = self.root / "experiments/airline_rag/bilingual_query.py"
        self.index = SyntheticIndex()
        self.adapter = BilingualQueryAdapter(registry(), POLICY)
        self.questions = [{"case_id": "synthetic-answerable", "input": "保险"},
                          {"case_id": "synthetic-unanswerable", "input": "insurance 实时库存"}]
        files = {self.runner_file: b"synthetic runner v1\n", self.adapter_file: b"synthetic adapter v1\n",
                 self.registry_file: diagnostics.encoded(registry()),
                 self.root / "src/support_workbench/airline/policy_index.py": b"synthetic index code\n",
                 self.root / "requirements/airline-agent.lock": b"synthetic pinned requirements\n",
                 self.candidate / "development/inputs.jsonl": diagnostics.jsonl_bytes(self.questions)}
        for relative in diagnostics.policy_index._ASSETS:
            files[self.candidate / relative] = b"synthetic public asset " + relative.encode()
        self.review_paths = {name: self.candidate / "review-only" / (name + ".json") for name in diagnostics.REVIEW_PATHS}
        files.update({path: b"synthetic review-only data\n" for path in self.review_paths.values()})
        for path, body in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name, value in (("ROOT", self.root), ("CANDIDATE", self.candidate), ("REGISTRY", self.registry_file),
                            ("REVIEW_PATHS", self.review_paths), ("__file__", str(self.runner_file))):
            self.stack.enter_context(patch.object(diagnostics, name, value))
        self.inputs = self.stack.enter_context(patch.object(diagnostics, "load_retrieval_inputs",
            side_effect=lambda: (self.index, deepcopy(self.questions), self.adapter, {"synthetic_fixture": True})))
        self.stack.enter_context(patch.object(socket, "socket", side_effect=AssertionError("network forbidden")))
        self.stack.enter_context(patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden")))
        self.stack.enter_context(patch.object(subprocess, "Popen", side_effect=AssertionError("process forbidden")))

    @staticmethod
    def snapshot(path):
        return {str(item.relative_to(path)): (item.read_bytes(), item.stat().st_mtime_ns)
                for item in path.rglob("*") if item.is_file()}

    def review_inputs(self):
        start = POLICY.index("Insurance")
        anchor = {"source_id": "synthetic", "parent_evidence_id": "parent",
                  "char_start": start, "char_end": start + len("Insurance")}
        labels, families, claims = [], [], []
        for number, question in enumerate(self.questions):
            family_id = "synthetic-family-" + str(number)
            anchors = [anchor] if number == 0 else []
            labels.append({"case_id": question["case_id"], "family_id": family_id, "language": "zh",
                           "answerability": "answerable" if number == 0 else "unanswerable",
                           "proposed_required_source_anchors": anchors})
            families.append({"family_id": family_id, "case_ids": [question["case_id"]],
                             "proposed_essential_fact_groups": [{"fact_group_id": "synthetic-fact",
                                 "proposed_support_alternatives": [{"all_of_anchors": anchors}]}] if anchors else [
                                     {"fact_group_id": "unknown-" + str(n), "proposed_support_alternatives": []}
                                     for n in (1, 2)]})
            claims.append({"case_id": question["case_id"], "input": question["input"], "family_id": family_id,
                           "optional_context_source_anchors": [], "proposed_minimum_claim_review": [
                               {"claim": "synthetic fixture claim", "support_alternatives": [{"anchors": anchors}]}] if anchors else []})
        rows = diagnostics.retrieval_rows(self.index, self.questions, self.adapter)
        reference = [{"case_id": row["case_id"], "input": row["input"],
                      "hits": [{"evidence_id": hit["evidence_id"], "score": hit["score"]} for hit in row["hits"]],
                      "expanded_parent_ids": row["expanded_parent_ids"],
                      "expanded_context_characters": row["expanded_context_characters"]}
                     for row in rows if row["method"] == "raw_bm25"]
        return self.index, labels, {"families": families}, claims, reference

    def test_query_runtime_reads_no_files_and_case_identifiers_or_order_cannot_change_expansion(self):
        with patch.object(builtins, "open", side_effect=AssertionError("query file read forbidden")), \
                patch.object(io, "open", side_effect=AssertionError("query file read forbidden")):
            self.assertEqual(self.adapter.expand("保险")["added_terms"], ["insurance"])
            first = diagnostics.retrieval_rows(self.index, self.questions, self.adapter)
            altered = [{**row, "case_id": "different-" + str(n)} for n, row in enumerate(reversed(self.questions))]
            second = diagnostics.retrieval_rows(self.index, altered, self.adapter)
        def without_ids(rows):
            return sorted(({key: value for key, value in row.items() if key != "case_id"} for row in rows),
                          key=lambda row: (row["input"], row["method"]))
        self.assertEqual(without_ids(first), without_ids(second))

    def test_retrieval_freezes_before_any_review_or_parity_source_is_read(self):
        read_bytes = Path.read_bytes
        def public_only(path):
            if path in self.review_paths.values():
                raise AssertionError("review opened during query phase")
            return read_bytes(path)
        with patch.object(diagnostics, "load_review_inputs", side_effect=AssertionError("review loader called")) as review, \
                patch.object(Path, "read_bytes", public_only):
            result = diagnostics.retrieve(self.output)
            manifest, rows = diagnostics.frozen(self.output)
        review.assert_not_called()
        self.assertEqual(result["rows"], 4)
        self.assertEqual(manifest["review_only_read"], False)
        self.assertEqual(len(rows), 4)
        self.assertEqual(manifest["formal_retrieval_or_answer_score"], None)
        self.assertFalse((self.output / "diagnosis-manifest.json").exists())

    def test_missing_phase_artifact_code_registry_or_config_drift_rejects_before_review(self):
        diagnostics.retrieve(self.output)
        execution = self.output / "execution-manifest.json"
        retrieval = self.output / "retrieval.jsonl"
        glossary_anchors = self.output / "glossary-source-anchors.json"
        snapshot = self.output / "executed-source/experiments/airline_rag/bilingual_query.py"
        mutations = ((retrieval, b"\n"), (self.adapter_file, b"changed code"),
                     (self.registry_file, b" "), (glossary_anchors, b"\n"),
                     (snapshot, b"changed archived source"))
        with patch.object(diagnostics, "load_review_inputs", side_effect=AssertionError("review before frozen gate")) as review:
            for path, suffix in mutations:
                with self.subTest(path=path):
                    original = path.read_bytes()
                    path.write_bytes(original + suffix)
                    before = self.snapshot(self.output)
                    with self.assertRaises(diagnostics.DiagnosticError):
                        diagnostics.diagnose(self.output)
                    self.assertEqual(self.snapshot(self.output), before)
                    path.write_bytes(original)
            with patch.object(diagnostics, "CONFIG", {**diagnostics.CONFIG, "top_k": 4}):
                with self.assertRaises(diagnostics.DiagnosticError):
                    diagnostics.diagnose(self.output)
            hidden = execution.with_suffix(".missing")
            execution.rename(hidden)
            with self.assertRaisesRegex(diagnostics.DiagnosticError, "^retrieval_phase_missing$"):
                diagnostics.diagnose(self.output)
            hidden.rename(execution)
        review.assert_not_called()

    def test_existing_retrieval_or_diagnosis_is_never_overwritten(self):
        diagnostics.retrieve(self.output)
        before = self.snapshot(self.output)
        with patch.object(diagnostics, "load_retrieval_inputs", side_effect=AssertionError("collision read inputs")):
            with self.assertRaisesRegex(diagnostics.DiagnosticError, "^output_already_exists$"):
                diagnostics.retrieve(self.output)
        self.assertEqual(self.snapshot(self.output), before)
        marker = self.output / "diagnostics.jsonl"
        marker.write_bytes(b"prior partial diagnosis must remain\n")
        before = self.snapshot(self.output)
        with patch.object(diagnostics, "load_review_inputs", side_effect=AssertionError("collision read review")):
            with self.assertRaisesRegex(diagnostics.DiagnosticError, "^artifact_collision$"):
                diagnostics.diagnose(self.output)
        self.assertEqual(self.snapshot(self.output), before)

    def test_diagnosis_keeps_unanswerable_support_null_and_check_never_writes(self):
        diagnostics.retrieve(self.output)
        reviews = self.review_inputs()
        with patch.object(diagnostics, "load_review_inputs", return_value=reviews):
            diagnostics.diagnose(self.output)
            before = self.snapshot(self.output)
            self.assertTrue(diagnostics.check(self.output)["read_only"])
            self.assertEqual(self.snapshot(self.output), before)
        rows = diagnostics.read_jsonl(self.output / "diagnostics.jsonl")
        no_answer = [row for row in rows if row["original_answerability"] == "unanswerable"]
        self.assertEqual(len(no_answer), 2)
        self.assertTrue(all(row["nonempty_candidates"] for row in no_answer))
        for row in no_answer:
            self.assertIsNone(row["formal_retrieval_or_answer_score"])
            for context in row["contexts"].values():
                self.assertTrue(all(value is None for value in context.values()))
        diagnostic_file = self.output / "diagnostics.jsonl"
        diagnostic_file.write_bytes(diagnostic_file.read_bytes() + b"\n")
        before = self.snapshot(self.output)
        with patch.object(diagnostics, "load_review_inputs", side_effect=AssertionError("tampered diagnosis read labels")) as loader:
            with self.assertRaisesRegex(diagnostics.DiagnosticError, "^diagnosis_artifact_changed$"):
                diagnostics.check(self.output)
        loader.assert_not_called()
        self.assertEqual(self.snapshot(self.output), before)

    def test_coverage_unions_adjacent_spans_and_ors_complete_alternatives_without_mixing_sources(self):
        def span(start, end, source="s", version="v"):
            return {"source_id": source, "policy_version": version, "char_start": start, "char_end": end}
        records = [span(0, 5), span(5, 10)]
        self.assertTrue(diagnostics.covered(2, 9, records))
        self.assertFalse(diagnostics.covered(2, 9, [span(0, 4), span(5, 10)]))
        anchor = {"source_id": "s", "char_start": 2, "char_end": 9}
        self.assertFalse(diagnostics.anchor_availability([anchor], [span(0, 5), span(5, 10, "foreign")], "v")["all_proposed_present"])
        self.assertFalse(diagnostics.anchor_availability([anchor], [span(0, 10, version="old")], "v")["all_proposed_present"])
        missing = {"source_id": "s", "char_start": 12, "char_end": 15}
        alternatives = [{"all_of_anchors": [anchor, missing]}, {"all_of_anchors": [anchor]}]
        support = diagnostics.support_availability(alternatives, records, "v")
        self.assertEqual([row["all_proposed_present"] for row in support["alternatives"]], [False, True])
        self.assertTrue(support["any_alternative_present"])
        self.assertFalse(diagnostics.support_availability(alternatives[:1], records, "v")["any_alternative_present"])
        for function in (diagnostics.anchor_availability, diagnostics.support_availability, diagnostics.fact_group_availability):
            self.assertIsNone(function([], records, "v"))
        unknown_groups = [{"fact_group_id": "unknown1", "proposed_support_alternatives": []},
                          {"fact_group_id": "unknown2", "proposed_support_alternatives": []}]
        self.assertIsNone(diagnostics.fact_group_availability(unknown_groups, records, "v"))
        mixed = diagnostics.fact_group_availability(unknown_groups + [{"fact_group_id": "supported",
            "proposed_support_alternatives": [{"all_of_anchors": [anchor]}]}], records, "v")
        self.assertIsNone(mixed["all_proposed_groups_present"])
        self.assertEqual(mixed["groups_with_source_alternatives"], 1)
        self.assertEqual(mixed["groups_without_source_alternatives"], 2)


if __name__ == "__main__":
    unittest.main()
