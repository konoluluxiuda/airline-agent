#!/usr/bin/env python3
"""Check fixed airline evidence or export a new standalone history viewer."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from support_workbench.airline_delivery import DeliveryError, check, export_bundle


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, 'invalid arguments; use check or export --output NEW_DIRECTORY\n')


def main():
    parser = SafeParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('check')
    export = sub.add_parser('export')
    export.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    try:
        result = check() if args.action == 'check' else export_bundle(args.output)
    except (DeliveryError, OSError) as error:
        code = str(error) if isinstance(error, DeliveryError) else 'delivery_output_unavailable'
        print(json.dumps({'status': 'refused', 'reason': code}))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
