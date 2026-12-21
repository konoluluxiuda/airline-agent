#!/usr/bin/env python3
"""Create the three-page, simulated fare table used for PDF consultation checks."""

import argparse
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph, Table, TableStyle


TITLE = "模拟航空退改费率表"
FONT = "STSong-Light"
HEADER = ("行号", "舱位", "改签 A", "改签 B", "退票 A", "退票 B")
FIRST_PAGE = (
    ("F01", "基础经济舱", "35%", "60%", "50%", "80%"),
)
CONTINUATION = (
    ("F02", "经济舱", "10%", "30%", "20%", "45%"),
    ("F03", "商务舱", "0%", "10%", "5%", "20%"),
)
FOOTNOTES = (
    "时段 A：距离计划起飞 48 小时及以上。",
    "时段 B：距离计划起飞不足 48 小时且尚未起飞。",
    "本表仅用于自愿改签和自愿退票模拟咨询。航班起飞后、非自愿退改及其他舱位不适用。",
    "这些费率仅针对模拟票面价。本表不对应任何真实航空公司或模拟订单的实际计价。",
)


def _write_pdf(stream):
    pdfmetrics.registerFont(UnicodeCIDFont(FONT))
    pdf = Canvas(stream, pagesize=A4, invariant=True, pageCompression=1)
    pdf.setTitle(TITLE)
    pdf.setAuthor("Support Workbench")
    width, height = A4

    def heading(subtitle, page):
        pdf.setFont(FONT, 22)
        pdf.drawString(56, height - 75, TITLE)
        pdf.setFont(FONT, 13)
        pdf.drawString(56, height - 106, "自制模拟资料 · 仅供演示")
        pdf.setFont(FONT, 17)
        pdf.drawString(56, height - 158, subtitle)
        pdf.setFont("Helvetica", 10)
        pdf.drawCentredString(width / 2, 42, str(page))

    def table(rows, has_header=False):
        grid = Table(rows, colWidths=[58, 104, 80, 80, 80, 80], rowHeights=38)
        style = [
            ("GRID", (0, 0), (-1, -1), 0.7, colors.black),
            ("FONTNAME", (0, 0), (-1, -1), FONT),
            ("FONTSIZE", (0, 0), (-1, -1), 13),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ]
        if has_header:
            style.append(("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eaf1f3")))
        grid.setStyle(TableStyle(style))
        _, rendered_height = grid.wrapOn(pdf, width - 112, height)
        grid.drawOn(pdf, 56, height - 187 - rendered_height)

    heading("表 1  自愿改签与自愿退票费率", 1)
    table((HEADER, *FIRST_PAGE), has_header=True)
    pdf.showPage()

    heading("表 1  续表", 2)
    table(CONTINUATION)
    pdf.showPage()

    heading("表 1  时段和适用范围", 3)
    body = ParagraphStyle("FareNote", fontName=FONT, fontSize=13, leading=21, wordWrap="CJK")
    y = height - 191
    for note in FOOTNOTES:
        paragraph = Paragraph(note, body)
        _, line_height = paragraph.wrap(width - 112, height)
        y -= line_height
        paragraph.drawOn(pdf, 56, y)
        y -= 12
    pdf.showPage()
    pdf.save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        with args.output.open("xb") as stream:
            _write_pdf(stream)
    except FileExistsError:
        parser.exit(2, "refusing to replace an existing PDF\n")


if __name__ == "__main__":
    main()
