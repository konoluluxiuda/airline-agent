"""Local fixed-RAG/full-source controls and citation integrity, not QA scores."""
from collections import Counter
from copy import deepcopy
import hashlib
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from support_workbench.airline.policy_baseline import (
    PolicyBaselineError, extractive_fixture, run_fixed_rag, run_full_context,
)
from support_workbench.airline.policy_index import PolicyIndex


class ObservedIndex:
    """Delegate real retrieval while observing local calls or injecting drift."""

    def __init__(self):
        self.index = PolicyIndex.load()
        self.calls = Counter()
        self.queries = []
        self.changed_metadata = False
        self.changed_evidence = False
        self.forged_search = False

    def metadata(self):
        self.calls["metadata"] += 1
        value = self.index.metadata()
        if self.changed_metadata:
            value["index_version"] += "-changed"
        return value

    def search(self, query, limit=3):
        self.calls["search"] += 1
        self.queries.append(query)
        value = self.index.search(query, limit)
        if self.forged_search:
            record = value["parents"][0]
            record["text"] = "!" + record["text"][1:]
            record["text_sha256"] = hashlib.sha256(record["text"].encode()).hexdigest()
        return value

    def read(self, evidence_id):
        self.calls["read"] += 1
        value = self.index.read(evidence_id)
        if self.changed_evidence:
            value["policy_version"] += "-stale"
        return value

    def full_policy(self):
        self.calls["full_policy"] += 1
        value = self.index.full_policy()
        if self.changed_evidence:
            value["policy_version"] += "-stale"
        return value


class AirlinePolicyBaseline(unittest.TestCase):
    def setUp(self):
        self.index = ObservedIndex()

    def test_fixed_rag_is_one_unmodified_query_one_generator_and_parent_context(self):
        calls = []
        query = "basic economy flight dates"

        def generate(received_query, context):
            calls.append((received_query, context))
            self.assertTrue(context["items"])
            self.assertTrue(all(item["record_type"] == "parent" for item in context["items"]))
            return extractive_fixture(received_query, context)

        result = run_fixed_rag(self.index, query, generate=generate)
        self.assertEqual(self.index.queries, [query])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], query)
        self.assertEqual(result["dispatch_counts"], {"search": 1, "generator": 1})
        self.assertLessEqual(result["context_characters"], 6000)
        self.assertEqual(result["citation_ids"], result["context_evidence_ids"])
        self.assertEqual(len(result["citation_ids"]), len(set(result["citation_ids"])))
        self.assertFalse(result["quality_evaluated"])

    def test_full_context_never_searches_and_is_an_explicit_complete_source(self):
        result = run_full_context(self.index, "保险与改签规则")
        self.assertEqual(self.index.calls["search"], 0)
        self.assertEqual(result["dispatch_counts"], {"search": 0, "generator": 1})
        self.assertEqual(result["context_characters"], 7676)
        self.assertEqual(result["source_document_count"], 1)
        self.assertEqual(len(result["citations"]), 1)
        record = result["citations"][0]
        self.assertEqual(record["record_type"], "full_policy")
        self.assertTrue(record["comparison_only"])
        self.assertFalse(record["retrieval_hit"])
        self.assertEqual(result["answer"], record["text"])

    def test_both_controls_share_generator_protocol_and_source_provenance(self):
        contexts = []

        def generate(query, context):
            contexts.append(context)
            first = context["items"][0]
            return {"answer": first["text"], "citations": [first["evidence_id"]]}

        fixed = run_fixed_rag(self.index, "basic economy", generate=generate)
        full = run_full_context(self.index, "basic economy", generate=generate)
        self.assertEqual(len(contexts), 2)
        self.assertEqual(set(contexts[0]), set(contexts[1]))
        self.assertEqual(fixed["metadata"], full["metadata"])
        self.assertEqual(fixed["generator_mode"], full["generator_mode"])
        self.assertEqual(fixed["limitations"], full["limitations"])

    def test_chinese_query_is_preserved_and_empty_search_still_runs_one_fixture(self):
        query = "现有预订能改目的地吗？"
        calls = []

        def generate(received, context):
            calls.append(received)
            self.assertEqual(context["items"], [])
            return {"answer": "", "citations": []}

        result = run_fixed_rag(self.index, query, generate=generate)
        self.assertEqual(self.index.queries, [query])
        self.assertEqual(calls, [query])
        self.assertEqual((result["status"], result["answer"], result["citations"]),
                         ("no_evidence", "", []))
        self.assertTrue(result["no_answer"])
        self.assertIn("not_proof", result["empty_reason"])
        self.assertEqual(result["dispatch_counts"]["generator"], 1)

    def test_empty_retrieval_cannot_return_a_source_less_answer(self):
        with self.assertRaises(PolicyBaselineError):
            run_fixed_rag(self.index, "现有预订能改目的地吗？", generate=lambda *_: {
                "answer": "Invented policy answer", "citations": ["invented"]})

    def test_nonempty_context_may_explicitly_abstain(self):
        result = run_fixed_rag(self.index, "basic economy", generate=lambda *_: {"answer": "", "citations": []})
        self.assertTrue(result["context_evidence_ids"])
        self.assertEqual(result["status"], "abstained")
        self.assertTrue(result["no_answer"])

    def test_invented_stale_or_child_only_citations_are_not_supplied_parent_context(self):
        child_id = self.index.index.search("basic economy")["hits"][0]["evidence_id"]
        for evidence_id in ("invented", "old-policy-version:parent:0-100", child_id):
            with self.subTest(evidence_id=evidence_id):
                with self.assertRaisesRegex(PolicyBaselineError, "citation_not_in_context"):
                    run_fixed_rag(self.index, "basic economy", generate=lambda *_: {
                        "answer": "Unscored answer", "citations": [evidence_id]})

    def test_full_context_rejects_a_valid_parent_id_not_supplied_to_generator(self):
        parent_id = self.index.index.search("basic economy")["parents"][0]["evidence_id"]
        with self.assertRaisesRegex(PolicyBaselineError, "citation_not_in_context"):
            run_full_context(self.index, "basic economy", generate=lambda *_: {
                "answer": "Unscored answer", "citations": [parent_id]})

    def test_forged_search_parent_is_rejected_before_generator(self):
        self.index.forged_search = True
        calls = []
        with self.assertRaisesRegex(PolicyBaselineError, "stale_context_evidence"):
            run_fixed_rag(self.index, "basic economy", generate=lambda *_: calls.append("unexpected"))
        self.assertEqual(calls, [])

    def test_index_version_change_during_generation_rejects_delivery(self):
        def generate(query, context):
            self.index.changed_metadata = True
            return extractive_fixture(query, context)

        with self.assertRaisesRegex(PolicyBaselineError, "policy_index_changed"):
            run_fixed_rag(self.index, "basic economy", generate=generate)

    def test_both_controls_recheck_current_citation_content_after_generation(self):
        for runner in (run_fixed_rag, run_full_context):
            with self.subTest(runner=runner.__name__):
                index = ObservedIndex()

                def generate(query, context):
                    index.changed_evidence = True
                    return extractive_fixture(query, context)

                with self.assertRaisesRegex(PolicyBaselineError, "stale_citation"):
                    runner(index, "basic economy", generate=generate)

    def test_generator_receives_defensive_copies_and_cannot_rewrite_citations(self):
        original_text = []

        def generate(_query, context):
            first = context["items"][0]
            original_text.append(first["text"])
            evidence_id = first["evidence_id"]
            first["text"] = "callback mutated its private copy"
            context["metadata"]["policy_version"] = "changed"
            return {"answer": "A claim whose semantics are deliberately not evaluated.", "citations": [evidence_id]}

        result = run_fixed_rag(self.index, "basic economy", generate=generate)
        self.assertEqual(result["citations"][0]["text"], original_text[0])
        self.assertFalse(result["citation_entailment_evaluated"])

    def test_generator_exception_is_safe_and_never_retried(self):
        calls = []

        def generate(*_):
            calls.append("generator")
            raise RuntimeError("private configuration should not be exposed")

        with self.assertRaises(PolicyBaselineError) as caught:
            run_fixed_rag(self.index, "basic economy", generate=generate)
        self.assertEqual(str(caught.exception), "generator_failed")
        self.assertEqual(calls, ["generator"])
        self.assertEqual(self.index.calls["search"], 1)

    def test_malformed_duplicate_or_unreferenced_output_is_rejected(self):
        for output in (
            {"answer": "no reference", "citations": []},
            {"answer": "missing citations"},
            {"answer": "extra field", "citations": [], "confidence": 1},
            {"answer": 1, "citations": []},
            {"answer": "tuple", "citations": ()},
        ):
            with self.subTest(output_type=type(output["answer"]).__name__):
                with self.assertRaises(PolicyBaselineError):
                    run_fixed_rag(self.index, "basic economy", generate=lambda *_: output)

        def duplicated(_query, context):
            evidence_id = context["items"][0]["evidence_id"]
            return {"answer": "duplicated reference", "citations": [evidence_id, evidence_id]}

        with self.assertRaisesRegex(PolicyBaselineError, "duplicate_citation"):
            run_fixed_rag(self.index, "basic economy", generate=duplicated)

    def test_invalid_query_never_searches_or_generates_in_either_control(self):
        for runner in (run_fixed_rag, run_full_context):
            for query in (None, False, "", "   ", "x" * 2049, "\ud800"):
                with self.subTest(runner=runner.__name__, query_type=type(query).__name__):
                    with self.assertRaisesRegex(PolicyBaselineError, "invalid_query"):
                        runner(self.index, query, generate=lambda *_: self.fail("unexpected generation"))
        self.assertEqual(self.index.calls["search"], 0)
        self.assertEqual(self.index.calls["full_policy"], 0)


if __name__ == "__main__":
    unittest.main()
