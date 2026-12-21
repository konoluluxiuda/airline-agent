#!/usr/bin/env python3
"""Queue one registered local PDF source for candidate parsing and verification."""

from argparse import ArgumentParser
from contextlib import contextmanager
from contextvars import ContextVar
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from support_workbench.airline import pdf_consultation as pdf
from support_workbench.airline.agent_store import AgentStoreError
from support_workbench.airline.bootstrap import SetupError
from support_workbench.airline.contracts import AirlineError
from support_workbench.airline.postgres_pdf_corpus import CORPUS_DIRECTORY
from support_workbench.airline.repository import StorageError
from support_workbench.airline.service import guarded, require
from support_workbench.airline_postgres import PostgresQueueStore
from support_workbench.airline_postgres_state import _open_directory_chain, _private_bytes, _private_write, load_state
from support_workbench.airline_queue_runtime import run_once


SOURCE_ID = "caac-passenger-service"
SOURCE_VERSION = "2021-03"
SOURCE_PDF_SHA256 = "e0fa323de85f0dcb8b7d4d536783a197952d3bd97f9f0879a2437d207c36bd4f"
CANDIDATES_DIRECTORY = "pdf-import-candidates"
_INPUT_EVENT = "pdf_import_input"
_MODES = {True: "registered_middle_json", False: "local_parse"}
_LEASE_ERRORS = {"lease_lost", "run_not_active", "stale_revision"}
_JOB_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")
_RUN_KEY = re.compile(r"[a-f0-9]{32}")


class PdfImportQueueStore(PostgresQueueStore):
    """Persist the immutable input in the same transaction as the queue row."""

    _pending_input = ContextVar("pdf_import_pending_input")

    def enqueue(self, workspace, actor_id, job_key, inputs):
        token = self._pending_input.set(inputs)
        try:
            return super().start(workspace, actor_id, job_key, 1, job_key)
        finally:
            self._pending_input.reset(token)

    def _event(self, raw, run, event, at, data):
        super()._event(raw, run, event, at, data)
        if event == "run_started":
            super()._event(raw, run, _INPUT_EVENT, at, self._pending_input.get())


class PdfImportJobs:
    """Use the existing queue worker with its own parser-only job workspace."""

    def __init__(self, state, *, mineru=None, parse=None):
        require(state.consultation_library is not None, "pdf_consultation_required", 409)
        self.state = state
        self.service = SimpleNamespace(workspace=state.workspace + "-pdf-import")
        self.store = PdfImportQueueStore(state.config["dsn"], state.config["queue_schema"])
        self.mineru = mineru
        self._parse = parse
        self.actor_id = state.metadata["accounts"]["operator"]["actor_id"]
        self.corpus = state.path / CORPUS_DIRECTORY
        self._worker_slot = threading.BoundedSemaphore(1)
        self._lock, self._closed = threading.Lock(), False
        self._slot = ContextVar("pdf_import_parser_slot")

    def _operator(self, actor_id):
        require(actor_id == self.actor_id, "access_denied", 403)
        with self.state.repository.transaction(self.state.workspace) as tx:
            member = tx.member(actor_id)
            require(member is not None and member["active"] and member["role"] == "operator",
                    "access_denied", 403)

    @staticmethod
    def _validate_job_key(job_key):
        require(isinstance(job_key, str) and _JOB_KEY.fullmatch(job_key), "invalid_pdf_job_key", 422)

    def _inputs(self, mode):
        catalog_body = _private_bytes(self.corpus / "catalog.json", maximum=pdf._MANIFEST_LIMIT)
        catalog_sha = pdf._sha(catalog_body)
        require(catalog_sha == self.state.metadata["pdf_corpus_sha256"], "pdf_import_catalog_changed", 409)
        catalog = pdf._load_catalog(self.corpus)
        manifest_sha = catalog["versions"].get(SOURCE_ID, {}).get(SOURCE_VERSION)
        require(pdf._digest(manifest_sha), "pdf_import_registered_source_unavailable", 409)
        document = pdf._load_document(self.corpus, SOURCE_ID, SOURCE_VERSION, manifest_sha)
        require(document.pdf_sha256 == SOURCE_PDF_SHA256, "pdf_import_registered_source_changed", 409)
        return {"mode": mode, "source_id": SOURCE_ID, "version": SOURCE_VERSION,
                "pdf_sha256": document.pdf_sha256, "manifest_sha256": manifest_sha,
                "catalog_sha256": catalog_sha}

    @staticmethod
    def _saved_inputs(run):
        inputs = [event["data"] for event in run["events"] if event["event"] == _INPUT_EVENT]
        require(len(inputs) == 1 and isinstance(inputs[0], dict), "pdf_import_input_missing", 503)
        return inputs[0]

    @staticmethod
    def _summary(run):
        claimed_at = next((event["at"] for event in run["events"] if event["event"] == "queue_claimed"), None)
        return {"job_key": run["request_id"], "run_id": run["run_id"], "state": run["state"],
                "reason": run["reason"] or None, "queue": run["queue"], "inputs": PdfImportJobs._saved_inputs(run),
                "parse_dispatches": run["tool_calls"], "queued_at": run["started_at"],
                "claimed_at": claimed_at, "queue_wait_ms": None if claimed_at is None else round(
                    (claimed_at - run["started_at"]) * 1000, 3),
                "finished_at": run["finished_at"], "result": run["action"]}

    @guarded
    def enqueue(self, job_key, *, cached=False):
        self._validate_job_key(job_key)
        self._operator(self.actor_id)
        inputs = self._inputs(_MODES[cached])
        run = self.store.enqueue(self.service.workspace, self.actor_id, job_key, inputs)
        require(self._saved_inputs(run) == inputs, "idempotency_conflict", 409)
        return self._summary(run)

    @guarded
    def status(self, job_key):
        self._validate_job_key(job_key)
        self._operator(self.actor_id)
        run = self.store.current(self.service.workspace, self.actor_id, job_key, 1)
        require(run is not None, "pdf_import_job_not_found", 404)
        return self._summary(run)

    @guarded
    def reap(self):
        self._operator(self.actor_id)
        return self.store.reap(self.service.workspace)

    @guarded
    def run_once(self, worker_id, *, lease_seconds=10):
        self._operator(self.actor_id)
        with self._parser_slot() as descriptor:
            token = self._slot.set(descriptor)
            try:
                return run_once(self, worker_id, lease_seconds=lease_seconds)
            finally:
                self._slot.reset(token)

    @contextmanager
    def _parser_slot(self):
        parent = _open_directory_chain(self.state.path)
        try:
            descriptor = os.open("pdf-import-worker.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                                 0o600, dir_fd=parent)
        finally:
            os.close(parent)
        try:
            info = os.fstat(descriptor)
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
                    and stat.S_IMODE(info.st_mode) == 0o600, "pdf_import_worker_lock_invalid", 503)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise AirlineError("pdf_import_worker_busy", 409) from None
            yield descriptor
        finally:
            os.close(descriptor)

    def _parse_candidate(self, target, inputs):
        source = self.corpus / SOURCE_ID / SOURCE_VERSION
        raw = _private_bytes(source / "original.pdf", maximum=pdf._PDF_LIMIT)
        registered = _private_bytes(source / "manifest.json", maximum=pdf._MANIFEST_LIMIT)
        require(pdf._sha(raw) == inputs["pdf_sha256"]
                and pdf._sha(registered) == inputs["manifest_sha256"], "pdf_import_registered_source_changed", 409)
        manifest = json.loads(registered)
        with TemporaryDirectory(dir=target, prefix=".workspace-") as temporary:
            workspace = Path(temporary)
            original = workspace / "original.pdf"
            _private_write(original, raw)
            if inputs["mode"] == _MODES[True]:
                parsed = _private_bytes(source / "middle.json", maximum=pdf._RESULT_LIMIT)
                require(pdf._sha(parsed) == manifest["middle_sha256"], "pdf_import_registered_source_changed", 409)
            else:
                require(self.mineru is not None, "pdf_import_mineru_required", 409)
                if self._parse is None:
                    from support_workbench.airline.postgres_pdf_parser import run_mineru_candidate

                    parsed = run_mineru_candidate(self.mineru, workspace, slot_fd=self._slot.get())
                else:
                    parsed = self._parse(self.mineru, workspace)
            middle = workspace / "verified-input.json"
            _private_write(middle, parsed)
            candidate = target / "corpus"
            result = pdf.register_pdf(
                candidate, pdf=original, middle_json=middle, source_id=SOURCE_ID, version=SOURCE_VERSION,
                title=manifest["title"], source_url=manifest["source_url"], profile=manifest["profile"],
                article_range=tuple(manifest["article_range"]), page_range=tuple(manifest["page_range"]),
                expected_sha256=inputs["pdf_sha256"],
            )
        catalog = pdf._load_catalog(candidate)
        manifest_sha = catalog["versions"][SOURCE_ID][SOURCE_VERSION]
        pdf._load_document(candidate, SOURCE_ID, SOURCE_VERSION, manifest_sha)
        return {"state": "candidate_ready", "mode": inputs["mode"], "source_id": SOURCE_ID,
                "version": SOURCE_VERSION, "pdf_sha256": inputs["pdf_sha256"],
                "manifest_sha256": manifest_sha,
                "middle_sha256": pdf._sha(parsed), "pages": result["pages"], "articles": result["articles"],
                "candidate": str(candidate.relative_to(self.state.path))}

    def _candidate_path(self, run_id):
        require(isinstance(run_id, str) and _RUN_KEY.fullmatch(run_id), "invalid_pdf_run", 503)
        root = self.state.path / CANDIDATES_DIRECTORY
        root.mkdir(mode=0o700, exist_ok=True)
        info = root.lstat()
        require(root.resolve() == root and stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o700,
                "pdf_import_candidate_directory_invalid", 503)
        target = root / run_id
        target.mkdir(mode=0o700)
        return target

    def _execute(self, actor, run):
        args = (self.service.workspace, actor.user_id, run["run_id"])
        try:
            result = self._execute_candidate(actor.user_id, run, args)
            if result is None:
                return
            dispatch, outcome = result
            self.store.complete(*args, dispatch, outcome)
            terminal = "completed" if outcome["state"] == "candidate_ready" else "failed"
            self.store.finish(*args, terminal, outcome, [])
        except AgentStoreError as error:
            if error.code not in _LEASE_ERRORS:
                raise

    def _execute_candidate(self, actor_id, run, args):
        try:
            self._operator(actor_id)
            inputs = self._saved_inputs(run)
            require(inputs["mode"] in _MODES.values() and self._inputs(inputs["mode"]) == inputs,
                    "pdf_import_input_changed", 409)
            require(inputs["mode"] != _MODES[False] or self.mineru is not None, "pdf_import_mineru_required", 409)
        except (AirlineError, SetupError, pdf.PdfConsultationError) as error:
            self.store.finish(*args, "failed", {"state": "rejected", "reason": _safe_error(error)}, [])
            return None

        dispatch = self.store.reserve(*args, "tool")
        started = time.monotonic()
        try:
            self._operator(actor_id)
            outcome = self._parse_candidate(self._candidate_path(run["run_id"]), inputs)
            self._operator(actor_id)
            require(self._inputs(inputs["mode"]) == inputs, "pdf_import_input_changed", 409)
        except (AirlineError, SetupError, pdf.PdfConsultationError, OSError) as error:
            outcome = {"state": "failed", "mode": inputs["mode"], "reason": _safe_error(error)}
        outcome["processing_ms"] = round((time.monotonic() - started) * 1000, 3)
        return dispatch, outcome


def _safe_error(error):
    if isinstance(error, SetupError):
        code = error.args[0]
    else:
        code = getattr(error, "code", None)
    return code if isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_]{1,95}", code) else "pdf_import_failed"


class _SafeParser(ArgumentParser):
    def error(self, _message):
        self.print_usage()
        self.exit(2, "airline PDF job arguments invalid\n")


def main(argv=None):
    parser = _SafeParser(description=__doc__)
    parser.add_argument("command", choices=("enqueue", "status", "reap", "worker"))
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--aftersales-live", action="store_true")
    parser.add_argument("--job-key")
    parser.add_argument("--middle-json", action="store_true", help="validate the registered MinerU artifact")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--worker-id")
    parser.add_argument("--lease-seconds", type=float)
    parser.add_argument("--mineru", type=Path, help="absolute path to the installed MinerU kit")
    args = parser.parse_args(argv)
    worker = args.command == "worker"
    if ((args.command in {"enqueue", "status"}) != (args.job_key is not None)
            or args.middle_json and args.command != "enqueue"
            or args.once != worker
            or not worker and any(value is not None for value in (args.worker_id, args.lease_seconds, args.mineru))
            or args.mineru is not None and (not args.mineru.is_absolute() or not args.mineru.is_file()
                                           or not os.access(args.mineru, os.X_OK))):
        parser.error("invalid command options")
    try:
        state = load_state(args.state, aftersales=True, aftersales_live=args.aftersales_live, pdf_consultation=True)
        jobs = PdfImportJobs(state, mineru=args.mineru)
        if args.command == "enqueue":
            result = jobs.enqueue(args.job_key, cached=args.middle_json)
        elif args.command == "status":
            result = jobs.status(args.job_key)
        elif args.command == "reap":
            result = jobs.reap()
        else:
            label = args.worker_id or "pdf-import-" + uuid4().hex[:12]
            result = jobs.run_once(label, lease_seconds=10 if args.lease_seconds is None else args.lease_seconds)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        return 0
    except (AgentStoreError, AirlineError, SetupError, StorageError, pdf.PdfConsultationError, OSError) as error:
        parser.exit(2, f"airline PDF job stopped ({_safe_error(error)})\n")


if __name__ == "__main__":
    raise SystemExit(main())
