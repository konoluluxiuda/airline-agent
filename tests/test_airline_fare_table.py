"""Test exact fee columns, time boundaries and versioned PDF citations offline."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from support_workbench.airline.fare_table import (
    FareTableError,
    PROFILE,
    SOURCE_ID,
    TITLE,
    lookup_fare,
    parse_fare_table,
)
from support_workbench.airline.pdf_consultation import PdfConsultationError, PdfConsultationLibrary, register_pdf


def _text(index, kind, content):
    return {"index": index, "type": kind, "content": [{"type": "text", "content": content}]}


def _table(caption, rows):
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return {"index": 3, "type": "table", "content": [
        {"type": "table_caption", "content": [{"type": "text", "content": caption}]},
        {"type": "table_body", "content": f"<table><tbody>{body}</tbody></table>"},
    ]}


def _parse_fixture():
    page_blocks = [
        [_table("表 1 自愿改签与自愿退票费率", [
            ("行号", "舱位", "改签 A", "改签 B", "退票 A", "退票 B"),
            ("F01", "基础经济舱", "35%", "60%", "50%", "80%"),
        ])],
        [_table("表 1 续表", [
            ("F02", "经济舱", "10%", "30%", "20%", "45%"),
            ("F03", "商务舱", "0%", "10%", "5%", "20%"),
        ])],
        [
            _text(2, "paragraph_title", "表 1 时段和适用范围"),
            _text(3, "text", "时段 A:距离计划起飞 48 小时及以上。"),
            _text(4, "text", "时段 B:距离计划起飞不足 48 小时且尚未起飞。"),
            _text(5, "text", "本表仅用于自愿改签和自愿退票模拟咨询。航班起飞后、非自愿退改及其他舱位不适用。"),
            _text(6, "text", "这些费率仅针对模拟票面价。本表不对应任何真实航空公司或模拟订单的实际计价。"),
        ],
    ]
    return {
        "schema": "docvortex.middle", "schema_version": "2.0", "is_full_document": True,
        "metadata": {"file_suffix": "pdf", "producer": {"name": "mineru", "version": "4.2.3"},
                     "document": {"title": TITLE, "page_count": 3, "page_count_kind": "physical"}},
        "extensions": {"mineru": {"tier": "flash", "parse_mode": "txt"}},
        "pages": [
            {"page_idx": number, "blocks": [
                _text(0, "header", TITLE),
                _text(1, "header", "自制模拟资料 · 仅供演示"),
                *blocks,
            ]}
            for number, blocks in enumerate(page_blocks)
        ],
    }


class FareTableTest(unittest.TestCase):
    def test_exact_time_and_operation_select_the_cited_rate_cell(self):
        table = parse_fare_table(_parse_fixture(), (1, 3))
        for operation, time, expected, window in (
            ("改签", "47.99", 30, "B"), ("改签", "48", 10, "A"),
            ("退票", "47.99", 45, "B"), ("退票", "48", 20, "A"),
        ):
            with self.subTest(operation=operation, time=time):
                result = lookup_fare(table, f"你好，查模拟费率：经济舱自愿{operation}起飞前{time}小时")
                self.assertIsNone(result["pending"])
                self.assertIn(f"时段 {window}，对应模拟费率为 {expected}%", result["answer"])
                self.assertEqual([1, 2, 3, 3, 3], [item["page"] for item in result["citations"]])
                self.assertIn("F02", result["citations"][1]["excerpt"])
                self.assertEqual("p0003-b0003" if window == "A" else "p0003-b0004",
                                 result["citations"][2]["block_id"])
        for out_of_scope in ("东航经济舱改签起飞前48小时", "我的订单经济舱改签起飞前48小时",
                             "经济舱退票起飞前0小时", "经济舱退票起飞前47.999小时",
                             "经济舱退票起飞前-48小时", "经济舱退票起飞前约48小时"):
            with self.subTest(query=out_of_scope):
                result = lookup_fare(table, "查模拟费率：" + out_of_scope)
                self.assertEqual([], result["citations"])
                self.assertNotIn("%", result["answer"])

    def test_table_exclusions_cite_the_scope_footnote_without_disclosing_rates(self):
        table = parse_fare_table(_parse_fixture(), (1, 3))
        cases = (
            "经济舱非自愿改签起飞前48小时",
            "经济舱退票起飞后1小时",
            "基础经济舱已经起飞2小时还可以按哪个时段自愿退票",
            "商务舱起飞前55小时非自愿退票，扣多少比例",
            "头等舱自愿退票，起飞前55小时",
        )
        for question in cases:
            with self.subTest(question=question):
                result = lookup_fare(table, "查模拟费率：" + question)
                self.assertIsNone(result["pending"])
                self.assertIn("不适用", result["answer"])
                self.assertNotIn("%", result["answer"])
                self.assertEqual(["p0003-b0005"], [item["block_id"] for item in result["citations"]])
        for question in ("东航商务舱起飞前55小时非自愿退票", "上海出发已经起飞2小时经济舱自愿退票",
                         "我的订单航班起飞后1小时退票", "真实航空公司头等舱自愿退票"):
            with self.subTest(question=question):
                result = lookup_fare(table, "查模拟费率：" + question)
                self.assertEqual([], result["citations"])
                self.assertNotIn("%", result["answer"])

    def test_exact_time_qualifiers_and_natural_followup_preserve_the_rate_boundary(self):
        table = parse_fare_table(_parse_fixture(), (1, 3))
        initial = lookup_fare(table, "查模拟费率：商务舱自愿改签金额怎么收？")
        self.assertEqual(["hours"], initial["pending"]["missing"])
        for followup, time, window, rate in (
            ("离起飞还有 72 小时。", "72", "A", 0),
            ("距离计划起飞正好 48 小时。", "48", "A", 0),
            ("刚好 47.99 小时。", "47.99", "B", 10),
        ):
            with self.subTest(followup=followup):
                result = lookup_fare(table, followup, pending=initial["pending"])
                self.assertIsNone(result["pending"])
                self.assertIn(f"起飞 {time} 小时属于时段 {window}，对应模拟费率为 {rate}%", result["answer"])
        exact = lookup_fare(table, "查模拟费率：商务舱自愿退票，距离计划起飞正好48小时的费率是多少？")
        self.assertIn("时段 A，对应模拟费率为 5%", exact["answer"])
        self.assertEqual([1, 2, 3, 3, 3], [item["page"] for item in exact["citations"]])

    def test_time_band_reference_keeps_exact_time_separate_and_refuses_conflicts(self):
        table = parse_fare_table(_parse_fixture(), (1, 3))
        for conditions, time, band, rate in (
            ("距离计划起飞48小时及以上,还剩49小时", "49", "A", 20),
            ("起飞前整整48小时，按「48小时及以上」这条脚注", "48", "A", 20),
            ("起飞前12.25小时，按“不足48小时但尚未起飞”的时段", "12.25", "B", 45),
        ):
            with self.subTest(conditions=conditions):
                reply = lookup_fare(table, "查模拟费率：经济舱自愿退票，" + conditions)
                self.assertIn(f"起飞 {time} 小时属于时段 {band}，对应模拟费率为 {rate}%", reply["answer"])

        for conditions in (
            "时段A，起飞前47.99小时",
            "不足48小时且尚未起飞，起飞前48小时",
            "时段A：不足48小时且尚未起飞，起飞前47小时",
        ):
            with self.subTest(conditions=conditions):
                reply = lookup_fare(table, "查模拟费率：经济舱自愿退票，" + conditions)
                self.assertIn("不一致", reply["answer"])
                self.assertEqual([], reply["citations"])
                self.assertEqual(["hours"], reply["pending"]["missing"])
                self.assertIsNone(reply["pending"]["hundredth_hours"])

        band_only = lookup_fare(table, "查模拟费率：经济舱自愿退票，距离计划起飞不足48小时且尚未起飞")
        self.assertEqual(["hours"], band_only["pending"]["missing"])
        self.assertIsNone(band_only["pending"]["hundredth_hours"])
        self.assertEqual([], band_only["citations"])
        consistent = lookup_fare(table, "起飞前47.99小时", pending=band_only["pending"])
        self.assertIn("时段 B，对应模拟费率为 45%", consistent["answer"])
        conflict = lookup_fare(table, "起飞前48小时", pending=band_only["pending"])
        self.assertIn("不一致", conflict["answer"])
        self.assertEqual([], conflict["citations"])

    def test_scoped_disclaimer_and_uncertain_cabin_preserve_only_confirmed_conditions(self):
        table = parse_fare_table(_parse_fixture(), (1, 3))
        disclaimer = "查模拟费率：仅用于模拟票面价的自愿退票咨询，不对应真实航司。商务舱起飞前54小时。"
        self.assertIn("模拟费率为 5%", lookup_fare(table, disclaimer)["answer"])
        for line in (
            disclaimer + "国航",
            disclaimer + "我的订单",
            "查模拟费率：不对应真实航司的真实航空公司商务舱自愿退票，起飞前54小时",
            "查模拟费率：经济舱自愿退票，距离计划起飞不足48小时，确定还剩-20小时",
        ):
            with self.subTest(line=line):
                reply = lookup_fare(table, line)
                self.assertEqual([], reply["citations"])
                self.assertNotIn("%", reply["answer"])

        uncertain = lookup_fare(table, "查模拟费率：自愿退票，起飞前54小时，经济舱和商务舱我还没确认是哪一个。")
        self.assertEqual(["cabin"], uncertain["pending"]["missing"])
        self.assertEqual(("refund", 5400), (uncertain["pending"]["operation"], uncertain["pending"]["hundredth_hours"]))
        self.assertEqual([], uncertain["citations"])
        resolved = lookup_fare(table, "商务舱", pending=uncertain["pending"])
        self.assertIn("商务舱自愿退票，距计划起飞 54 小时", resolved["answer"])
        self.assertIn("模拟费率为 5%", resolved["answer"])

    def test_quoted_time_band_definitions_do_not_assert_the_trip_band(self):
        table = parse_fare_table(_parse_fixture(), (1, 3))
        for conditions, rate, band in (
            ("表上写着「时段B：距离计划起飞不足48小时且尚未起飞」。起飞前52小时", 20, "A"),
            ("A段是距离计划起飞48小时及以上，B段是距离计划起飞不足48小时且尚未起飞。实际还剩18小时", 45, "B"),
            ("表后时段A说从计划起飞往前算至少48小时，实际离计划起飞还有41小时", 45, "B"),
            ("第3页B段写的是「距离计划起飞不足48小时且尚未起飞」，起飞前54小时", 20, "A"),
        ):
            with self.subTest(conditions=conditions):
                response = lookup_fare(table, "查模拟费率：经济舱自愿退票，" + conditions)
                self.assertIn(f"时段 {band}，对应模拟费率为 {rate}%", response["answer"])

        conflicting = lookup_fare(table, "查模拟费率：经济舱自愿退票，起飞前49小时；"
                                  "我这次属于时段B，也就是距离计划起飞不足48小时且尚未起飞")
        self.assertIn("不一致", conflicting["answer"])
        self.assertEqual(["hours"], conflicting["pending"]["missing"])
        band_only = lookup_fare(table, "查模拟费率：脚注有「距离计划起飞48小时及以上」的规定。经济舱自愿退票")
        self.assertIsNone(band_only["pending"]["hundredth_hours"])
        self.assertEqual([], band_only["citations"])

    def test_verified_note_exclusions_keep_source_scope_and_reject_external_context(self):
        table = parse_fare_table(_parse_fixture(), (1, 3))
        note = "满足脚注「时段 A：距离计划起飞48小时及以上」"
        response = lookup_fare(table, f"查模拟费率：经济舱实际还剩62小时，{note}，如果是非自愿退票，该模拟费率适用吗")
        self.assertIn("不适用", response["answer"])
        self.assertNotIn("%", response["answer"])
        self.assertEqual(["p0003-b0005"], [item["block_id"] for item in response["citations"]])
        for external in ("这是我的实际订单", "国航经济舱退票", "实际仍坐这张航司机票",
                         "经济舱自愿退票，实际还剩-62小时", "经济舱自愿退票，实际还剩62.125小时"):
            with self.subTest(external=external):
                rejected = lookup_fare(table, f"查模拟费率：{note}，{external}")
                self.assertEqual([], rejected["citations"])
                self.assertNotIn("%", rejected["answer"])

    def test_import_refuses_modified_scope_ambiguous_layout_and_shifted_boundary(self):
        for change in ("misordered_header", "merged_cells", "continued_table_missing", "invalid_fee", "boundary"):
            with self.subTest(change=change):
                parsed = _parse_fixture()
                first = parsed["pages"][0]["blocks"][2]["content"][1]
                continuation = parsed["pages"][1]["blocks"][2]["content"][1]
                if change == "misordered_header":
                    first["content"] = first["content"].replace("改签 A", "改签 B", 1)
                elif change == "merged_cells":
                    continuation["content"] = continuation["content"].replace("<td>", '<td rowspan="2">', 1)
                elif change == "continued_table_missing":
                    parsed["pages"][1]["blocks"].pop()
                elif change == "invalid_fee":
                    continuation["content"] = continuation["content"].replace("30%", "130%", 1)
                else:
                    parsed["pages"][2]["blocks"][3]["content"][0]["content"] = "时段 A:距离计划起飞超过 48 小时。"
                with self.assertRaises(FareTableError):
                    parse_fare_table(parsed, (1, 3))

    def test_followup_uses_only_valid_state_and_resets_on_a_new_active_version(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / "source.pdf"
            pdf.write_bytes(b"%PDF-1.7\ntrusted proof fixture\n%%EOF\n")
            middle = root / "middle.json"
            middle.write_text(json.dumps(_parse_fixture(), ensure_ascii=False))
            corpus = root / "catalog"
            args = {"pdf": pdf, "source_id": SOURCE_ID, "title": TITLE, "profile": PROFILE,
                    "expected_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(), "page_range": (1, 3),
                    "middle_json": middle}
            with self.assertRaisesRegex(PdfConsultationError, "invalid_source_metadata"):
                register_pdf(corpus, version="v1", **args, source_url="https://example.test/real-airline.pdf")
            result = register_pdf(corpus, version="v1", **args)
            self.assertEqual(result["fare_rows"], 3)
            library = PdfConsultationLibrary(corpus)
            first = library.search("查模拟费率：自愿改签")
            self.assertEqual(["cabin", "hours"], first["pending"]["missing"])
            second = library.search("经济舱", pending=first["pending"])
            self.assertEqual(["hours"], second["pending"]["missing"])
            self.assertEqual([], library.search("请问实际退票费是多少", pending=second["pending"])["citations"])
            completed = library.search("起飞前48小时", pending=second["pending"])
            self.assertIsNone(completed["pending"])
            self.assertEqual({("demo-fare-table", "v1", TITLE)},
                             {(item["source_id"], item["version"], item["title"]) for item in completed["citations"]})
            corrupted = {**second["pending"], "operation": ["change"]}
            self.assertEqual([], library.search("起飞前48小时", pending=corrupted)["citations"])
            register_pdf(corpus, version="v2", **args)
            updated = PdfConsultationLibrary(corpus)
            stale = updated.search("起飞前48小时", pending=second["pending"])
            self.assertIsNone(stale["pending"])
            self.assertEqual([], stale["citations"])
            self.assertEqual(pdf.read_bytes(), updated.document(SOURCE_ID, "v1").read_bytes())
