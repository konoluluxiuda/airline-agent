"""Explicit fixture worker only; no provider credentials or real transport."""
import argparse
import json
import signal
import time
from uuid import uuid4
from support_workbench.guard import Rejected
from support_workbench.worker import run_once
from support_workbench.observability import observer


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--postgres-config', required=True)
    parser.add_argument('--fixture', action='store_true')
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    if not args.fixture:
        parser.error('model transport disabled; only explicit --fixture is available')
    def stop(*_): raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    worker_id = 'worker-' + uuid4().hex
    while True:
        try:
            run_once(args.postgres_config, worker_id, emit=lambda e: print(json.dumps(e), flush=True))
        except Rejected as exc:
            observer().submit(lambda e: print(json.dumps(e), flush=True),
                              {'owner': worker_id, 'event': 'storage_or_claim_rejected', 'reason': str(exc)})
        if args.once:
            observer().drain(.1)
            break
        time.sleep(0.5)


if __name__ == '__main__':
    main()
