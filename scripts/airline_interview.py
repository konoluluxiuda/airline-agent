#!/usr/bin/env python3
"""Prepare/check the fixed interview hub or export one new offline package."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from support_workbench import airline_interview as interview


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, 'airline interview rejected: invalid_argument\n')


def main(argv=None):
    parser = SafeParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('prepare')
    check = sub.add_parser('check')
    check.add_argument('--output', type=Path)
    export = sub.add_parser('export')
    export.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = (interview.prepare() if args.command == 'prepare' else
                  interview.check(args.output) if args.command == 'check' else interview.export_bundle(args.output))
    except interview.InterviewError as error:
        code = str(error) if str(error) in interview.SAFE_CODES else 'fixed_evidence_invalid'
        print(json.dumps({'status': 'refused', 'reason': code, 'provider_calls': 0}))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
