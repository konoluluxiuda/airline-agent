"""Validate review declarations without changing data or enabling model calls."""
import argparse
import json
from pathlib import Path
from prepare_evaluation import check_review


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('packet', type=Path)
    parser.add_argument('decisions', type=Path)
    parser.add_argument('--cases', nargs='+', required=True)
    args = parser.parse_args()
    try:
        report = check_review(args.packet, args.decisions, args.cases)
    except (ValueError, KeyError, TypeError) as error:
        print(json.dumps({'data_review_ready': False, 'invalid': type(error).__name__,
                          'execution_authorized': False, 'model_calls': 0}))
        raise SystemExit(2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not report['data_review_ready']:
        raise SystemExit(3)


if __name__ == '__main__':
    main()
