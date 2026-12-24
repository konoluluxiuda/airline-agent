"""Private, lazy SQLite journal. Client summaries never authorize business actions."""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import stat
import time
from uuid import uuid4

from .contracts import AirlineError


WORKFLOWS = ('policy_consultation', 'flight_discovery', 'aftersales_compare', 'booking_change')
_SCHEMA = """
CREATE TABLE IF NOT EXISTS airline_sessions(
 workspace TEXT, thread_id TEXT, actor_id TEXT NOT NULL, reservation_id TEXT,
 active_workflow TEXT, summary_json TEXT NOT NULL, updated_at REAL NOT NULL,
 PRIMARY KEY(workspace, thread_id));
CREATE TABLE IF NOT EXISTS airline_session_turns(
 seq INTEGER PRIMARY KEY AUTOINCREMENT, workspace TEXT NOT NULL, thread_id TEXT NOT NULL,
 actor_id TEXT NOT NULL, turn_id TEXT NOT NULL, workflow TEXT NOT NULL, ref_id TEXT,
 user_text TEXT, summary_text TEXT, slots_json TEXT, context_telemetry_json TEXT,
 created_at REAL, UNIQUE(workspace, actor_id, turn_id));
"""


def _json(data):
    try:
        result = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False)
        if len(result.encode()) <= 120_000:
            return result
    except (TypeError, ValueError, RecursionError):
        pass
    raise AirlineError('invalid_session_data', 422)


def _view(row):
    return {k.removesuffix('_json'): json.loads(v) if k.endswith('_json') else v
            for k, v in dict(row).items()}


class SessionHub:
    def __init__(self, path, service):
        self.path = Path(path).absolute()
        self.service = service

    def _scope(self, actor):
        identity = self.service.session(actor)
        if identity['role'] != 'traveler':
            raise AirlineError('access_denied', 403)
        return identity['workspace'], identity['user_id']

    @contextmanager
    def _db(self, *, write=False):
        path = self.path
        if path.resolve() != path:
            raise AirlineError('unsafe_session_path', 403)
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600):
                raise AirlineError('unsafe_session_path', 403)
            with closing(sqlite3.connect(path)) as db:
                if not os.path.samestat(info, path.lstat()):
                    raise AirlineError('unsafe_session_path', 403)
                db.row_factory = sqlite3.Row
                db.executescript(_SCHEMA)
                with db:
                    db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                    yield db
        finally:
            os.close(fd)

    @staticmethod
    def _owned(db, scope, thread_id):
        row = db.execute('''SELECT * FROM airline_sessions
            WHERE workspace=? AND actor_id=? AND thread_id=?''', (*scope, thread_id)).fetchone()
        if row is None:
            raise AirlineError('session_not_found', 404)
        return _view(row)

    def create(self, actor, *, reservation_id=None, active_workflow=None):
        scope = self._scope(actor)
        if reservation_id is not None:
            self.service.get_reservation(actor, reservation_id)
        if active_workflow is not None and active_workflow not in WORKFLOWS:
            raise AirlineError('invalid_workflow', 422)
        thread_id = uuid4().hex
        with self._db(write=True) as db:
            db.execute('INSERT INTO airline_sessions VALUES (?,?,?,?,?,?,?)',
                       (scope[0], thread_id, scope[1], reservation_id, active_workflow, '{}', time.time()))
            return self._owned(db, scope, thread_id)

    def get(self, actor, thread_id):
        scope = self._scope(actor)
        with self._db() as db:
            session = self._owned(db, scope, thread_id)
            session['turns'] = [_view(row) for row in db.execute('''SELECT * FROM airline_session_turns
                WHERE workspace=? AND actor_id=? AND thread_id=? ORDER BY seq''', (*scope, thread_id))]
            return session

    def append(self, actor, thread_id, *, turn_id, workflow, user_text, summary_text='',
               ref_id=None, slots=None, context_telemetry=None):
        scope = self._scope(actor)
        if workflow not in WORKFLOWS or not turn_id:
            raise AirlineError('invalid_session_turn', 422)
        fields = dict(thread_id=thread_id, workflow=workflow, ref_id=ref_id, user_text=user_text,
                      summary_text=summary_text, slots_json=_json(slots or {}),
                      context_telemetry_json=_json(dict(context_telemetry or {})))
        with self._db(write=True) as db:
            self._owned(db, scope, thread_id)
            previous = db.execute('''SELECT * FROM airline_session_turns
                WHERE workspace=? AND actor_id=? AND turn_id=?''', (*scope, turn_id)).fetchone()
            if previous:
                if any(previous[k] != v for k, v in fields.items()):
                    raise AirlineError('turn_id_conflict', 409)
                return _view(previous)
            now = time.time()
            cursor = db.execute('''INSERT INTO airline_session_turns
                (workspace,actor_id,turn_id,thread_id,workflow,ref_id,user_text,summary_text,
                 slots_json,context_telemetry_json,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                (*scope, turn_id, *fields.values(), now))
            summary = _json(dict(summary_text=summary_text, slots=slots or {}, ref_id=ref_id))
            db.execute('''UPDATE airline_sessions SET active_workflow=?, summary_json=?, updated_at=?
                WHERE workspace=? AND actor_id=? AND thread_id=?''',
                (workflow, summary, now, *scope, thread_id))
            return _view(db.execute('SELECT * FROM airline_session_turns WHERE seq=?',
                                    (cursor.lastrowid,)).fetchone())
