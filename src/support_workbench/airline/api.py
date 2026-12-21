"""Authenticated airline HTTP boundary; optional explicit fixture Agent host."""
from contextlib import asynccontextmanager
import hashlib
from pathlib import Path
import re
import secrets
from typing import Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .contracts import Actor, AirlineError


Cabin = Literal['basic_economy', 'economy', 'business']


class StrictBody(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class NewRequest(StrictBody):
    reservation_id: str = Field(min_length=1, max_length=128)
    text: str = Field(default='', max_length=12000)


class Supplement(StrictBody):
    revision: int = Field(ge=1)
    text: str = Field(min_length=1, max_length=12000)


class FlightSearch(StrictBody):
    target_date: str | None = Field(default=None, min_length=10, max_length=10,
                                   pattern=r'^\d{4}-\d{2}-\d{2}$')
    cabin: Cabin | None = None
    limit: int = Field(default=10, ge=1, le=10)


class Quote(StrictBody):
    revision: int = Field(ge=1)
    target_flight_number: str = Field(min_length=1, max_length=32)
    target_date: str = Field(min_length=10, max_length=10, pattern=r'^\d{4}-\d{2}-\d{2}$')
    cabin: Cabin
    payment_id: str = Field(min_length=1, max_length=128)


class Confirmation(StrictBody):
    digest: str = Field(min_length=64, max_length=64, pattern=r'^[0-9a-f]{64}$')


class Submission(Confirmation):
    idempotency_key: str = Field(min_length=1, max_length=128)


class AgentStart(StrictBody):
    revision: int = Field(ge=1)
    start_key: str = Field(min_length=1, max_length=128, pattern=r'^[A-Za-z0-9._:-]+$')


class PolicySearch(StrictBody):
    revision: int = Field(ge=1)
    query: str = Field(min_length=1, max_length=2048)
    limit: int = Field(default=3, ge=1, le=3)


class PolicyRead(StrictBody):
    revision: int = Field(ge=1)
    evidence_id: str = Field(min_length=1, max_length=256)


def create_app(service, token_hashes, *, agent=None):
    """Map deployment-owned SHA256(token) to actor ID; role comes from service."""
    tokens = dict(token_hashes)
    if any(not isinstance(key, str) or re.fullmatch(r'[0-9a-f]{64}', key) is None
           or not isinstance(value, str) or not value for key, value in tokens.items()):
        raise ValueError('token_hash_map_required')
    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            if agent is not None:
                agent.close()

    app = FastAPI(title='Airline local booking change workbench', lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost', 'testserver'])
    bearer = HTTPBearer(auto_error=False)

    def actor(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
        if credentials is not None:
            supplied = hashlib.sha256(credentials.credentials.encode()).hexdigest()
            for expected, actor_id in tokens.items():
                if secrets.compare_digest(supplied, expected):
                    return Actor(actor_id)
        raise HTTPException(401, 'authentication_required')

    def checked(operation):
        try:
            return operation()
        except AirlineError as error:
            code = error.code if isinstance(error.code, str) and re.fullmatch(r'[a-z0-9_]+', error.code) else 'operation_failed'
            status = error.status_code if error.status_code in {400, 401, 403, 404, 409, 422, 429, 500, 503} else 500
            raise HTTPException(status, code) from None
        except Exception:
            # Never reflect storage exceptions, SQL, configuration or raw input.
            # A failed HTTP response is not proof that a commit did not occur.
            raise HTTPException(500, 'operation_outcome_unavailable') from None

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request, error):
        # Standard validation errors include the supplied input. Keep the schema
        # location/type without echoing unexpected user secrets or SQL strings.
        return JSONResponse(status_code=422, content={'detail': 'invalid_request', 'fields': [
            {'loc': list(item['loc']), 'type': item['type']} for item in error.errors()]})

    @app.get('/session')
    def session(user: Actor = Depends(actor)):
        return checked(lambda: service.session(user))

    @app.get('/agent-capabilities')
    def agent_capabilities():
        return agent.capabilities() if agent is not None else {
            'enabled': False, 'mode': None, 'real_model_configured': False}

    if agent is not None:
        @app.post('/requests/{request_id}/agent-runs')
        def start_agent(request_id: str, body: AgentStart, user: Actor = Depends(actor)):
            return checked(lambda: agent.start(user, request_id, body.revision, body.start_key))

        @app.get('/requests/{request_id}/agent-runs/current')
        def current_agent(request_id: str, user: Actor = Depends(actor)):
            return checked(lambda: agent.current(user, request_id))

        @app.get('/agent-runs/{run_id}')
        def get_agent(run_id: str, user: Actor = Depends(actor)):
            return checked(lambda: agent.get(user, run_id))

        @app.post('/agent-runs/{run_id}/cancel')
        def cancel_agent(run_id: str, body: StrictBody, user: Actor = Depends(actor)):
            return checked(lambda: agent.cancel(user, run_id))

        if agent.policy_index is not None:
            @app.post('/requests/{request_id}/policy-search')
            def search_policy(request_id: str, body: PolicySearch, user: Actor = Depends(actor)):
                return checked(lambda: agent.policy_search(
                    user, request_id, body.revision, body.query, body.limit))

            @app.post('/requests/{request_id}/policy-read')
            def read_policy(request_id: str, body: PolicyRead, user: Actor = Depends(actor)):
                return checked(lambda: agent.policy_read(
                    user, request_id, body.revision, body.evidence_id))

    @app.get('/reservations')
    def reservations(user: Actor = Depends(actor)):
        return checked(lambda: service.list_reservations(user))

    @app.get('/reservations/{reservation_id}')
    def reservation(reservation_id: str, user: Actor = Depends(actor)):
        return checked(lambda: service.get_reservation(user, reservation_id))

    @app.post('/requests')
    def create_request(body: NewRequest, user: Actor = Depends(actor)):
        return checked(lambda: service.create_request(user, body.reservation_id, body.text))

    @app.get('/requests/{request_id}')
    def get_request(request_id: str, user: Actor = Depends(actor)):
        return checked(lambda: service.get_request(user, request_id))

    @app.post('/requests/{request_id}/supplements')
    def supplement(request_id: str, body: Supplement, user: Actor = Depends(actor)):
        return checked(lambda: service.supplement(user, request_id, body.revision, body.text))

    @app.post('/requests/{request_id}/flights')
    def flights(request_id: str, body: FlightSearch, user: Actor = Depends(actor)):
        return checked(lambda: service.search_flights(user, request_id, body.target_date, body.cabin, body.limit))

    @app.post('/requests/{request_id}/quotes')
    def quote(request_id: str, body: Quote, user: Actor = Depends(actor)):
        return checked(lambda: service.quote_change(user, request_id, body.revision,
            body.target_flight_number, body.target_date, body.cabin, body.payment_id))

    @app.get('/quotes/{quote_id}')
    def get_quote(quote_id: str, user: Actor = Depends(actor)):
        return checked(lambda: service.get_quote(user, quote_id))

    @app.post('/quotes/{quote_id}/confirm')
    def confirm(quote_id: str, body: Confirmation, user: Actor = Depends(actor)):
        return checked(lambda: service.confirm(user, quote_id, body.digest))

    @app.post('/quotes/{quote_id}/submit')
    def submit(quote_id: str, body: Submission, user: Actor = Depends(actor)):
        return checked(lambda: service.submit(user, quote_id, body.digest, body.idempotency_key))

    @app.get('/quotes/{quote_id}/receipt')
    def quote_receipt(quote_id: str, user: Actor = Depends(actor)):
        return checked(lambda: service.receipt_for_quote(user, quote_id))

    @app.get('/receipts/{receipt_id}')
    def receipt(receipt_id: str, user: Actor = Depends(actor)):
        return checked(lambda: service.get_receipt(user, receipt_id))

    @app.get('/policy')
    def policy(user: Actor = Depends(actor)):
        return checked(lambda: service.policy_evidence(user))

    @app.middleware('http')
    async def response_headers(request, call_next):
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Airline-HTTP-ID'] = uuid4().hex
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        return response

    web = Path(__file__).resolve().parents[3] / 'web' / 'airline'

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
