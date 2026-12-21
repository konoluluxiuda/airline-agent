"""Check evidence/context accounting with synthetic spans and FTS phrase cases."""
import unittest

from experiments.airline_rag.run_baseline import (
    SQLiteConfiguration, anchor_availability, covered, expanded_parents,
)


class DiagnosticTests(unittest.TestCase):
    def test_anchor_must_be_fully_covered_including_across_adjacent_children(self):
        spans = [{"char_start": 0, "char_end": 5}, {"char_start": 5, "char_end": 10}]
        self.assertTrue(covered(3, 8, spans))
        self.assertFalse(covered(3, 11, spans))
        self.assertFalse(covered(3, 8, [{"char_start": 0, "char_end": 4}, {"char_start": 5, "char_end": 10}]))

    def test_wrong_source_or_version_does_not_cover_and_no_answer_is_null(self):
        anchor = {"source_id": "s1", "char_start": 1, "char_end": 3}
        row = {"source_id": "s2", "policy_version": "v1", "char_start": 0, "char_end": 9}
        self.assertEqual(anchor_availability([anchor], [row], "v1")["present"], 0)
        row["source_id"] = "s1"
        self.assertEqual(anchor_availability([anchor], [row], "v2")["present"], 0)
        self.assertEqual(anchor_availability([anchor], [row], "v1")["present"], 1)
        self.assertIsNone(anchor_availability([], [row], "v1"))

    def test_expansion_deduplicates_without_refilling_child_ranks_and_bounds_total(self):
        children = {"c1": {"parent_evidence_id": "p1"}, "c2": {"parent_evidence_id": "p1"}, "c3": {"parent_evidence_id": "p2"}}
        parents = {"p1": {"text": "a" * 4000}, "p2": {"text": "b" * 3000}}
        ids, omitted = expanded_parents([{"evidence_id": key} for key in children], children, parents)
        self.assertEqual(ids, ["p1"])
        self.assertEqual(omitted, ["p2"])
        parents["p2"]["text"] = "b" * 1000
        self.assertEqual(expanded_parents([{"evidence_id": key} for key in children], children, parents), (["p1", "p2"], []))

    def test_sqlite_configuration_uses_fts_phrases_and_literal_and(self):
        index = SQLiteConfiguration([
            {"evidence_id": "z", "text": "basic economy"},
            {"evidence_id": "a", "text": "economy basic"},
        ])
        try:
            # unicode61 retokenizes the underscore term into a quoted phrase.
            self.assertEqual([hit["evidence_id"] for hit in index.search("basic_economy")], ["z"])
            self.assertEqual([hit["evidence_id"] for hit in index.search("basic economy")], ["a", "z"])
            self.assertEqual(index.search("basic OR economy"), [])
            self.assertEqual(index.search("!!!"), [])
        finally:
            index.close()


if __name__ == "__main__":
    unittest.main()
