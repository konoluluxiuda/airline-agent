"""Policy provenance, exact evidence and retrieval contracts without labels.

Only the five approved v1 assets are read. Corruption probes write their own
temporary copies; no development inputs, review annotations, app or model run.
"""

from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from support_workbench.airline import policy_index as policy


class AirlinePolicyIndex(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.assets = {name: policy._read_asset(name) for name in policy._ASSETS}
        cls.source = cls.assets["source/policy.md"].decode("utf-8")
        cls.parents = policy._json(cls.assets["corpus/parents.jsonl"], lines=True)
        cls.children = policy._json(cls.assets["corpus/children.jsonl"], lines=True)
        cls.manifest = policy._json(cls.assets["manifest.json"])
        cls.index = policy.PolicyIndex.load()

    def reject(self, code, operation):
        with self.assertRaises(policy.PolicyIndexError) as raised:
            operation()
        self.assertEqual(raised.exception.code, code)
        self.assertEqual(str(raised.exception), code)

    def corpus(self):
        return deepcopy(self.parents), deepcopy(self.children)

    def temporary_assets(self, *, replace=None, missing=None):
        temporary = tempfile.TemporaryDirectory(prefix="airline-policy-index-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        base = root / policy._CANDIDATE_RELATIVE
        for name, body in self.assets.items():
            if name == missing:
                continue
            path = base / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((replace or {}).get(name, body))
        return root, base

    def corrected_range(self, row, start, end):
        row.update(policy._offsets(self.source, start, end))
        row["text"] = self.source[start:end]
        row["text_sha256"] = hashlib.sha256(row["text"].encode()).hexdigest()
        row["evidence_id"] = f"{policy.SOURCE_ID}:{row['record_type']}:{start:05d}-{end:05d}"

    def test_load_reads_only_five_explicit_assets_not_candidate_labels_or_inputs(self):
        accessed = []
        original = policy._read_asset
        def observed(name):
            accessed.append(name)
            return original(name)
        with patch.object(policy, "_read_asset", side_effect=observed):
            index = policy.PolicyIndex.load()
        self.assertEqual(accessed, ["manifest.json", "source/policy.md", "source/LICENSE",
                                    "corpus/parents.jsonl", "corpus/children.jsonl"])
        metadata = index.metadata()
        self.assertEqual(metadata["counts"], {"source_documents": 1, "parents": 6, "children": 13,
                                              "source_characters": 7676, "source_utf8_bytes": 7676})
        self.assertEqual(set(metadata["allowlist_files"]), set(accessed))
        self.assertNotIn("case_metadata", metadata)
        self.assertNotIn("model_input_file", metadata)
        self.assertTrue(metadata["candidate_only"])
        self.assertFalse(metadata["activated"])

    def test_each_asset_hash_is_pinned_including_manifest_and_license(self):
        for name, body in self.assets.items():
            with self.subTest(asset=name):
                altered = bytes([body[0] ^ 1]) + body[1:]
                root, _ = self.temporary_assets(replace={name: altered})
                with patch.object(policy, "PROJECT_ROOT", root):
                    self.reject("index_asset_mismatch", policy.PolicyIndex.load)

    def test_missing_asset_symlink_and_unlisted_path_fail_closed(self):
        root, _ = self.temporary_assets(missing="corpus/children.jsonl")
        with patch.object(policy, "PROJECT_ROOT", root):
            self.reject("index_asset_unavailable", policy.PolicyIndex.load)
        root, base = self.temporary_assets()
        original = base / "source/policy.md"
        elsewhere = root / "other-policy.md"
        elsewhere.write_bytes(original.read_bytes())
        original.unlink()
        original.symlink_to(elsewhere)
        with patch.object(policy, "PROJECT_ROOT", root):
            self.reject("index_asset_symlink_rejected", policy.PolicyIndex.load)
        self.reject("index_asset_not_allowed", lambda: policy._read_asset("review-only/forbidden.json"))

    def test_manifest_authority_version_candidate_flags_and_index_allowlist_are_checked(self):
        changes = {"authority_kind": "real_airline", "policy_version": "other-policy",
                   "snapshot_commit": "other-revision", "activated": True, "candidate_only": False,
                   "candidate_version": "v0", "source_url": "https://example.invalid/other-domain",
                   "index_file_allowlist": ["corpus/children.jsonl", "review-only/forbidden.json"]}
        for key, value in changes.items():
            with self.subTest(field=key):
                manifest = deepcopy(self.manifest)
                manifest[key] = value
                self.reject("index_manifest_invalid", lambda: policy._validate_manifest(manifest))

    def test_records_match_original_text_hash_all_offsets_and_full_coverage(self):
        for kind, records in (("parent", self.parents), ("child", self.children)):
            end = 0
            for original in records:
                evidence = self.index.read(original["evidence_id"])
                self.assertEqual(evidence["char_start"], end)
                end = evidence["char_end"]
                self.assertEqual(evidence["text"], self.source[evidence["char_start"]:end])
                raw = self.source.encode()
                self.assertEqual(raw[evidence["utf8_byte_start"]:evidence["utf8_byte_end"]].decode(), evidence["text"])
                self.assertEqual(evidence["text_sha256"], hashlib.sha256(evidence["text"].encode()).hexdigest())
                self.assertEqual(evidence["record_type"], kind)
                self.assertEqual(evidence["domain"], "airline")
            self.assertEqual(end, len(self.source))

    def test_verbatim_offsets_type_and_source_metadata_tampering_are_rejected(self):
        changes = {"text": "modified policy", "text_sha256": "0" * 64,
                   "utf8_byte_start": 1, "line_end": 999, "char_start": False,
                   "authority_kind": "real_airline", "policy_version": "stale",
                   "evidence_id": "invented-id", "activated": True}
        for key, value in changes.items():
            with self.subTest(field=key):
                parents, children = self.corpus()
                children[0][key] = value
                self.reject("index_corpus_invalid", lambda: policy.PolicyIndex(self.source, parents, children))

    def test_gap_overlap_partial_coverage_and_oversized_child_are_rejected(self):
        for end in (891, 893, 901):
            with self.subTest(end=end):
                parents, children = self.corpus()
                self.corrected_range(children[0], 0, end)
                self.reject("index_corpus_invalid", lambda: policy.PolicyIndex(self.source, parents, children))
        parents, children = self.corpus()
        self.corrected_range(children[-1], children[-1]["char_start"], len(self.source) - 1)
        self.reject("index_corpus_invalid", lambda: policy.PolicyIndex(self.source, parents, children))

    def test_parent_membership_duplicate_records_title_path_and_extra_fields_are_rejected(self):
        mutations = [
            lambda parents, children: children[0].update(parent_evidence_id=parents[1]["evidence_id"]),
            lambda parents, children: children.__setitem__(1, deepcopy(children[0])),
            lambda parents, children: children[0].update(title_path=["Airline Agent Policy", "Invented heading"]),
            lambda parents, children: children[0].update(hidden_answer="forbidden"),
            lambda parents, children: parents[0].update(title_path=["Airline Agent Policy", "Wrong root heading"]),
        ]
        for mutation in mutations:
            parents, children = self.corpus()
            mutation(parents, children)
            self.reject("index_corpus_invalid", lambda: policy.PolicyIndex(self.source, parents, children))

    def test_utf8_and_line_offsets_are_computed_from_original_characters(self):
        self.assertEqual(policy._offsets("é\n汉x\n", 2, 3), {
            "char_start": 2, "char_end": 3, "utf8_byte_start": 3, "utf8_byte_end": 6,
            "line_start": 2, "line_end": 2})

    def test_bm25_known_formula_document_frequency_and_repeated_query_terms(self):
        bm25 = policy._BM25([{"evidence_id": "a", "text": "cat cat"},
                             {"evidence_id": "b", "text": "cat dog"}])
        hits = bm25.search("cat", 3)
        idf = math.log1p((2 - 2 + 0.5) / (2 + 0.5))
        self.assertEqual([row["evidence_id"] for row in hits], ["a", "b"])
        self.assertAlmostEqual(hits[0]["score"], idf * 2 * 2.2 / 3.2, places=15)
        self.assertAlmostEqual(hits[1]["score"], idf, places=15)
        self.assertEqual(hits, bm25.search("cat cat cat", 3))

    def test_bm25_stable_ties_text_only_and_same_unicode_tokenization(self):
        bm25 = policy._BM25([{"evidence_id": "z", "text": "ＣＡＴ", "title_path": ["magic"]},
                             {"evidence_id": "a", "text": "cat", "title_path": ["magic"]}])
        self.assertEqual([row["evidence_id"] for row in bm25.search("Cat", 3)], ["a", "z"])
        self.assertEqual(bm25.search("magic", 3), [])
        self.assertEqual(policy._tokens("ＡＢＣ Straße 汉语"), ["abc", "strasse", "汉语"])
        self.assertEqual(self.index.search("基础经济舱可以修改航班吗？")["status"], "empty")

    def test_parent_expansion_deduplicates_in_first_hit_order_without_truncation(self):
        result = self.index.search("basic economy modify flights", limit=3)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["retriever"], policy.RETRIEVER)
        expected_ids = list(dict.fromkeys(row["parent_evidence_id"] for row in result["hits"]))
        self.assertEqual([row["evidence_id"] for row in result["parents"]], expected_ids)
        self.assertEqual(result["context_characters"], sum(len(row["text"]) for row in result["parents"]))
        self.assertLessEqual(result["context_characters"], 6000)
        self.assertEqual(result["omitted_parent_ids"], [])
        self.assertTrue(result["complete_for_selected_parents"])
        for hit in result["hits"]:
            score = hit.pop("score")
            self.assertGreater(score, 0)
            self.assertEqual(hit, self.index.read(hit["evidence_id"]))
        for parent in result["parents"]:
            self.assertEqual(parent, self.index.read(parent["evidence_id"]))

    def test_parent_budget_reports_omitted_ids_instead_of_truncating(self):
        with patch.object(policy, "PARENT_CHARACTER_BUDGET", 1000):
            result = self.index.search("basic economy modify flights")
        self.assertTrue(result["hits"])
        self.assertTrue(result["complete_for_selected_parents"])
        self.assertFalse(result["all_hit_parents_included"])
        self.assertTrue(result["omitted_parent_ids"])
        self.assertLessEqual(result["context_characters"], 1000)
        for parent in result["parents"]:
            self.assertEqual(parent, self.index.read(parent["evidence_id"]))

    def test_empty_queries_and_invalid_query_limit_or_evidence_ids(self):
        for query in ("", " ", "?!", "不存在的中文条件"):
            result = self.index.search(query)
            self.assertEqual((result["status"], result["hits"], result["parents"], result["context_characters"]),
                             ("empty", [], [], 0))
        for query in (None, {}, "a" * 2049, "\ud800"):
            self.reject("invalid_query", lambda q=query: self.index.search(q))
        for limit in (None, False, 0, 4, 1.0):
            self.reject("invalid_limit", lambda value=limit: self.index.search("flight", value))
        for evidence_id in ("../../policy.md", "invented", self.index.full_policy()["evidence_id"]):
            self.reject("evidence_unavailable", lambda value=evidence_id: self.index.read(value))
        self.reject("invalid_evidence_id", lambda: self.index.read(None))

    def test_full_policy_is_complete_explicit_comparison_record_not_a_hit(self):
        full = self.index.full_policy()
        self.assertEqual(full["text"], self.source)
        self.assertEqual(full["text_sha256"], policy.SOURCE_SHA256)
        self.assertEqual((full["char_start"], full["char_end"]), (0, 7676))
        self.assertGreater(len(full["text"]), 6000)
        self.assertTrue(full["comparison_only"])
        self.assertFalse(full["retrieval_hit"])
        self.assertNotIn(full["evidence_id"], [row["evidence_id"] for row in self.index.search("flight")["hits"]])

    def test_all_public_records_and_constructor_inputs_are_defensive_copies(self):
        parents, children = self.corpus()
        index = policy.PolicyIndex(self.source, parents, children)
        evidence_id = children[0]["evidence_id"]
        children[0]["text"] = "mutated input"
        first = index.read(evidence_id)
        first["text"] = "mutated read"
        first["title_path"].append("mutated title")
        result = index.search("basic economy modify flights")
        result["parents"][0]["text"] = "mutated search"
        metadata = index.metadata()
        metadata["scenario_clock"]["raw"] = "mutated clock"
        metadata["asset_hashes"].clear()
        full = index.full_policy()
        full["text"] = "mutated full"
        self.assertEqual(index.read(evidence_id)["text"], self.source[:892])
        self.assertNotIn("mutated title", index.read(evidence_id)["title_path"])
        self.assertEqual(index.full_policy()["text"], self.source)
        self.assertTrue(index.metadata()["asset_hashes"])
        self.assertEqual(index.metadata()["scenario_clock"]["raw"], "2024-05-15 15:00:00 EST")


if __name__ == "__main__":
    unittest.main()
