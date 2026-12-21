#!/usr/bin/env python3
"""Register a local consultation PDF with MinerU or an existing middle JSON file."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from support_workbench.airline.pdf_consultation import PdfConsultationError, register_pdf
from support_workbench.airline.fare_table import PROFILE as FARE_PROFILE
from support_workbench.airline.us_refund_reference import PROFILE as US_REFUND_PROFILE


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", "--corpus", required=True, type=Path)
    parser.add_argument("--pdf", required=True, type=Path)
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--source-url", help="Official source URL for regulation documents")
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--profile", choices=("passenger-service", "flight-regularity", FARE_PROFILE, US_REFUND_PROFILE),
                        default="passenger-service")
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--mineru", type=Path, help="Absolute path to a local mineru-kit executable")
    inputs.add_argument("--middle-json", type=Path, help="Previously verified MinerU middle JSON for this PDF")
    parser.add_argument(
        "--article-range", nargs=2, type=int, metavar=("FIRST", "LAST"),
        help="Reviewed article numbers to expose in regulation consultation",
    )
    parser.add_argument(
        "--page-range", nargs=2, type=int, metavar=("FIRST", "LAST"),
        required=True, help="Reviewed physical PDF pages containing the indexed content",
    )
    args = parser.parse_args(argv)
    try:
        result = register_pdf(
            args.directory, pdf=args.pdf, source_id=args.source_id, version=args.version,
            title=args.title, source_url=args.source_url, expected_sha256=args.expected_sha256,
            article_range=tuple(args.article_range) if args.article_range is not None else None,
            mineru=args.mineru, middle_json=args.middle_json,
            profile=args.profile, page_range=tuple(args.page_range),
        )
    except PdfConsultationError as error:
        parser.exit(2, f"airline PDF import rejected: {error.code}\n")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
