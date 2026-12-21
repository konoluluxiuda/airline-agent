"""Real Worker with broken exporter. Never a real model or external collector."""
import json
import sys
import threading
import time
from support_workbench.worker import run_once
from support_workbench.observability import observer


def raising(event): raise OSError('OBS_CANARY_export_exception_should_not_be_logged')

def blocked(event): threading.Event().wait()


if __name__ == '__main__':
    config, mode = sys.argv[1:]
    sink = raising if mode == 'raise' else blocked
    if mode == 'block':
        for _ in range(100): observer().submit(sink, {'event':'attempt_started'})
    began=time.monotonic()
    outcome=run_once(config,'observation-worker',emit=sink)
    print(json.dumps({'outcome':outcome,'elapsed':time.monotonic()-began}),flush=True)
