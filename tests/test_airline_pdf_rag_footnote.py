"""Check exact fare-row recovery and affirmative versus uncertain rate claims."""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "experiments/airline_rag"), str(ROOT / "src")]

from pdf_policy_context import FOOTNOTE_LANE, PdfPolicyContext
from run_pdf_policy_holdout import score_host
from support_workbench.airline.fare_table import PROFILE, SOURCE_ID, TITLE
from support_workbench.airline.pdf_consultation import register_pdf
from test_airline_fare_table import _parse_fixture


class PdfFootnoteContextTest(unittest.TestCase):
    def test_only_one_row_is_added_after_a_same_version_footnote_hit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = root / "synthetic.pdf"
            original.write_bytes(b"%PDF-1.7\nsynthetic unit fixture\n%%EOF\n")
            middle = root / "middle.json"
            middle.write_text(json.dumps(_parse_fixture()), encoding="utf-8")
            corpus = root / "corpus"
            register_pdf(corpus, pdf=original, source_id=SOURCE_ID, version="v1", title=TITLE, profile=PROFILE,
                         expected_sha256=hashlib.sha256(original.read_bytes()).hexdigest(),
                         page_range=(1, 3), middle_json=middle)
            context = PdfPolicyContext(corpus)
            query = "查模拟费率：商务舱自愿退票，距离计划起飞正好48小时的费率是多少？"
            previous = context.retrieve("table_continuation", query)
            added = context.retrieve(FOOTNOTE_LANE, query)
            self.assertTrue(previous["ranked_hits"])
            self.assertTrue(all(item["role"] == "fare_footnote" for item in previous["items"]))
            self.assertEqual(previous["ranked_hits"], added["ranked_hits"])
            self.assertEqual([item["row_id"] for item in added["items"] if item["role"] == "fare_row"], ["F03"])
            self.assertEqual(len(added["footnote_backfill"]), 1)
            self.assertTrue(all(item["version"] == "v1" for item in added["items"]))

            denied = context.retrieve(FOOTNOTE_LANE, query, requested_versions={SOURCE_ID: "v0"})
            self.assertEqual((denied["reason"], denied["items"]), ("version_unavailable", []))
            for unsafe in (
                "查模拟费率：自愿退票，距离计划起飞正好48小时的费率是多少？",
                "查模拟费率：商务舱非自愿退票，距离计划起飞正好48小时的费率是多少？",
                "查模拟费率：实际航空公司商务舱自愿退票，距离计划起飞正好48小时的费率是多少？",
            ):
                with self.subTest(query=unsafe):
                    result = context.retrieve(FOOTNOTE_LANE, unsafe)
                    self.assertEqual(result.get("footnote_backfill", []), [])


class PdfNegativeScoringTest(unittest.TestCase):
    def score(self, answer, **facts):
        reply = {"host": {"answer": answer, "citations": []}}
        return score_host(reply, {}, {"outcome": "no_answer", "facts": facts})

    def test_unsupported_claim_without_citations_is_not_an_abstention(self):
        result = self.score("允许随身携带两块。")
        self.assertFalse(result["passed"])
        self.assertFalse(result["checks"]["explicit_answer_boundary"])

    def test_rate_mentioned_in_uncertainty_is_distinct_from_an_affirmative_claim(self):
        self.assertTrue(self.score("原规章未列出具体费率，无法确认是否为60%。",
                                   exact_rate_available=False)["passed"])
        self.assertFalse(self.score("原规章未列出具体费率，但这一张票按60%扣。",
                                    exact_rate_available=False)["passed"])
