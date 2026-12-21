#!/usr/bin/env python3
"""Operator-only, stdin -> isolated literal text. Does not ingest or serve HTTP."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from support_workbench.parsing import ParseRejected, parse_document


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument('--filename', required=True, help='TXT/Markdown display name, never a host path')
    args = cli.parse_args()
    try:
        result = parse_document(sys.stdin.buffer.read(256001), filename=args.filename)
    except ParseRejected as error:
        print(json.dumps({'error': str(error)}))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
