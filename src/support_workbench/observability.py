"""Content-free local diagnostics. Export is lossy, bounded and never retried.

A single daemon per process may be blocked by a broken sink. The caller keeps
running and the bounded queue drops excess records; no thread per event/run.
"""
import hashlib
import queue
import re
import threading
import time

EVENTS = {'attempt_started', 'attempt_exited', 'storage_or_claim_rejected', 'http_completed'}
REASONS = {'child_exit', 'worker_timeout', 'ownership_lost', 'worker_shutdown',
           'storage_busy_no_automatic_retry', 'storage_unavailable_outcome_may_be_unknown',
           'worker_lease_expired', 'stale_worker_owner', 'worker_identity_revoked', 'task_not_running',
           'user_cancelled', 'request_revised', 'lease_expired_after_dispatch', 'lease_expired_before_dispatch',
           'safe_requeue', 'no_dispatch_record', 'attempt_limit', 'queue_full',
           'run_completed', 'run_needs_info', 'run_cancelled', 'run_failed', 'run_limit'}
ROUTES = {'/session', '/requests', '/queued-requests', '/tasks/{task_id}', '/tasks/{task_id}/cancel',
          '/imports', '/imports/{job_id}', '/imports/{job_id}/original', '/imports/{job_id}/cancel',
          '/imports/{job_id}/withdraw',
          '/requests/{request_id}', '/requests/{request_id}/tasks', '/requests/{request_id}/supplements',
          '/requests/{request_id}/runs', '/runs/{run_id}/cancel', '/requests/{request_id}/draft',
          '/requests/{request_id}/confirm', '/requests/{request_id}/evidence/{evidence_id}',
          '/requests/{request_id}/trace', '/observability/metrics', '/', '/assets/app.js', '/assets/app.css'}


def opaque(kind, value):
    return hashlib.sha256((kind + ':' + str(value)).encode()).hexdigest()[:32]


def trace_id(request_id): return opaque('request', request_id)


def attempt_id(task_id, version, run_id):
    return opaque('attempt', f'{task_id}:{version}:{run_id}')


def reason(value): return value if value in REASONS else 'other'


def clean(event):
    if event.get('event') not in EVENTS: return None
    result = {'event':event['event'], 'timestamp':time.time()}
    for key in ('request_id','task_id','run_id'):
        value = event.get(key)
        if isinstance(value,str) and re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}',value):
            result[key] = value
    if 'request_id' in result: result['trace_id'] = trace_id(result['request_id'])
    if 'owner' in event: result['owner'] = opaque('worker',event['owner'])
    for key in ('http_id','attempt_id'):
        value = event.get(key)
        if isinstance(value,str) and re.fullmatch('[0-9a-f]{32}',value): result[key] = value
    for key in ('owner_version','revision','child_pid','child_exit_code','status','export_errors','export_dropped'):
        value = event.get(key)
        if type(value) is int and -1000 <= value <= 2**63-1: result[key] = value
    if 'reason' in event: result['reason'] = reason(event['reason'])
    value = event.get('duration_ms')
    if type(value) in (int,float) and 0 <= value <= 86400000: result['duration_ms'] = round(value,3)
    if 'route' in event: result['route'] = event['route'] if event['route'] in ROUTES else 'unmatched'
    if event.get('method') in {'GET','POST','PUT','DELETE','PATCH','OPTIONS','HEAD'}: result['method'] = event['method']
    return result


class Observer:
    def __init__(self, capacity=64):
        if type(capacity) is not int or not 1 <= capacity <= 1024:
            raise ValueError('bounded_observation_capacity_required')
        self.queue = queue.Queue(maxsize=capacity)
        self.errors = self.dropped = 0
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._consume, daemon=True, name='local-observation-export')
        self.thread.start()

    def submit(self, sink, event):
        if sink is None: return
        try:
            value = clean(event)
            if value is None: return
            self.queue.put_nowait((sink,value))
        except queue.Full:
            with self.lock: self.dropped += 1
        except Exception:
            with self.lock: self.errors += 1

    def _consume(self):
        while True:
            sink,event = self.queue.get()
            try: sink(event)
            except BaseException:
                # Do not serialize the exception or recursively log exporter errors.
                with self.lock: self.errors += 1
            finally: self.queue.task_done()

    def drain(self, timeout=.1):
        deadline = time.monotonic()+timeout
        while self.queue.unfinished_tasks and time.monotonic()<deadline: time.sleep(.001)
        return self.queue.unfinished_tasks == 0

    def stats(self):
        with self.lock:
            return {'export_errors':self.errors,'export_dropped':self.dropped,'queued':self.queue.qsize()}


_default = None
_default_lock = threading.Lock()


def observer():
    global _default
    with _default_lock:
        if _default is None: _default = Observer()
        return _default
