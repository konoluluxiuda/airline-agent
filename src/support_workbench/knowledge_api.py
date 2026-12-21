"""Small local HTTP access boundary; not an Onyx auth integration or public app."""
import hashlib
import secrets
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from .knowledge import AccessDenied, EvidenceUnavailable, Principal


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    query: str = Field(min_length=1, max_length=2048)
    version: str = Field(min_length=1, max_length=64)


def create_app(store, token_hashes, *, imports=None):
    """Server config maps SHA256(token) to user_id, never client-selected roles."""
    app = FastAPI(title='Support Workbench local retrieval slice')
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
            # Same response for unknown, other workspace, old version, withdrawn.
            raise HTTPException(404, 'evidence_unavailable') from None
        except ValueError:
            raise HTTPException(422, 'invalid_request') from None

    @app.post('/search')
    def search(body: SearchRequest, user: Principal = Depends(principal)):
        return checked(lambda: store.search(user, query=body.query, version=body.version))

    @app.get('/evidence/{evidence_id}')
    def read(evidence_id: str, version: str, user: Principal = Depends(principal)):
        return checked(lambda: store.read(user, evidence_id=evidence_id, version=version))

    @app.get('/evidence/{evidence_id}/download', response_class=PlainTextResponse)
    def download(evidence_id: str, version: str, user: Principal = Depends(principal)):
        record = checked(lambda: store.read(user, evidence_id=evidence_id, version=version, full=True))
        return PlainTextResponse(record['text'], headers={'Cache-Control': 'no-store',
            'Content-Disposition': 'attachment; filename="evidence.txt"',
            'X-Content-Type-Options': 'nosniff'})

    if imports is not None:
        if imports.database is not getattr(store, 'database', None):
            raise ValueError('shared_import_database_required')
        from .import_api import register
        register(app, imports, principal)

    @app.middleware('http')
    async def no_store(request, call_next):
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        return response

    return app
