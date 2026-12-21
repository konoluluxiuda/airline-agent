#!/usr/bin/env python3
"""Run the local Chinese business demo with isolated state and the pinned glossary."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
from threading import Lock
from typing import Literal

from fastapi import Depends, HTTPException, Path as PathParameter, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from airline_rag_web import ROOT, AGENT_DB
from airline_queue_web import api_lock
from airline_deepseek_web import SafeParser, read_provider_key
from support_workbench.airline.agent_runtime import AgentController, RagFeedbackFixture, _saved_text
from support_workbench.airline.agent_store import REQUEST_MODELS, REQUEST_TOOLS, AgentStore, AgentStoreError
from support_workbench.airline.api import create_app
from support_workbench.airline.bootstrap import SetupError, _private_bytes, _private_write, bind_listener, initialize_state, load_state, state_path, validate_port, validate_sources
from support_workbench.airline.candidate_policy import CandidatePolicyIndex
from support_workbench.airline.consultation_history import ConsultationHistory
from support_workbench.airline.contracts import Actor, AirlineError
from support_workbench.airline.flight_options import FlightOptionsMixin, MAX_BUDGET_CENTS, TIME_PATTERN, target_fare
from support_workbench.airline.manual_review_store import ReviewTaskStore, initialize_review_tasks
from support_workbench.airline.provider_store import ProviderBudgetStore
from support_workbench.airline.repository import SQLiteRepository, StorageError
from support_workbench.airline.service import CABINS, SCENARIO, AirlineService, flight_key, guarded, require


PROFILE = 'bilingual_glossary_v0'
MODE = 'local-chinese-fixture'
MARKER = 'chinese-agent-state.json'
LIVE_PREFIX = 'airline-zh-live-'
TURN_DB = 'conversation-turns.sqlite3'
PDF_HISTORY_DB = 'pdf-consultation-history.sqlite3'
PDF_CORPUS = 'pdf-consultation'
_CONVERSATION_ID = r'^[a-f0-9]{32}$'
_TURN_ID = r'^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$'
_PDF_ID = r'^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$'
PROVIDER_DB = 'provider-budget.sqlite3'
_CHINESE_DATE = re.compile(r'(?<![0-9])([0-9]{4})年\s*([0-9]{1,2})月\s*([0-9]{1,2})[日号]')
_EXPLICIT_ID = re.compile(r'(?<![A-Za-z0-9_])(?:HAT[0-9]{3}|(?:gift_card|credit_card)_[0-9]+)(?![A-Za-z0-9_])', re.I)
_CABIN = re.compile(r'基础经济舱|基本经济舱|基本舱|商务舱|经济舱|\bbasic[ _]economy\b|\bbusiness\b|\beconomy\b', re.I)
_BASIC_CABINS = {'基础经济舱', '基本经济舱', '基本舱', 'basic economy', 'basic_economy'}
_REJECTION_TEXT = {
    'policy_denied': '当前订单不符合本实例的改签政策。',
    'insufficient_funds': '指定的礼品卡余额不足，请提供其他本人已登记的付款方式。',
    'invalid_payment': '指定的付款方式未登记或不适用于本次改签。',
    'unsupported_itinerary': '本实例仅办理符合范围的单程、单航段订单。',
    'no_change': '目标行程与原订单相同。',
    'outside_booking_window': '目标日期超出本实例的可查询日期范围。',
}


def normalize_fields(text):
    text = _CHINESE_DATE.sub(lambda m: f'{m[1]}-{int(m[2]):02}-{int(m[3]):02}', text)
    return _EXPLICIT_ID.sub(lambda m: f' {m[0]} ', text)


class ChineseBusinessService(FlightOptionsMixin, AirlineService):
    """Apply the demo's schedule window and retire replaced quotes."""

    def __init__(self, repository, workspace, booking_end):
        super().__init__(repository, workspace)
        self.date_window = {'min': SCENARIO.date().isoformat(), 'max': booking_end}
        self._quote_lock = Lock()

    def _day(self, value):
        day = super()._day(value)
        require(self.date_window['min'] <= value <= self.date_window['max'],
                'outside_booking_window', 422)
        return day

    @guarded
    def preview_change(self, actor, reservation_id, target_date, number=None, cabin=None, request_id=None):
        """Check one target against live fixture facts without creating a quote."""
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {'traveler'})
            row = self._reservation(tx, member, reservation_id)
            return self._preview_change(tx, member, row, target_date, number, cabin, request_id, actor.user_id)

    def _preview_change(self, tx, member, row, target_date, number, cabin, request_id=None, actor_id=None):
        order = row['data']
        self._shape(order)
        if target_date is not None:
            self._day(target_date)

        # The current proposal can identify the requested trip, but its
        # saved price and seat count are never used for the preview.
        inferred_flight = False
        if request_id:
            request = self._request(tx, member, request_id, operator=False)['data']
            require(request['reservation_id'] == row['id'] and request['owner_actor_id'] == actor_id,
                    'access_denied', 403)
            if request['quote_id'] and request['state'] != 'closed':
                proposal = self._quote(tx, member, request['quote_id'])['data']['proposal']
                goal = proposal.get('new_flight')
                if (goal and proposal['request_revision'] == request['revision']
                        and (target_date is None or target_date == goal['date'])
                        and (number is None or number == goal['flight_number'])):
                    inferred_flight = number is None
                    number = number or goal['flight_number']
                    target_date = target_date or goal['date']
                    cabin = cabin or goal['cabin']
        if not target_date or not number:
            return {'status': 'needs_info', 'missing': [
                key for key, value in (('target_date', target_date), ('flight_number', number)) if not value]}

        inferred_cabin = cabin is None
        cabin = cabin or order['cabin']
        old = order['flights'][0]
        changed_flight = (number, target_date) != (old['flight_number'], old['date'])
        if order['cabin'] == 'basic_economy' and changed_flight:
            raise AirlineError('policy_denied')
        require(cabin in CABINS and order['cabin'] in CABINS, 'unsupported_cabin')
        require(changed_flight or cabin != order['cabin'], 'no_change')
        original = tx.get('flight', flight_key(old['flight_number'], old['date']))
        target = tx.get('flight', flight_key(number, target_date))
        require(original is not None and target is not None
                and self._future(original['data']) and self._future(target['data']), 'flight_unavailable')
        flight = target['data']
        fare = target_fare(order, flight, cabin)
        self._policy(tx)
        return {'status': 'available', 'flight_number': number, 'target_date': target_date, 'cabin': cabin,
                'available_seats': fare['available_seats'], 'party_size': fare['party_size'],
                'delta_cents': fare['delta_cents'],
                'inferred_flight': inferred_flight, 'inferred_cabin': inferred_cabin}

    @guarded
    def quote_change(self, actor, request_id, revision, target_flight_number, target_date, cabin, payment_id):
        # Persist withdrawal before repricing so a rejected attempt leaves no
        # active prior quote. The snapshot stays readable by its quote ID.
        with self._quote_lock:
            with self.repository.transaction(self.workspace, write=True) as tx:
                member = self._member(tx, actor, {'traveler'})
                row = self._request(tx, member, request_id, operator=False)
                request = row['data']
                require(type(revision) is int and revision > 0, 'invalid_argument', 422)
                require(request.get('operation') != 'cancellation', 'cancellation_request_not_changeable')
                require(request['revision'] == revision, 'stale_revision')
                require(request['state'] != 'closed', 'already_committed')
                if request['quote_id']:
                    tx.update('request', request_id, {**request, 'quote_id': None, 'state': 'open'}, row['version'])
                    tx.audit('proposal_withdrawn', {'request_id': request_id,
                                                  'revision': revision, 'quote_id': request['quote_id']})
            return super().quote_change(actor, request_id, revision, target_flight_number, target_date, cabin, payment_id)

    @guarded
    def get_quote(self, actor, quote_id):
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {'traveler', 'operator'})
            quote = self._quote(tx, member, quote_id)['data']
            if quote['status'] != 'committed':
                request = self._request(tx, member, quote['request_id'])['data']
                if request['quote_id'] != quote_id or request['revision'] != quote['proposal']['request_revision']:
                    return {**quote, 'status': 'superseded'}
                if self._now() >= quote['proposal']['expires_at']:
                    return {**quote, 'status': 'expired'}
            return quote


class ChineseBusinessFixture(RagFeedbackFixture):
    def __call__(self, messages, definitions):
        text = _saved_text(messages)
        if not text.strip() or len(text) > 1024:
            return {'type': 'needs_info', 'message': '请填写不超过 1024 字的明确改签需求。'}
        cabins = _CABIN.findall(text)
        if cabins and cabins[-1].lower() in _BASIC_CABINS:
            return {'type': 'needs_info', 'message': '基础经济舱不在可选目标舱位内。请明确选择经济舱或商务舱，尚未核价。'}
        normalized = [
            {**message, 'content': normalize_fields(message['content'])}
            if message.get('role') == 'user' else message
            for message in messages
        ]
        action = super().__call__(normalized, definitions)
        if action.get('name') == 'search_policy':
            action['arguments']['query'] = text
        elif action.get('type') == 'answer':
            last = messages[-1]
            if last.get('role') == 'tool' and isinstance(last.get('content'), dict):
                reason = last['content'].get('reason')
                if reason in _REJECTION_TEXT:
                    action['message'] = f'{_REJECTION_TEXT[reason]} 尚未办理。（{reason}）'
        return action


class ChineseAgentStore(AgentStore):
    def request_budget(self, workspace, actor_id, request_id):
        with self._transaction() as conn:
            row = self._request(conn, workspace, actor_id, request_id)
            return {'models': row['models'], 'tools': row['tools']} if row is not None else {'models': 0, 'tools': 0}


class ChineseBusinessController(AgentController):
    def __init__(self, service, store, index):
        super().__init__(service, store, policy_index=index, model_factory=ChineseBusinessFixture)
        self._launch_lock = Lock()

    def capabilities(self):
        return {**super().capabilities(), 'chinese_business_input': True, 'query_profile': PROFILE,
                'date_window': self.service.date_window}

    def _validate_retrieval(self, evidence):
        super()._validate_retrieval(evidence)
        self._index_call('validate_search_trace', evidence)

    def current(self, actor, request_id):
        response = super().current(actor, request_id)
        try:
            return {**response, 'request_budget': self.store.request_budget(self.service.workspace, actor.user_id, request_id)}
        except AgentStoreError as error:
            raise self._store_error(error) from None

    def start(self, actor, request_id, revision, start_key):
        # On this single-process demo, a UI retry or another tab restores the
        # same revision. Check the persisted ceilings before order preparation.
        with self._launch_lock:
            business = self._scope(actor, request_id, revision, open_request=True)
            require(business.get('operation') != 'cancellation', 'cancellation_request_not_changeable')
            try:
                existing = self.store.lookup_start(self.service.workspace, actor.user_id, request_id, revision, start_key)
                if existing is None:
                    existing = self.store.current(self.service.workspace, actor.user_id, request_id, revision)
                if existing is not None:
                    return self._deliver(actor, existing)
                budget = self.store.request_budget(self.service.workspace, actor.user_id, request_id)
            except AgentStoreError as error:
                raise self._store_error(error) from None
            require(budget['models'] < REQUEST_MODELS and budget['tools'] < REQUEST_TOOLS, 'request_budget_exhausted')
            require(len(business['text']) <= 1024, 'agent_text_too_long', 422)
            return super().start(actor, request_id, revision, start_key)


class ConversationTurn(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    turn_key: str = Field(pattern=r'^[0-9a-f-]{36}$')
    reservation_id: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=1024)
    request_id: str | None = Field(default=None, min_length=1, max_length=128)
    revision: int | None = Field(default=None, ge=1)
    pending_preview: bool = False


class ConsultationTurn(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    conversation_id: str | None = Field(default=None, pattern=_CONVERSATION_ID)
    turn_id: str = Field(pattern=r'^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$')
    text: str = Field(min_length=1, max_length=500)


CancellationReason = Literal['change_of_plan', 'airline_cancelled', 'other']


class FlightOptionsQuery(BaseModel):
    model_config = ConfigDict(extra='forbid')
    target_date: str = Field(pattern=r'^[0-9]{4}-[0-9]{2}-[0-9]{2}$')
    cabin: Literal['basic_economy', 'economy', 'business'] | None = None
    earliest_departure: str | None = Field(default=None, pattern=f'^{TIME_PATTERN}$')
    latest_departure: str | None = Field(default=None, pattern=f'^{TIME_PATTERN}$')
    max_extra_cents: int | None = Field(default=None, ge=0, le=MAX_BUDGET_CENTS)
    max_total_cents: int | None = Field(default=None, ge=0, le=MAX_BUDGET_CENTS)
    sort_by: Literal['cheapest', 'earliest'] = 'cheapest'
    origin: str | None = Field(default=None, pattern=r'^[A-Z]{3}$')
    destination: str | None = Field(default=None, pattern=r'^[A-Z]{3}$')
    party_size: int | None = Field(default=None, ge=1, le=5)


class ScheduleOptionsQuery(FlightOptionsQuery):
    same_day_arrival: bool = False
    connection_mode: Literal['direct', 'one_stop'] = 'direct'
    via_airport: str | None = Field(default=None, pattern=r'^[A-Z]{3}$')
    min_layover_minutes: int | None = Field(default=None, ge=60, le=720)
    max_layover_minutes: int | None = Field(default=None, ge=60, le=720)
    origin: str = Field(pattern=r'^[A-Z]{3}$')
    destination: str = Field(pattern=r'^[A-Z]{3}$')
    party_size: int = Field(ge=1, le=5)
    cabin: Literal['basic_economy', 'economy', 'business']


class CancellationSelection(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    reason: CancellationReason
    reservation_version: int = Field(ge=1, le=2_147_483_647)
    selection_key: str = Field(pattern=r'^[A-Za-z0-9._:-]{1,128}$')


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    reservation_version: int = Field(ge=1, le=2_147_483_647)
    reason: CancellationReason | None = None


class ReceiptReviewRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class ReviewClaim(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: int = Field(ge=1, le=2_147_483_647)


class ReviewNotice(ReviewClaim):
    notice_code: str | None = Field(pattern=r'^SIM-[A-Z0-9-]{2,32}$')


class ReviewResolution(ReviewClaim):
    outcome: Literal['needs_airline_confirmation', 'manual_followup_required']
    summary: str = Field(min_length=1, max_length=400)


class AftersalesTurn(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    turn_key: str = Field(pattern=_TURN_ID)
    target_date: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')
    flight_number: str | None = Field(default=None, pattern=r'^HAT[0-9]{3}$')
    cabin: Literal['basic_economy', 'economy', 'business'] | None = None
    reason: CancellationReason | None = None
    text: str | None = Field(default=None, min_length=1, max_length=1024)
    previous_turn_key: str | None = Field(default=None, pattern=_TURN_ID)
    search_flights: bool = False


DEMO_ACCOUNT_LABELS = {
    'traveler': '旅客',
    'operator': '管理人员',
}


class OrderSearchText(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    text: str = Field(min_length=1, max_length=1024)


class DemoIdentity(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    account: Literal['traveler', 'operator']


def chinese_app(service, tokens, controller, router=None, *, consultations=None, cancellation=False,
                manual_review=False, aftersales_agent=None, demo_identity=None):
    from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

    if manual_review and not cancellation:
        raise ValueError('manual_review_requires_cancellation_comparison')
    if aftersales_agent is not None and not manual_review:
        raise ValueError('aftersales_agent_requires_manual_review')
    if demo_identity is not None:
        port, accounts = demo_identity
        demo_tokens = {alias: secrets.token_urlsafe(32) for alias in DEMO_ACCOUNT_LABELS}
        tokens = {**tokens, **{hashlib.sha256(token.encode()).hexdigest(): accounts[alias]['actor_id']
                              for alias, token in demo_tokens.items()}}
    app = create_app(service, tokens, agent=controller)
    bearer = HTTPBearer(auto_error=False)

    if demo_identity is not None:
        local_addresses = {f'127.0.0.1:{port}', f'localhost:{port}'}

        @app.post('/demo-session', include_in_schema=False)
        def select_demo_identity(body: DemoIdentity, request: Request):
            host = request.headers.get('host')
            if (request.client is None or request.client.host != '127.0.0.1'
                    or host not in local_addresses or request.headers.get('origin') != f'http://{host}'):
                raise HTTPException(403, 'access_denied')
            return JSONResponse({'token': demo_tokens[body.account]}, headers={'Cache-Control': 'no-store'})

    def chinese_actor(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
        if credentials is not None:
            supplied = hashlib.sha256(credentials.credentials.encode()).hexdigest()
            for digest, actor_id in tokens.items():
                if secrets.compare_digest(supplied, digest):
                    return Actor(actor_id)
        raise HTTPException(401, 'authentication_required')

    if aftersales_agent is not None:
        from airline_flight_preferences import extract_route

        @app.post('/flight-search-orders')
        def flight_search_orders(body: OrderSearchText, actor: Actor = Depends(chinese_actor)):
            try:
                if service.session(actor)['role'] != 'traveler':
                    raise HTTPException(403, 'access_denied')
                route, prompt = extract_route(body.text)
                if prompt:
                    return {'items': [], 'route': {}, 'prompt': prompt}
                orders = service.list_reservations(actor)['items']
                return {'items': [
                    {k: order[k] for k in ('reservation_id', 'origin', 'destination', 'party_size')}
                    for order in orders if order.get('status') != 'cancelled'
                    and all(order[k] == v for k, v in route.items())
                ], 'route': route, 'prompt': None}
            except AirlineError as error:
                raise HTTPException(error.status_code, error.code) from None

    if consultations is not None or cancellation:
        capabilities_route = next(route for route in app.router.routes if getattr(route, 'path', None) == '/agent-capabilities')
        app.router.routes.remove(capabilities_route)

        @app.get('/agent-capabilities')
        def chinese_capabilities():
            capabilities = controller.capabilities()
            if consultations is not None:
                capabilities = {**capabilities, 'pdf_consultation': True}
                if getattr(consultations.library, 'fare_enabled', False):
                    capabilities['pdf_fare_consultation'] = True
            if cancellation:
                capabilities = {**capabilities, 'cancellation_comparison': True, 'aftersales_cases': True}
            if manual_review:
                capabilities = {**capabilities, 'manual_review': True}
            if aftersales_agent is not None:
                capabilities = {**capabilities, 'aftersales_agent': True}
                if getattr(aftersales_agent, 'flight_discovery', False) is True:
                    capabilities['flight_discovery'] = True
                if getattr(aftersales_agent, 'raw_input', False) is True:
                    capabilities['aftersales_raw_input'] = True
            return capabilities

    if consultations is not None:
        def consult(operation, actor):
            try:
                require(service.session(actor)['role'] == 'traveler', 'access_denied', 403)
                return operation(actor.user_id)
            except AirlineError as error:
                raise HTTPException(error.status_code, error.code) from None

        @app.post('/consultations')
        def ask_consultation(body: ConsultationTurn, actor: Actor = Depends(chinese_actor)):
            if not body.text.strip():
                raise HTTPException(422, 'invalid_request')
            return consult(lambda owner: consultations.ask(
                owner, body.conversation_id, body.turn_id, body.text.strip()), actor)

        @app.get('/consultations')
        def list_consultations(actor: Actor = Depends(chinese_actor)):
            return consult(consultations.list, actor)

        @app.get('/consultations/{conversation_id}')
        def read_consultation(
            conversation_id: str = PathParameter(pattern=_CONVERSATION_ID),
            actor: Actor = Depends(chinese_actor),
        ):
            return consult(lambda owner: consultations.get(owner, conversation_id), actor)

        @app.get('/consultations/{conversation_id}/documents/{source_id}/{version}', response_class=FileResponse)
        def open_consultation_document(
            conversation_id: str = PathParameter(pattern=_CONVERSATION_ID),
            source_id: str = PathParameter(pattern=_PDF_ID),
            version: str = PathParameter(pattern=_PDF_ID),
            actor: Actor = Depends(chinese_actor),
        ):
            path = consult(lambda owner: consultations.document(owner, conversation_id, source_id, version), actor)
            return FileResponse(path, media_type='application/pdf', filename=f'{source_id}.pdf',
                                content_disposition_type='inline')

    if router is not None:
        @app.post('/conversation-decisions')
        def decide_conversation(body: ConversationTurn, actor: Actor = Depends(chinese_actor)):
            if not body.text.strip() or (body.request_id is None) != (body.revision is None):
                raise HTTPException(422, 'invalid_request')
            try:
                return router.decide(actor, body.turn_key, body.reservation_id, body.text, body.request_id,
                                     body.revision, body.pending_preview)
            except AirlineError as error:
                raise HTTPException(error.status_code, error.code) from None

        @app.get('/conversation-decisions/{key}')
        def get_conversation(key: str, actor: Actor = Depends(chinese_actor)):
            try:
                return router.get(actor, key)
            except AirlineError as error:
                raise HTTPException(error.status_code, error.code) from None

    @app.get('/flight-options')
    def schedule_options(preferences: ScheduleOptionsQuery = Query(), actor: Actor = Depends(chinese_actor)):
        try:
            return service.search_schedule_options(actor, **preferences.model_dump())
        except AirlineError as error:
            raise HTTPException(error.status_code, error.code) from None

    @app.get('/reservations/{reservation_id}/flight-options')
    def flight_options(reservation_id: str, preferences: FlightOptionsQuery = Query(),
                       actor: Actor = Depends(chinese_actor)):
        try:
            return service.search_flight_options(actor, reservation_id, **preferences.model_dump())
        except AirlineError as error:
            raise HTTPException(error.status_code, error.code) from None

    @app.get('/reservations/{reservation_id}/change-preview')
    def change_preview(
        reservation_id: str,
        target_date: str | None = Query(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$'),
        flight_number: str | None = Query(default=None, pattern=r'^HAT[0-9]{3}$'),
        cabin: str | None = Query(default=None, pattern=r'^(?:basic_economy|economy|business)$'),
        request_id: str | None = Query(default=None, min_length=1, max_length=128),
        actor: Actor = Depends(chinese_actor),
    ):
        try:
            return service.preview_change(actor, reservation_id, target_date, flight_number, cabin, request_id)
        except AirlineError as error:
            raise HTTPException(error.status_code, error.code) from None

    if cancellation:
        from airline_aftersales_cases import list_aftersales_cases

        @app.get('/aftersales-cases')
        def aftersales_cases(
            after_id: str | None = Query(default=None, pattern=_CONVERSATION_ID),
            actor: Actor = Depends(chinese_actor),
        ):
            try:
                return list_aftersales_cases(service, actor, after_id)
            except AirlineError as error:
                raise HTTPException(error.status_code, error.code) from None

        @app.get('/reservations/{reservation_id}/aftersales-comparison')
        def aftersales_comparison(
            reservation_id: str,
            target_date: str | None = Query(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$'),
            flight_number: str | None = Query(default=None, pattern=r'^HAT[0-9]{3}$'),
            cabin: str | None = Query(default=None, pattern=r'^(?:basic_economy|economy|business)$'),
            reason: CancellationReason | None = None,
            actor: Actor = Depends(chinese_actor),
        ):
            try:
                return service.compare_aftersales(actor, reservation_id, target_date, flight_number, cabin, reason)
            except AirlineError as error:
                raise HTTPException(error.status_code, error.code) from None

        @app.post('/reservations/{reservation_id}/cancellation-selection')
        def cancellation_selection(
            reservation_id: str,
            body: CancellationSelection,
            actor: Actor = Depends(chinese_actor),
        ):
            try:
                return service.prepare_cancellation(actor, reservation_id, body.reason,
                                                    body.reservation_version, body.selection_key)
            except AirlineError as error:
                raise HTTPException(error.status_code, error.code) from None

    if manual_review:
        def reviewed(operation):
            try:
                return operation()
            except AirlineError as error:
                raise HTTPException(error.status_code, error.code) from None

        @app.post('/quotes/{quote_id}/receipt-review')
        def receipt_review(
            _body: ReceiptReviewRequest,
            quote_id: str = PathParameter(pattern=_CONVERSATION_ID),
            actor: Actor = Depends(chinese_actor),
        ):
            return reviewed(lambda: service.request_receipt_review(actor, quote_id))

        @app.post('/reservations/{reservation_id}/review-tasks')
        def create_review_task(reservation_id: str, body: ReviewRequest, actor: Actor = Depends(chinese_actor)):
            return reviewed(lambda: service.create_review_task(
                actor, reservation_id, body.reservation_version, body.reason))

        @app.get('/review-tasks')
        def review_tasks(
            after_id: str | None = Query(default=None, pattern=_CONVERSATION_ID),
            actor: Actor = Depends(chinese_actor),
        ):
            return reviewed(lambda: service.list_review_tasks(actor, after_id))

        @app.get('/review-tasks/{task_id}')
        def review_task(task_id: str = PathParameter(pattern=_CONVERSATION_ID), actor: Actor = Depends(chinese_actor)):
            return reviewed(lambda: service.get_review_task(actor, task_id))

        @app.post('/review-tasks/{task_id}/claim')
        def claim_review_task(
            body: ReviewClaim,
            task_id: str = PathParameter(pattern=_CONVERSATION_ID),
            actor: Actor = Depends(chinese_actor),
        ):
            return reviewed(lambda: service.claim_review_task(actor, task_id, body.version))

        @app.post('/review-tasks/{task_id}/request-notice')
        def request_notice(body: ReviewClaim, task_id: str = PathParameter(pattern=_CONVERSATION_ID),
                           actor: Actor = Depends(chinese_actor)):
            return reviewed(lambda: service.request_notice(actor, task_id, body.version))

        @app.post('/review-tasks/{task_id}/supply-notice')
        def supply_notice(body: ReviewNotice, task_id: str = PathParameter(pattern=_CONVERSATION_ID),
                          actor: Actor = Depends(chinese_actor)):
            return reviewed(lambda: service.supply_notice(actor, task_id, body.version, body.notice_code))

        @app.post('/review-tasks/{task_id}/resolve')
        def resolve_review_task(
            body: ReviewResolution,
            task_id: str = PathParameter(pattern=_CONVERSATION_ID),
            actor: Actor = Depends(chinese_actor),
        ):
            return reviewed(lambda: service.resolve_review_task(actor, task_id, body.version, body.outcome, body.summary))

    if aftersales_agent is not None:
        @app.post('/flight-search-runs')
        def start_schedule_run(body: AftersalesTurn, actor: Actor = Depends(chinese_actor)):
            if (not body.text or not body.search_flights or
                    body.model_fields_set - {'text', 'turn_key', 'previous_turn_key', 'search_flights'} or
                    getattr(aftersales_agent, 'flight_discovery', False) is not True):
                raise HTTPException(422, 'invalid_request')
            return reviewed(lambda: aftersales_agent.start_raw(
                actor, None, body.turn_key, body.text, body.previous_turn_key, search_flights=True))

        @app.post('/reservations/{reservation_id}/aftersales-runs')
        def start_aftersales_run(reservation_id: str, body: AftersalesTurn, actor: Actor = Depends(chinese_actor)):
            structured = {'target_date', 'flight_number', 'cabin', 'reason'}
            if body.search_flights:
                if (not body.text or structured & body.model_fields_set
                        or getattr(aftersales_agent, 'flight_discovery', False) is not True):
                    raise HTTPException(422, 'invalid_request')
                return reviewed(lambda: aftersales_agent.start_raw(
                    actor, reservation_id, body.turn_key, body.text, body.previous_turn_key, search_flights=True))
            if body.text is not None:
                if getattr(aftersales_agent, 'raw_input', False) is not True:
                    raise HTTPException(422, 'aftersales_raw_input_unavailable')
                if structured & body.model_fields_set:
                    raise HTTPException(422, 'invalid_request')
                return reviewed(lambda: aftersales_agent.start_raw(
                    actor, reservation_id, body.turn_key, body.text, body.previous_turn_key))
            if body.previous_turn_key is not None or 'text' in body.model_fields_set:
                raise HTTPException(422, 'invalid_request')
            fields = body.model_dump(include=structured)
            return reviewed(lambda: aftersales_agent.start(actor, reservation_id, body.turn_key, fields))

        @app.get('/aftersales-runs/{run_id}')
        def get_aftersales_run(run_id: str = PathParameter(pattern=_TURN_ID), actor: Actor = Depends(chinese_actor)):
            return reviewed(lambda: aftersales_agent.get(actor, run_id))

    # Use the shared business page, adding only this instance's presentation
    # script. All API handlers, their middleware and the original bundle stay shared.
    root_route = next(route for route in app.router.routes if getattr(route, 'path', None) == '/')
    app.router.routes.remove(root_route)
    page = (ROOT / 'web/airline/index.html').read_text(encoding='utf-8')
    anchor = '<script src="/assets/app.js" defer></script>'
    if page.count(anchor) != 1:
        raise SetupError('airline_page_entry_changed')
    page = page.replace(anchor, anchor + '\n  <link rel="stylesheet" href="/assets/chat.css">\n'
                        '  <script src="/assets/chinese.js" defer></script>\n'
                        '  <script src="/assets/offer-order.js" defer></script>\n'
                        '  <script src="/assets/flight-offers.js" defer></script>\n'
                        '  <script src="/assets/chat.js" defer></script>', 1)
    if demo_identity is not None:
        start = page.index('<section class="panel auth-panel"')
        end = page.index('</section>', start) + len('</section>')
        options = ''.join(f'<option value="{alias}">{label}</option>'
                          for alias, label in DEMO_ACCOUNT_LABELS.items())
        page = page[:start] + (
            '<section class="panel auth-panel" aria-labelledby="identity-title">'
            '<h2 id="identity-title">演示身份</h2>'
            '<fieldset id="authControls"><select id="demoAccount" aria-labelledby="identity-title">'
            f'<option value="" disabled>请选择身份</option>{options}</select></fieldset>'
            '<p id="identity" class="muted">正在连接演示身份。</p></section>'
        ) + page[end:]

    @app.get('/', include_in_schema=False)
    def index():
        return HTMLResponse(page)

    @app.get('/assets/chinese.js', include_in_schema=False)
    def chinese_javascript():
        return FileResponse(ROOT / 'web/airline-chinese/chinese.js', media_type='text/javascript')

    @app.get('/assets/offer-order.js', include_in_schema=False)
    def order_offer_javascript():
        return FileResponse(ROOT / 'web/airline-chinese/offer-order.js', media_type='text/javascript')

    @app.get('/assets/flight-offers.js', include_in_schema=False)
    def flight_offers_javascript():
        return FileResponse(ROOT / 'web/airline-chinese/flight-offers.js', media_type='text/javascript')

    @app.get('/assets/chat.js', include_in_schema=False)
    def chat_javascript():
        return FileResponse(ROOT / 'web/airline-chinese/chat.js', media_type='text/javascript')

    @app.get('/assets/chat.css', include_in_schema=False)
    def chat_stylesheet():
        return FileResponse(ROOT / 'web/airline-chinese/chat.css', media_type='text/css')

    return app


def main():
    parser = SafeParser(description=__doc__)
    parser.add_argument('--state', required=True)
    start = parser.add_mutually_exclusive_group(required=True)
    start.add_argument('--init', action='store_true')
    start.add_argument('--port', type=int)
    parser.add_argument('--live-model', action='store_true')
    parser.add_argument('--pdf-consultation', action='store_true')
    parser.add_argument('--cancellation-comparison', action='store_true')
    parser.add_argument('--manual-review', action='store_true')
    parser.add_argument('--aftersales-agent', action='store_true')
    parser.add_argument('--max-attempts', type=int)
    parser.add_argument('--max-cost-microusd', type=int)
    parser.add_argument('--key-file', type=Path)
    args = parser.parse_args()
    descriptor = listener = controller = None
    try:
        target = state_path(args.state, create_runtime=args.init, must_exist=not args.init)
        if not target.name.startswith('airline-zh-') or target.name.startswith(LIVE_PREFIX) != args.live_model:
            raise SetupError('chinese_demo_state_prefix_required')
        if args.cancellation_comparison and args.live_model:
            raise SetupError('cancellation_comparison_requires_local_fixture')
        if args.manual_review and not args.cancellation_comparison:
            raise SetupError('manual_review_requires_cancellation_comparison')
        if args.aftersales_agent and not args.manual_review:
            raise SetupError('aftersales_agent_requires_manual_review')
        if args.live_model:
            if args.init and (args.max_attempts is None or args.max_cost_microusd is None or args.key_file):
                raise SetupError('live_init_requires_explicit_budget')
            if not args.init and (args.max_attempts is not None or args.max_cost_microusd is not None):
                raise SetupError('live_budget_bound_at_init')
        elif args.key_file or args.max_attempts is not None or args.max_cost_microusd is not None:
            raise SetupError('live_options_require_live_mode')
        index = CandidatePolicyIndex.load(profile=PROFILE)

        def marker(state, config=None):
            record = {
                'mode': 'chinese-deepseek' if args.live_model else MODE,
                'workspace': state.workspace, 'instance_id': state.metadata['instance_id'],
                'agent_database': AGENT_DB, 'policy_pipeline': index.pipeline_identity(),
            }
            if config is not None:
                record['provider_config'] = config
            if args.pdf_consultation:
                record['pdf_consultation'] = {'history': PDF_HISTORY_DB, 'corpus': PDF_CORPUS}
            if args.cancellation_comparison:
                record['cancellation_comparison'] = True
            if args.manual_review:
                record['manual_review'] = True
            if args.aftersales_agent:
                record['aftersales_agent'] = True
            return record

        if args.init:
            config = None
            if args.live_model:
                from airline_chinese_live import ConversationRouter
                if not (1 <= args.max_attempts <= 1_000_000 and 1 <= args.max_cost_microusd <= 9_000_000_000_000_000):
                    raise SetupError('invalid_live_budget')
                config = {'max_attempts': args.max_attempts, 'max_cost_microusd': args.max_cost_microusd}
            state = initialize_state(target)
            if args.manual_review:
                repository = SQLiteRepository(target / 'airline.sqlite3')
                repository.initialize()
                initialize_review_tasks(repository, state.workspace)
                if args.aftersales_agent:
                    from support_workbench.airline.aftersales_run_store import initialize_aftersales_runs

                    initialize_aftersales_runs(repository, state.workspace)
            AgentStore(target / AGENT_DB)
            if args.pdf_consultation:
                ConsultationHistory.initialize(target / PDF_HISTORY_DB)
            if config is not None:
                ProviderBudgetStore(target / PROVIDER_DB, workspace=state.workspace, **config)
                ConversationRouter.prepare(target / TURN_DB)
            _private_write(target / MARKER, json.dumps(marker(state, config), sort_keys=True).encode())
            print(json.dumps({'status': 'initialized', 'state': str(target), 'model_provider_calls': 0}))
            return 0

        validate_port(args.port)
        state = load_state(target)
        saved = json.loads(_private_bytes(target / MARKER))
        config = saved.get('provider_config') if args.live_model else None
        if saved != marker(state, config) or (args.live_model and not config):
            raise SetupError('chinese_state_marker_mismatch')
        if not _private_bytes(target / AGENT_DB).startswith(b'SQLite format 3\x00'):
            raise SetupError('agent_database_missing_or_invalid')
        descriptor = api_lock(state)
        listener = bind_listener(args.port)
        repo = SQLiteRepository(target / 'airline.sqlite3')
        repo.initialize()
        if args.manual_review:
            with repo.transaction(state.workspace) as tx:
                ReviewTaskStore(tx).list(limit=1)
                if args.aftersales_agent:
                    from support_workbench.airline.aftersales_run_store import AftersalesRunStore

                    AftersalesRunStore(tx).check()
        store = ChineseAgentStore(target / AGENT_DB)
        store.recover(state.workspace)
        source, _, _, _ = validate_sources()
        booking_end = max(day for flight in source['flights'].values() for day in flight['dates'])
        service_class = ChineseBusinessService
        if args.cancellation_comparison:
            from airline_aftersales import ChineseAftersalesService

            service_class = ChineseAftersalesService
        service = service_class(repo, state.workspace, booking_end)
        router = None
        if args.live_model:
            from airline_chinese_live import ChineseLiveController, ConversationRouter
            from support_workbench.airline.deepseek_provider import DeepSeekAdapter
            if not _private_bytes(target / TURN_DB).startswith(b'SQLite format 3\x00'):
                raise SetupError('conversation_ledger_unavailable')
            ProviderBudgetStore.check(target / PROVIDER_DB, workspace=state.workspace, **config)
            key = read_provider_key(state, args.key_file)
            budget = ProviderBudgetStore(target / PROVIDER_DB, workspace=state.workspace, **config)
            def adapter_factory():
                return DeepSeekAdapter(key, protocol='single_action_json')
            controller = ChineseLiveController(service, store, budget, policy_index=index, live_enabled=True,
                                               adapter_factory=adapter_factory, action_protocol='single_action_json')
            router = ConversationRouter(target / TURN_DB, service, controller, adapter_factory)
        else:
            controller = ChineseBusinessController(service, store, index)
        consultations = None
        if args.pdf_consultation:
            from support_workbench.airline.pdf_consultation import PdfConsultationLibrary

            if not _private_bytes(target / PDF_HISTORY_DB).startswith(b'SQLite format 3\x00'):
                raise SetupError('pdf_consultation_history_unavailable')
            consultations = ConsultationHistory(target / PDF_HISTORY_DB,
                                                 PdfConsultationLibrary(target / PDF_CORPUS))
        aftersales_agent = None
        if args.aftersales_agent:
            from airline_aftersales_agent import AftersalesAgent

            aftersales_agent = AftersalesAgent(service)
        app = chinese_app(service, state.token_hashes, controller, router, consultations=consultations,
                          cancellation=args.cancellation_comparison, manual_review=args.manual_review,
                          aftersales_agent=aftersales_agent)
        import uvicorn
        print(json.dumps({'status': 'starting', 'mode': saved['mode'], 'url': f'http://127.0.0.1:{args.port}',
                          'state': str(target), 'model_provider_calls': 0}), flush=True)
        uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=args.port,
                                     access_log=False, log_level='warning')).run(sockets=[listener])
        return 0
    except SetupError as error:
        parser.exit(2, 'chinese airline demo setup failed: ' + str(error) + '\n')
    except (OSError, ValueError, ProviderBudgetError, StorageError):
        parser.exit(2, 'chinese airline runtime or budget state unavailable\n')
    finally:
        if controller is not None:
            controller.close(wait=True)
        if listener is not None:
            listener.close()
        if descriptor is not None:
            os.close(descriptor)


if __name__ == '__main__':
    raise SystemExit(main())
