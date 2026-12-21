from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from support_workbench.airline import pdf_consultation as pdf, us_refund_reference as us


class UsRefundConsultationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cls.directory = Path(work.name) / "catalog"
        bundle = Path(__file__).resolve().parents[1] / "data/airline-policy/us-dot"
        pdf.register_pdf(cls.directory, pdf=bundle / "original.pdf", middle_json=bundle / "middle.json",
                         source_id=us.SOURCE_ID, version=us.VERSION, title=us.TITLE, source_url=us.URL,
                         expected_sha256=us.PDF_SHA, profile=us.PROFILE, page_range=(3, 7))
        cls.library = pdf.PdfConsultationLibrary(cls.directory)

    def test_international_question_resumes_with_us_rule_and_timing(self):
        initial = self.library.search("国际航班从直飞被改成中转，还能退款吗？")
        self.assertEqual((initial["pending"]["kind"], initial["citations"]), ("policy_jurisdiction", []))
        result = self.library.search("美国境内", pending=initial["pending"])
        self.assertIn("重大变更", result["answer"])
        self.assertEqual({c["page"] for c in result["citations"]}, {3,6})
        timing = self.library.search("那信用卡多久？", pending=result["pending"])
        self.assertIn("7 个工作日", timing["answer"])
        self.assertIn("20 个自然日", timing["answer"])
        self.assertEqual({c["page"] for c in timing["citations"]}, {3,6,7})
        self.assertTrue(all(c["source_id"] == us.SOURCE_ID for c in timing["citations"]))
        self.assertEqual(pdf._sha(self.library.document(us.SOURCE_ID, us.VERSION).read_bytes()), us.PDF_SHA)

    def test_scope_and_version_abstention(self):
        for q in ("日本国内航班取消能退吗？", "比较欧盟与美国的退款规则", "美国 2026 年版票规怎么退款？",
                  "美国自愿退票费率", "美国航空公司在欧洲境内航班取消可以退款吗？"):
            with self.subTest(q=q):
                self.assertEqual(self.library.search(q)["citations"], [])
