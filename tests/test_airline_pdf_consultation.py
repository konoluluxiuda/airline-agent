import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from support_workbench.airline.pdf_consultation import (
    PdfConsultationError,
    PdfConsultationLibrary,
    register_pdf,
)


def _middle_json(pages):
    """Small trusted parser-output fixture, independent of MinerU installation."""
    return {
        "schema": "docvortex.middle", "schema_version": "2.0", "is_full_document": True,
        "metadata": {
            "file_suffix": "pdf", "producer": {"name": "mineru", "version": "4.2.3"},
            "document": {"page_count": len(pages), "page_count_kind": "physical"},
        },
        "extensions": {"mineru": {"tier": "flash", "parse_mode": "txt"}},
        "pages": [
            {"page_idx": page_idx, "blocks": [
                {"type": "text", "index": index, "content": [{"type": "text", "content": text}]}
                for index, text in enumerate(blocks)
            ]}
            for page_idx, blocks in enumerate(pages)
        ],
    }


_PASSENGER = (
    (
        "第二十二条 客票变更和自愿退票、非自愿退票。",
        "第二十三条 自愿变更或者自愿退票的，由承运",
    ),
    (
        "人按照客票使用条件处理。",
        "第二十四条 非自愿变更有可利用座位时按规定办理客票变更费；非承运人原因单列。",
        "第二十五条 非自愿退票的退票费。",
        "第二十六条 有效退款申请以工作日办理，金融机构另行处理。",
        "第二十七条 联程航班到达最终目的地。",
        "第五章 乘机",
    ),
    (
        "第二十三条 引用的条款不属于当前章节。",
    ),
)
_FLIGHT = ((
    "第二十六条 通告延误和取消。",
    "第二十七条 延误时可申请退票、改签和书面证明。",
    "第二十八条 按运输总条件做好旅客服务。",
    "第二十九条 食宿服务区分始发地、经停、备降。",
    "承运人自身原因提供餐食或者住宿，天气等原因协助安排，费用由旅客自理。",
    "第三十条 优先服务需特别照料旅客。",
),)


class PdfConsultationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        self.library = folder / "pdf-consultation"
        self.pdf = folder / "sample.pdf"
        self.middle = folder / "parse.json"
        # The replay path accepts an operator-verified PDF/JSON pair. This
        # fixture checks the corpus contract, rather than PDF parsing itself.
        self.pdf.write_bytes(b"%PDF-1.7\ntrusted fixture\n%%EOF\n")
        self.sha = hashlib.sha256(self.pdf.read_bytes()).hexdigest()

    def register(self, pages=_PASSENGER, *, version="v1", title="旅客服务规定", **overrides):
        self.middle.write_text(json.dumps(_middle_json(pages), ensure_ascii=False), encoding="utf-8")
        metadata = {
            "pdf": self.pdf, "source_id": "passenger", "version": version, "title": title,
            "source_url": "https://example.test/sample.pdf", "expected_sha256": self.sha,
            "article_range": (22, 27), "page_range": (1, 2), "middle_json": self.middle,
        }
        return register_pdf(self.library, **(metadata | overrides))

    def test_cross_page_retrieval_and_unknown_fares(self):
        self.register()
        library = PdfConsultationLibrary(self.library)
        answer = library.search("我想了解自愿改签和非自愿改签有什么区别")
        self.assertIn("由承运人按照客票使用条件", answer["answer"])
        self.assertEqual([(1, "p0001-b0001"), (2, "p0002-b0000"), (2, "p0002-b0001")],
                         [(ref["page"], ref["block_id"]) for ref in answer["citations"]])
        self.assertNotIn("引用的条款", answer["answer"])
        self.assertIn("未列出各航司", library.search("东航自愿改签费率是多少")["answer"])
        self.assertEqual(library.search("我的这张票改签要多少钱")["citations"], [])
        self.assertEqual(library.search("我想带猫，托运政策是什么？")["citations"], [])

    def test_two_regulations_with_overlapping_numbers(self):
        self.register()
        self.register(_FLIGHT, title="航班正常管理规定", source_id="disruption",
                      profile="flight-regularity", article_range=(26, 30), page_range=(1, 1))
        library = PdfConsultationLibrary(self.library)
        advice = library.search("航班延误或取消时，住宿餐食怎么安排")
        self.assertIn("承运人自身原因", advice["answer"])
        self.assertIn("天气等原因协助安排，费用由旅客自理", advice["answer"])
        self.assertEqual({ref["source_id"] for ref in advice["citations"]}, {"disruption"})
        self.assertEqual(library.search("第二十六条")["citations"], [])
        for title, source in (("旅客服务规定", "passenger"), ("航班正常管理规定", "disruption")):
            answer = library.search(f"{title}第二十六条")
            self.assertEqual({ref["source_id"] for ref in answer["citations"]}, {source})

    def test_version_retry_conflict_and_historical_original(self):
        self.assertEqual(self.register()["status"], "registered")
        self.assertEqual(self.register()["status"], "already_registered")
        with self.assertRaisesRegex(PdfConsultationError, "pdf_version_conflict"):
            self.register(title="同版本不同标题")
        with self.assertRaisesRegex(PdfConsultationError, "invalid_reviewed_pages"):
            self.register(version="v2", page_range=(1, 9))
        self.assertEqual(PdfConsultationLibrary(self.library).search("自愿改签")["citations"][0]["version"], "v1")
        self.register(version="v2")
        library = PdfConsultationLibrary(self.library)
        self.assertEqual(library.search("自愿改签")["citations"][0]["version"], "v2")
        self.assertTrue(library.document("passenger", "v1").is_file())

    def test_unlisted_or_modified_original_does_not_serve(self):
        self.register()
        library = PdfConsultationLibrary(self.library)
        with self.assertRaises(LookupError):
            library.document("../passenger", "v1")
        with self.assertRaises(LookupError):
            library.document("passenger", "v2")
        library.document("passenger", "v1").write_bytes(b"%PDF-1.7\nchanged bytes")
        with self.assertRaises(LookupError):
            library.document("passenger", "v1")
        with self.assertRaisesRegex(PdfConsultationError, "pdf_artifact_digest_mismatch"):
            PdfConsultationLibrary(self.library)
