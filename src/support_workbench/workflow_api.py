"""Authenticated local business API. A model transport is disabled by default."""
import hashlib
import secrets
import time
from uuid import uuid4
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .guard import Rejected
from .knowledge import AccessDenied, EvidenceUnavailable, Principal
from .observability import observer


class StrictBody(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class NewRequest(StrictBody):
    text: str = Field(min_length=1, max_length=12000)
    version: str = Field(min_length=1, max_length=64)


class Revision(StrictBody):
    revision: int = Field(ge=1)


class Supplement(Revision):
    text: str = Field(min_length=1, max_length=12000)
    version: str | None = Field(default=None, min_length=1, max_length=64)


class Edit(Revision):
    number: int = Field(ge=1)
    text: str = Field(min_length=1, max_length=20000)
    citations: list[str] = Field(min_length=1, max_length=10)


class Confirmation(Revision):
    number: int = Field(ge=1)
    digest: str = Field(min_length=64, max_length=64)
    idempotency_key: str = Field(min_length=1, max_length=128)


def create_app(workflow, token_hashes, runtime=None, *, runtime_mode='disabled', task_queue=None, event_sink=None, imports=None):
    if task_queue is not None:
        if runtime is not None or runtime_mode not in {'fixture', 'disabled'}:
            raise ValueError('queue_requires_no_inline_runtime_and_known_mode')
    elif (runtime is None) != (runtime_mode == 'disabled'):
        # Old injected adapters remain usable, but do not silently advertise a real model.
        runtime_mode = 'injected' if runtime is not None else 'disabled'
    app = FastAPI(title='Support Workbench local business slice')
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost', 'testserver'])
    tokens = dict(token_hashes)
    auth = HTTPBearer(auto_error=False)

    def principal(credentials: HTTPAuthorizationCredentials | None = Depends(auth)):
        if credentials is not None:
            digest = hashlib.sha256(credentials.credentials.encode()).hexdigest()
            for token_hash, user_id in tokens.items():
                if secrets.compare_digest(digest, token_hash):
                    return Principal(user_id)
        raise HTTPException(401, 'authentication_required')

    def checked(fn):
        try:
            return fn()
        except AccessDenied:
            raise HTTPException(403, 'access_denied') from None
        except EvidenceUnavailable:
            raise HTTPException(409, 'evidence_unavailable') from None
        except Rejected as exc:
            status = 503 if str(exc).startswith(('storage_busy_', 'storage_unavailable_')) else 429 if str(exc) == 'queue_full' else 409
            raise HTTPException(status, str(exc)) from None

    @app.get('/session')
    def session(user: Principal = Depends(principal)):
        if imports is not None:
            def identity():
                with workflow.knowledge.connection() as db:
                    member = workflow.knowledge._member(db, user)
                    role = db.execute('SELECT role FROM workflow_role WHERE user_id=? AND workspace=?',
                                      (user.user_id, member['workspace'])).fetchone()
                    return {'user_id': user.user_id, 'workspace': member['workspace'],
                            'role': role['role'] if role else member['role'],
                            'permissions': {'requests': role is not None, 'imports': True,
                                            'manage_imports': member['role'] == 'editor'}}
            return {**checked(identity), 'runtime_mode': runtime_mode, 'execution_mode': 'queued'}
        return {**checked(lambda: workflow.profile(user)), 'runtime_mode': runtime_mode,
                'execution_mode': 'queued' if task_queue is not None else 'inline'}

    if imports is not None:
        if imports.database is not getattr(workflow.knowledge, 'database', None):
            raise ValueError('shared_import_database_required')
        from .import_api import register
        register(app, imports, principal)

    if task_queue is not None:
        @app.get('/requests/{request_id}/trace')
        def trace(request_id: str, user: Principal = Depends(principal)):
            return checked(lambda: task_queue.trace(user, request_id))

        @app.get('/observability/metrics')
        def metrics(user: Principal = Depends(principal)):
            return checked(lambda: task_queue.metrics(user))

        @app.post('/queued-requests', status_code=202)
        def create_queued(body: NewRequest, user: Principal = Depends(principal)):
            return checked(lambda: task_queue.create_and_enqueue(user, body.text, body.version))

        @app.post('/requests/{request_id}/tasks', status_code=202)
        def enqueue(request_id: str, body: Revision, user: Principal = Depends(principal)):
            task_id = checked(lambda: task_queue.enqueue(user, request_id, body.revision))
            return checked(lambda: task_queue.get(user, task_id))

        @app.get('/tasks/{task_id}')
        def task_status(task_id: str, user: Principal = Depends(principal)):
            return checked(lambda: task_queue.get(user, task_id))

        @app.post('/tasks/{task_id}/cancel')
        def task_cancel(task_id: str, user: Principal = Depends(principal)):
            checked(lambda: task_queue.cancel(user, task_id))
            return checked(lambda: task_queue.get(user, task_id))

    @app.get('/requests')
    def inbox(user: Principal = Depends(principal)):
        return {'items': checked(lambda: workflow.list_requests(user)), 'limit': 50}

    @app.get('/requests/{request_id}/evidence/{evidence_id}')
    def evidence(request_id: str, evidence_id: str, user: Principal = Depends(principal)):
        return checked(lambda: workflow.evidence(user, request_id, evidence_id))

    @app.post('/requests')
    def create(body: NewRequest, user: Principal = Depends(principal)):
        return checked(lambda: workflow.create(user, body.text, body.version))

    @app.get('/requests/{request_id}')
    def get(request_id: str, user: Principal = Depends(principal)):
        return checked(lambda: workflow.get(user, request_id))

    @app.post('/requests/{request_id}/supplements')
    def supplement(request_id: str, body: Supplement, user: Principal = Depends(principal)):
        return checked(lambda: workflow.supplement(user, request_id, body.revision, body.text, body.version))

    @app.post('/requests/{request_id}/runs')
    def run(request_id: str, body: Revision, user: Principal = Depends(principal)):
        checked(lambda: workflow.get(user, request_id))
        if runtime is None:
            raise HTTPException(503, 'model_transport_disabled')
        return checked(lambda: runtime.execute(user, request_id, body.revision))

    @app.post('/runs/{run_id}/cancel')
    def cancel(run_id: str, user: Principal = Depends(principal)):
        if runtime is not None:
            checked(lambda: runtime.cancel(user, run_id))
        else:
            checked(lambda: workflow.terminate(user, run_id, 'cancelled', 'user_cancelled'))
        return {'status': 'cancelled_or_already_terminal'}

    @app.put('/requests/{request_id}/draft')
    def edit(request_id: str, body: Edit, user: Principal = Depends(principal)):
        return checked(lambda: workflow.edit_draft(user, request_id, body.revision, body.number,
                                                   {'text': body.text, 'citations': body.citations}))

    @app.post('/requests/{request_id}/confirm')
    def confirm(request_id: str, body: Confirmation, user: Principal = Depends(principal)):
        return checked(lambda: workflow.confirm(user, request_id, body.revision, body.number, body.digest, body.idempotency_key))

    @app.middleware('http')
    async def no_store(request, call_next):
        began, http_id, status = time.monotonic(), uuid4().hex, 500
        try:
            response = await call_next(request)
            status = response.status_code
        finally:
            if event_sink is not None:
                observer().submit(event_sink, {'event':'http_completed', 'http_id':http_id,
                    'method':request.method, 'route':getattr(request.scope.get('route'), 'path', 'unmatched'),
                    **{k:v for k,v in request.path_params.items()
                       if 200 <= status < 300 and k in {'request_id','task_id','run_id'}},
                    'status':status, 'duration_ms':1000*(time.monotonic()-began)})
        response.headers['X-Workbench-HTTP-ID'] = http_id
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        return response

    web = Path(__file__).resolve().parents[2] / 'web' / 'dist'

    @app.get('/', include_in_schema=False)
    def index():
        return FileResponse(web / 'index.html')

    @app.get('/assets/app.js', include_in_schema=False)
    def javascript():
        return FileResponse(web / 'app.js', media_type='text/javascript')

    @app.get('/assets/app.css', include_in_schema=False)
    def stylesheet():
        return FileResponse(web / 'app.css', media_type='text/css')

    return app
