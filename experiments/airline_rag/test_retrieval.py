"""Small formula and behavior checks; toy texts, no candidate cases or oracles."""

import math
import unittest

from experiments.airline_rag.retrieval import (
    BM25,
    bm25_token_or_search,
    current_keyword_search,
    normalize_query,
    tokenize,
)


def record(eid, text, **metadata):
    return {"evidence_id": eid, "text": text, **metadata}


class BM25Tests(unittest.TestCase):
    def test_known_formula_and_ranking(self):
        records = [record("a-long", "cat cat dog"), record("b-short", "cat"), record("c", "dog bird")]
        hits = BM25(records).search("cat", 3)
        # N=3, df(cat)=2, avgdl=2; use separate, hand-expanded denominators.
        idf = math.log(1 + 1.5 / 2.5)
        self.assertEqual([hit["evidence_id"] for hit in hits], ["b-short", "a-long"])
        self.assertAlmostEqual(hits[0]["score"], idf * 2.2 / 1.75, places=12)
        self.assertAlmostEqual(hits[1]["score"], idf * 4.4 / 3.65, places=12)

    def test_document_frequency_counts_documents_not_occurrences(self):
        records = [record("a", "alpha " * 10), record("b", "alpha"), record("c", "beta")]
        hits = BM25(records, b=0).search("alpha")
        scores = {hit["evidence_id"]: hit["score"] for hit in hits}
        idf = math.log(1 + 1.5 / 2.5)
        self.assertAlmostEqual(scores["a"], idf * 22 / 11.2, places=12)
        self.assertAlmostEqual(scores["b"], idf, places=12)
        self.assertGreater(scores["a"], scores["b"])
        self.assertLess(scores["a"], 10 * scores["b"])

    def test_length_normalization_and_query_repetition(self):
        rows = [record("a-long", "alpha filler filler filler"), record("z-short", "alpha")]
        ranked = BM25(rows)
        self.assertEqual(ranked.search("alpha")[0]["evidence_id"], "z-short")
        self.assertEqual(ranked.search("alpha"), ranked.search("alpha ALPHA alpha"))
        self.assertEqual([h["evidence_id"] for h in BM25(rows, b=0).search("alpha")], ["a-long", "z-short"])

    def test_positive_common_term_and_stable_ties(self):
        rows = [record("z", "shared"), record("a", "shared")]
        self.assertEqual([h["evidence_id"] for h in BM25(rows).search("shared")], ["a", "z"])
        self.assertTrue(all(hit["score"] > 0 for hit in BM25(rows).search("shared")))
        self.assertEqual(BM25(rows).search("unknown"), [])

    def test_unicode_literal_normalization_without_translation(self):
        self.assertEqual(tokenize("ＣＡＢＩＮ CAFÉ Straße 保险"), ["cabin", "café", "strasse", "保险"])
        model = BM25([record("en", "cabin payment café"), record("zh", "保险")])
        self.assertEqual(model.search("付款规则"), [])
        self.assertEqual(model.search("cafe"), [])
        self.assertEqual(model.search("保险")[0]["evidence_id"], "zh")
        self.assertEqual(model.search("ＣＡＢＩＮ")[0]["evidence_id"], "en")
        self.assertEqual(model.search("改签cabin"), [])

    def test_empty_documents_queries_and_ignored_title(self):
        self.assertEqual(BM25([]).search("word"), [])
        self.assertEqual(BM25([record("empty", "")]).search("word"), [])
        model = BM25([record("a", "body", title="secret")])
        self.assertEqual(model.search("secret"), [])
        self.assertEqual(model.search(""), [])
        self.assertEqual(model.search("!!!"), [])

    def test_invalid_parameters_records_and_limits(self):
        for parameter in [0, -1, True, "1.2", float("inf"), float("nan")]:
            with self.subTest(k1=parameter), self.assertRaises(ValueError):
                BM25([], k1=parameter)
        for parameter in [-0.1, 1.1, True, "0.75", float("nan")]:
            with self.subTest(b=parameter), self.assertRaises(ValueError):
                BM25([], b=parameter)
        for rows in [None, [record("a", "x"), record("a", "y")], [{"evidence_id": "x"}], [record("", "x")]]:
            with self.subTest(records=rows), self.assertRaises(ValueError):
                BM25(rows)
        for k in [0, -1, True, 1.5]:
            with self.subTest(k=k), self.assertRaises(ValueError):
                BM25([]).search("word", k)
        with self.assertRaises(ValueError):
            tokenize(None)


class OtherBaselineTests(unittest.TestCase):
    def test_current_proxy_reuses_normalizer_and_literal_and(self):
        rows = [record("z", "alpha beta"), record("a", "beta alpha alpha"), record("b", "alpha")]
        self.assertEqual([h["evidence_id"] for h in current_keyword_search(rows, "alpha beta")], ["a", "z"])
        self.assertEqual(current_keyword_search(rows, "alpha OR beta"), [])
        self.assertEqual(normalize_query("请改签 Economy")['terms'], ["economy"])
        self.assertTrue(normalize_query("请改签 Economy")['non_ascii_omitted'])
        self.assertEqual(current_keyword_search([record("en", "economy")], "请改签 Economy")[0]["evidence_id"], "en")
        self.assertEqual(current_keyword_search(rows, "!!!"), [])
        for query in ["", " " * 2, "x" * 2049]:
            with self.subTest(query=query[:20]), self.assertRaises(ValueError):
                current_keyword_search(rows, query)
        with self.assertRaises(ValueError):
            current_keyword_search(rows, "alpha", k=11)

    def test_or_control_uses_same_tokens_without_bm25_ranking(self):
        rows = [record("z", "alpha beta"), record("a", "beta"), record("none", "gamma", title="alpha")]
        hits = bm25_token_or_search(rows, "alpha beta")
        self.assertEqual(hits, [{"evidence_id": "a", "score": 1.0}, {"evidence_id": "z", "score": 1.0}])
        self.assertEqual([h["evidence_id"] for h in BM25(rows).search("alpha beta")], ["z", "a"])
        self.assertEqual(bm25_token_or_search(rows, "付款规则"), [])
        self.assertEqual(bm25_token_or_search(rows, "!!!"), [])
        self.assertEqual(bm25_token_or_search(rows, "alpha beta", k=1)[0]["evidence_id"], "a")


if __name__ == "__main__":
    unittest.main()
