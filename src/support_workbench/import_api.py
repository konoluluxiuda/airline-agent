"""Optional bounded upload/status/original-download routes; no inline parsing."""
import base64
import binascii
import asyncio
import threading

from fastapi import Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from .guard import Rejected
from .knowledge import AccessDenied, EvidenceUnavailable, Principal


class Upload(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    filename: str = Field(min_length=1, max_length=200)
    source_key: str = Field(min_length=1, max_length=200)
    version: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=300)
    idempotency_key: str = Field(min_length=1, max_length=128)
    content_base64: str = Field(min_length=1, max_length=341336)


class Withdrawal(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    generation: int = Field(ge=1)


def checked(fn):
    try:
        return fn()
    except AccessDenied:
        raise HTTPException(403, 'access_denied') from None
    except EvidenceUnavailable:
        raise HTTPException(404, 'import_unavailable') from None
    except (ValueError, ValidationError, binascii.Error):
        raise HTTPException(422, 'invalid_import') from None
    except Rejected as error:
        reason = str(error)
        status = 503 if reason.startswith(('storage_', 'object_')) else 429 if reason in {'import_queue_full', 'import_storage_quota', 'import_history_limit'} else 409
        raise HTTPException(status, reason) from None


async def bounded_json(request, model, limit):
    content = bytearray()
    try:
        async with asyncio.timeout(10):
            async for chunk in request.stream():
                if len(content) + len(chunk) > limit:
                    raise HTTPException(413, 'upload_too_large')
                content.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, 'upload_timeout') from None
    return checked(lambda: model.model_validate_json(bytes(content)))


def register(app, imports, principal):
    upload_slots = threading.BoundedSemaphore(2)

    def editor(user):
        with imports.knowledge.connection() as db:
            imports.knowledge._member(db, user, write=True)

    @app.post('/imports', status_code=202)
    async def submit(request: Request, user: Principal = Depends(principal)):
        if not upload_slots.acquire(blocking=False):
            raise HTTPException(429, 'upload_busy')
        try:
            await run_in_threadpool(checked, lambda: editor(user))
            body = await bounded_json(request, Upload, 350000)
            fields = body.model_dump(exclude={'content_base64'})
            data = checked(lambda: base64.b64decode(body.content_base64, validate=True))
            return await run_in_threadpool(checked, lambda: imports.submit(user, content=data, **fields))
        finally:
            upload_slots.release()

    @app.get('/imports')
    def listing(before: str | None = None, source_job: str | None = None, user: Principal = Depends(principal)):
        if any(value is not None and len(value) > 64 for value in (before, source_job)):
            raise HTTPException(422, 'invalid_import_cursor')
        return checked(lambda: imports.list(user, before=before, source_job=source_job))

    @app.get('/imports/{job_id}')
    def get(job_id: str, user: Principal = Depends(principal)):
        return checked(lambda: imports.get(user, job_id))

    @app.post('/imports/{job_id}/cancel')
    def cancel(job_id: str, user: Principal = Depends(principal)):
        return checked(lambda: imports.cancel(user, job_id))

    @app.post('/imports/{job_id}/withdraw')
    async def withdraw(job_id: str, request: Request, user: Principal = Depends(principal)):
        body = await bounded_json(request, Withdrawal, 256)
        return await run_in_threadpool(checked, lambda: imports.withdraw(user, job_id, body.generation))

    @app.get('/imports/{job_id}/original')
    def original(job_id: str, user: Principal = Depends(principal)):
        raw = checked(lambda: imports.download(user, job_id))
        return Response(raw, media_type='application/octet-stream', headers={
            'Cache-Control': 'no-store', 'Content-Disposition': 'attachment; filename="source.txt"',
            'X-Content-Type-Options': 'nosniff', 'Content-Security-Policy': "default-src 'none'"})
