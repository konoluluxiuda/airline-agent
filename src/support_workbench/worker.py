"""One coordinator process and a bounded child for each claimed Agent attempt."""
import ctypes
import multiprocessing
import os
from pathlib import Path
import resource
import signal
import sys
import time

from .guard import Rejected
from .postgres import PostgresDatabase
from .tasks import TaskQueue
from .observability import attempt_id, observer


def fixture_attempt(config_file, claim):
    from .tasks import QueuedWorkflow
    from .knowledge import Principal
    from .workflow_runtime import WorkflowRuntime
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root / 'integration/onyx_probe'), str(root / 'integration/workflow_probe')]
    from fixture import FakeLLM
    from business_policy import policy
    workflow = QueuedWorkflow(PostgresDatabase(config_file), claim)
    WorkflowRuntime(workflow, lambda: FakeLLM(policy)).execute_attempt(Principal(claim['user_id']), claim)


def _attempt_entry(parent_pid, target, config_file, claim):
    # Linux parent-death protection: a killed coordinator must not orphan an Agent.
    if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
        raise RuntimeError('parent_death_signal_unavailable')
    if os.getppid() != parent_pid:
        os._exit(18)
    resource.setrlimit(resource.RLIMIT_AS, (4 * 1024 ** 3, 4 * 1024 ** 3))
    resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
    # Upstream stderr may contain raw model/exception text. Business/task events
    # remain durable; do not forward child stdout/stderr to shared worker logs.
    with open(os.devnull, 'w') as sink:
        os.dup2(sink.fileno(), 1); os.dup2(sink.fileno(), 2)
    target(config_file, claim)


def stop_child(child):
    if child.is_alive():
        child.terminate(); child.join(1)
    if child.is_alive():
        child.kill(); child.join(2)
    if child.is_alive():
        raise RuntimeError('child_did_not_exit')


def run_once(config_file, worker_id, *, target=fixture_attempt, timeout=58, emit=None):
    if not 0.2 <= timeout <= 58:
        raise ValueError('invalid_worker_timeout')
    queue = TaskQueue(PostgresDatabase(config_file))
    queue.recover_one()
    claim = queue.claim(worker_id)
    if claim is None:
        return None
    metadata = {k: claim[k] for k in ('task_id', 'run_id', 'owner', 'owner_version')}
    metadata.update(request_id=claim['context']['request_id'], revision=claim['context']['revision'],
                    attempt_id=attempt_id(claim['task_id'], claim['owner_version'], claim['run_id']))
    child = multiprocessing.get_context('spawn').Process(
        target=_attempt_entry, args=(os.getpid(), target, str(config_file), claim))
    deadline = time.monotonic() + timeout
    reason = 'child_exit'
    try:
        child.start()
        observer().submit(emit, {**metadata, 'event': 'attempt_started', 'child_pid': child.pid})
        next_heartbeat = 0
        while child.is_alive():
            if time.monotonic() >= deadline:
                reason = 'worker_timeout'
                break
            if time.monotonic() >= next_heartbeat:
                try:
                    state = queue.heartbeat(claim)
                except Rejected:
                    reason = 'ownership_lost'
                    break
                if state != 'running':
                    child.join(3)
                    break
                next_heartbeat = time.monotonic() + 2
            child.join(0.05)
    finally:
        if child.pid is not None:
            stop_child(child)
        try:
            queue.fail_claim(claim, reason if reason in {'child_exit', 'worker_timeout'} else 'worker_shutdown')
        except Rejected:
            pass  # A reaper/new owner controls the task. Never overwrite it.
    outcome = {**metadata, 'event': 'attempt_exited', 'child_exit_code': child.exitcode, 'reason': reason}
    observer().submit(emit, {**outcome, **observer().stats()})
    observer().drain(.1)
    outcome['observation'] = observer().stats()
    child.close()
    return outcome
