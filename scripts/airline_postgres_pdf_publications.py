"""Review and publish registered PDF candidates on the local PostgreSQL API."""

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Literal

from fastapi import Depends, HTTPException, Path as PathParameter
from fastapi.responses import Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from airline_postgres_pdf_jobs import CANDIDATES_DIRECTORY, SOURCE_ID, SOURCE_PDF_SHA256, SOURCE_VERSION, PdfImportJobs
from support_workbench.airline import pdf_consultation as pdf
from support_workbench.airline.agent_store import AgentStoreError
from support_workbench.airline.bootstrap import SetupError
from support_workbench.airline.contracts import AirlineError
from support_workbench.airline.service import guarded, require
from support_workbench.airline_postgres_state import _private_write


_REVIEW = "pdf_candidate_reviewed"
_PUBLISHED = "pdf_candidate_published"
_DIGEST = r"^[a-f0-9]{64}$"
_VERSION = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$"
_JOB = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$"
_RUN = re.compile(r"[a-f0-9]{32}\Z")


class PublishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    manifest_sha256: str = Field(pattern=_DIGEST)


class ReviewRequest(PublishRequest):
    decision: Literal["approved", "rejected"]
    note: str = Field(min_length=1, max_length=300)
    expected_active_version: str = Field(pattern=_VERSION)


def _sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class PdfPublications:
    """Keep committed publication decisions in the existing business audit log."""

    def __init__(self, state):
        self.state = state
        self.jobs = PdfImportJobs(state)
        self.directory = self.jobs.corpus
        self.base_sha = state.metadata["pdf_corpus_sha256"]
        self.base = pdf._load_catalog(self.directory)
        require(self.base_sha == pdf._sha(pdf._read(self.directory / "catalog.json", pdf._MANIFEST_LIMIT)),
                "pdf_catalog_binding_changed", 503)
        self._cached_catalog = self.base
        self._library = state.consultation_library
        self._cache_lock = Lock()

    @property
    def fare_enabled(self):
        return self.state.consultation_library.fare_enabled

    @staticmethod
    def _operator(tx, actor):
        user = tx.member(actor)
        require(user is not None and user["active"] and user["role"] == "operator", "access_denied", 403)

    @staticmethod
    def _audit_record(tx, event, job):
        rows = tx._execute("""SELECT data_json FROM airline_audit
            WHERE workspace=? AND event=? AND data_json::jsonb ->> 'job_key'=? LIMIT 2""",
                           (tx.workspace, event, job)).fetchall()
        require(len(rows) <= 1, "pdf_publication_history_invalid", 503)
        return json.loads(rows[0]["data_json"]) if rows else None

    def _catalog(self, tx):
        rows = tx._execute("""SELECT data_json FROM airline_audit
            WHERE workspace=? AND event=? LIMIT ?""",
                           (tx.workspace, _PUBLISHED, pdf._MAX_DOCUMENTS + 1)).fetchall()
        releases = [json.loads(row["data_json"]) for row in rows]
        catalog = deepcopy(self.base)
        size = sum(map(len, catalog["versions"].values()))
        require(not releases or SOURCE_ID in catalog["versions"], "pdf_publication_history_invalid", 503)
        require(size + len(releases) <= pdf._MAX_DOCUMENTS and all(
            isinstance(release, dict) and type(release.get("generation")) is int for release in releases),
            "pdf_publication_history_invalid", 503)
        versions = catalog["versions"].get(SOURCE_ID, {})
        for generation, release in enumerate(sorted(releases, key=lambda value: value["generation"]), 1):
            version = release.get("version")
            checksum = release.get("manifest_sha256")
            run_id = release.get("run_id")
            require(release["generation"] == generation and release.get("base_catalog_sha256") == self.base_sha
                    and release.get("source_id") == SOURCE_ID
                    and release.get("previous_version") == catalog["active"].get(SOURCE_ID)
                    and isinstance(run_id, str) and _RUN.fullmatch(run_id)
                    and version == SOURCE_VERSION + "-r-" + run_id and version not in versions and pdf._digest(checksum),
                    "pdf_publication_history_invalid", 503)
            versions[version] = checksum
            catalog["active"][SOURCE_ID] = version
        return len(releases), catalog

    def _snapshot(self):
        with self.state.repository.transaction(self.state.workspace) as tx:
            return self._catalog(tx)

    @guarded
    def catalog(self, actor):
        with self.state.repository.transaction(self.state.workspace) as tx:
            self._operator(tx, actor)
            generation, catalog = self._catalog(tx)
            return {"generation": generation, "active": catalog["active"]}

    @guarded
    def search(self, query, **options):
        _, catalog = self._snapshot()
        with self._cache_lock:
            if catalog == self._cached_catalog:
                library = self._library
            else:
                try:
                    library = pdf.PdfConsultationLibrary(self.directory, catalog=catalog)
                except (OSError, pdf.PdfConsultationError):
                    raise AirlineError("pdf_publication_unavailable", 503) from None
                self._cached_catalog, self._library = catalog, library
        return library.search(query, **options)

    @guarded
    def document(self, source_id, version):
        _, catalog = self._snapshot()
        checksum = catalog["versions"].get(source_id, {}).get(version)
        if checksum is None:
            raise LookupError("pdf_document_unavailable")
        try:
            document = pdf._load_document(self.directory, source_id, version, checksum)
        except (OSError, pdf.PdfConsultationError, RuntimeError):
            raise LookupError("pdf_document_unavailable") from None
        return document.directory / "original.pdf"

    def _job(self, actor, job_key):
        with self.state.repository.transaction(self.state.workspace) as tx:
            self._operator(tx, actor)
        try:
            return self.jobs.status(job_key)
        except AgentStoreError:
            raise AirlineError("pdf_queue_unavailable", 503) from None

    @staticmethod
    def _context(tx, job):
        key = job["job_key"]
        return {name: job[name] for name in ("job_key", "run_id", "state", "result")} | {
            "review": PdfPublications._audit_record(tx, _REVIEW, key),
            "publication": PdfPublications._audit_record(tx, _PUBLISHED, key),
        }

    @guarded
    def status(self, actor, job_key):
        job = self._job(actor, job_key)
        with self.state.repository.transaction(self.state.workspace) as tx:
            self._operator(tx, actor)
            return self._context(tx, job)

    def _artifacts(self, job, checksum):
        result = job["result"] or {}
        require(isinstance(job["run_id"], str) and _RUN.fullmatch(job["run_id"]),
                "pdf_candidate_identity_invalid", 503)
        candidate = self.state.path / CANDIDATES_DIRECTORY / job["run_id"] / "corpus"
        require(job["state"] == "completed" and job["queue"]["state"] == "finished"
                and job["parse_dispatches"] == 1 and result.get("state") == "candidate_ready",
                "pdf_candidate_not_ready")
        require(result.get("source_id") == SOURCE_ID and result.get("version") == SOURCE_VERSION
                and result.get("manifest_sha256") == checksum
                and result.get("pdf_sha256") == SOURCE_PDF_SHA256
                and result.get("candidate") == str(candidate.relative_to(self.state.path)),
                "pdf_candidate_digest_mismatch")
        try:
            document = pdf._load_document(candidate, SOURCE_ID, SOURCE_VERSION, checksum)
            body = pdf._read(document.directory / "manifest.json", pdf._MANIFEST_LIMIT)
            original = pdf._read(document.directory / "original.pdf", pdf._PDF_LIMIT)
            middle = pdf._read(document.directory / "middle.json", pdf._RESULT_LIMIT)
            require(pdf._sha(body) == checksum and pdf._sha(original) == result["pdf_sha256"]
                    and pdf._sha(middle) == result["middle_sha256"], "pdf_candidate_digest_mismatch")
            return json.loads(body), original, middle, document
        except (OSError, pdf.PdfConsultationError):
            raise AirlineError("pdf_candidate_unavailable", 409) from None

    @guarded
    def material(self, actor, job_key):
        job = self._job(actor, job_key)
        checksum = (job["result"] or {}).get("manifest_sha256")
        manifest, original, _, document = self._artifacts(job, checksum)
        with self.state.repository.transaction(self.state.workspace) as tx:
            self._operator(tx, actor)
        packet = {
            "manifest_sha256": checksum,
            "manifest": manifest,
            "articles": [{"number": number, "blocks": [
                {"page": block.page, "block_id": block.block_id, "text": block.text} for block in blocks
            ]} for number, blocks in document.clauses.items()],
        }
        return packet, original

    @guarded
    def review(self, actor, job_key, request):
        job = self._job(actor, job_key)
        note = request.note.strip()
        require(bool(note) and all(character.isprintable() for character in note), "invalid_review_note", 422)
        self._artifacts(job, request.manifest_sha256)
        binding = {"job_key": job_key, "run_id": job["run_id"],
                   "manifest_sha256": request.manifest_sha256, "decision": request.decision,
                   "note": note, "expected_active_version": request.expected_active_version}
        with self.state.repository.transaction(self.state.workspace, write=True) as tx:
            self._operator(tx, actor)
            context = self._context(tx, job)
            review = context["review"]
            if review is not None:
                require(all(review.get(key) == value for key, value in binding.items()), "pdf_review_locked")
                return context
            _, catalog = self._catalog(tx)
            require(catalog["active"].get(SOURCE_ID) == request.expected_active_version, "pdf_active_version_changed")
            reviewed = {**binding, "reviewed_by": actor}
            tx.audit(_REVIEW, reviewed)
            return {**context, "review": reviewed}

    @staticmethod
    def _approved(context, checksum):
        review = context["review"]
        require(review is not None and review.get("decision") == "approved"
                and review.get("manifest_sha256") == checksum and review.get("run_id") == context["run_id"],
                "pdf_candidate_approval_required")
        return review

    @guarded
    def publish(self, actor, job_key, checksum):
        job = self._job(actor, job_key)
        with self.state.repository.transaction(self.state.workspace) as tx:
            self._operator(tx, actor)
            context = self._context(tx, job)
            self._approved(context, checksum)
            if context["publication"] is not None:
                return context
        manifest, original, middle, _ = self._artifacts(job, checksum)
        version = SOURCE_VERSION + "-r-" + job["run_id"]
        try:
            source = pdf._directory(self.directory / SOURCE_ID)
            with TemporaryDirectory(dir=source, prefix=".release-") as temporary:
                stage = Path(temporary)
                body = pdf._json_bytes({**manifest, "version": version})
                for name, data in (("manifest.json", body), ("original.pdf", original), ("middle.json", middle)):
                    _private_write(stage / name, data)
                _sync_directory(stage)
                return self._commit(actor, job, checksum, version, pdf._sha(body), stage, source)
        except (OSError, SetupError, pdf.PdfConsultationError):
            raise AirlineError("pdf_publication_unavailable", 503) from None

    def _commit(self, actor, job, checksum, version, manifest_sha, stage, source):
        with self.state.repository.transaction(self.state.workspace, write=True) as tx:
            self._operator(tx, actor)
            context = self._context(tx, job)
            review = self._approved(context, checksum)
            if context["publication"] is not None:
                return context
            generation, catalog = self._catalog(tx)
            active = catalog["active"].get(SOURCE_ID)
            require(active == review["expected_active_version"], "pdf_active_version_changed")
            require(sum(map(len, catalog["versions"].values())) < pdf._MAX_DOCUMENTS, "pdf_catalog_full")
            destination = source / version
            if os.path.lexists(destination):
                pdf._load_document(self.directory, SOURCE_ID, version, manifest_sha)
            else:
                stage.rename(destination)
            _sync_directory(source)
            # An interruption before commit leaves an unreferenced, verified
            # version directory. The same approved request can finish it.
            publication = {
                "job_key": job["job_key"], "run_id": job["run_id"], "generation": generation + 1,
                "base_catalog_sha256": self.base_sha, "source_id": SOURCE_ID, "version": version,
                "previous_version": active, "manifest_sha256": manifest_sha,
                "candidate_manifest_sha256": checksum, "published_by": actor,
            }
            tx.audit(_PUBLISHED, publication)
            return {**context, "publication": publication}


def install_publication_routes(app, publications):
    bearer = HTTPBearer(auto_error=False)

    def actor(token: HTTPAuthorizationCredentials | None = Depends(bearer)):
        if token is not None:
            digest = hashlib.sha256(token.credentials.encode()).hexdigest()
            for expected, user in publications.state.token_hashes.items():
                if secrets.compare_digest(expected, digest):
                    return user
        raise HTTPException(401, "authentication_required")

    def checked(call, *args):
        try:
            return call(*args)
        except AirlineError as error:
            raise HTTPException(error.status_code, error.code) from None

    @app.get("/pdf-catalog")
    def catalog(user: str = Depends(actor)):
        return checked(publications.catalog, user)

    @app.get("/pdf-candidates/{job_key}")
    def status(job_key: str = PathParameter(pattern=_JOB), user: str = Depends(actor)):
        return checked(publications.status, user, job_key)

    @app.get("/pdf-candidates/{job_key}/preview")
    def preview(job_key: str = PathParameter(pattern=_JOB), user: str = Depends(actor)):
        packet, _ = checked(publications.material, user, job_key)
        return packet

    @app.get("/pdf-candidates/{job_key}/original")
    def original(job_key: str = PathParameter(pattern=_JOB), user: str = Depends(actor)):
        _, content = checked(publications.material, user, job_key)
        return Response(content, media_type="application/pdf", headers={"Cache-Control": "no-store"})

    @app.post("/pdf-candidates/{job_key}/review")
    def review(body: ReviewRequest, job_key: str = PathParameter(pattern=_JOB), user: str = Depends(actor)):
        return checked(publications.review, user, job_key, body)

    @app.post("/pdf-candidates/{job_key}/publish")
    def publish(body: PublishRequest, job_key: str = PathParameter(pattern=_JOB), user: str = Depends(actor)):
        return checked(publications.publish, user, job_key, body.manifest_sha256)
