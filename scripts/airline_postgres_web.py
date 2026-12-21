#!/usr/bin/env python3
"""A12 explicit PostgreSQL fixture API / independent lease workers.

init --config APP.json --provision-config SETUP.json creates new state/schemas.
api and worker read ONLY that new state's runtime-config.json, never provision.
Every command requires --postgres --agent-fixture --policy-index. A fresh
aftersales instance can select --aftersales-live for the read-only V2 worker.
Only that worker can receive a provider key.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import re
import signal
import stat
import sys
import threading
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from support_workbench.airline.agent_store import AgentStoreError
from support_workbench.airline.bootstrap import SetupError, bind_listener, validate_port
from support_workbench.airline.repository import StorageError
from support_workbench.airline_postgres_state import (
    MODE, RESERVED_AIRLINE_PORTS, _open_directory_chain, initialize_state,
    load_state, state_path, validate_dsn,
)


class SafeArgumentParser(argparse.ArgumentParser):
    def error(self, _message):
        self.print_usage(sys.stderr)
        self.exit(2, "airline PostgreSQL arguments invalid; use --help\n")


def _framework():
    from importlib.metadata import version
    if version("langchain") != "1.3.14" or version("langgraph") != "1.2.10":
        raise SetupError("fixed_framework_environment_required")


def api_lock(state):
    parent_fd = _open_directory_chain(state.path)
    descriptor = None
    try:
        descriptor = os.open("postgres-api.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
                             0o600, dir_fd=parent_fd)
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1):
            raise SetupError("postgres_api_lock_must_be_private")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SetupError("postgres_api_already_running") from None
        result, descriptor = descriptor, None
        return result
    except OSError:
        raise SetupError("postgres_api_lock_unavailable") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(parent_fd)


def _safe_failure(parser, category):
    # Finite compile-time messages, including errors raised during cleanup.
    # Never echo arbitrary error.code, argv, DSN, backend text or parameters.
    messages = {
        "setup": "airline PostgreSQL setup rejected; inspect this new instance before retry\n",
        "queue": "airline PostgreSQL queue rejected; no automatic replay\n",
        "storage": "airline PostgreSQL storage unavailable; outcome may be unknown\n",
        "framework": "use the prepared isolated airline framework and PostgreSQL driver environment\n",
        "unavailable": "airline PostgreSQL operation unavailable; inspect this instance before retry\n",
    }
    parser.exit(2, messages[category])


def _read_provider_key():
    if sys.stdin.isatty():
        raise SetupError("provider_key_requires_private_stdin")
    try:
        raw = sys.stdin.buffer.readline(133)
        if len(raw) > 132:
            raise SetupError("provider_key_invalid")
        key = raw.rstrip(b"\r\n").decode("ascii")
    except (AttributeError, OSError, UnicodeError):
        raise SetupError("provider_key_unavailable") from None
    if not re.fullmatch(r"sk-[A-Za-z0-9_-]{16,124}", key):
        raise SetupError("provider_key_invalid")
    return key


def main(argv=None):
    parser = SafeArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("init", "api", "worker"))
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--postgres", action="store_true")
    parser.add_argument("--agent-fixture", action="store_true")
    parser.add_argument("--policy-index", action="store_true")
    aftersales_mode = parser.add_mutually_exclusive_group()
    aftersales_mode.add_argument("--aftersales-fixture", action="store_true",
                                 help="use a newly initialized Chinese aftersales fixture instance")
    aftersales_mode.add_argument("--aftersales-live", action="store_true",
                                 help="use a newly initialized Chinese aftersales provider instance")
    parser.add_argument("--provider-key-stdin", action="store_true",
                        help="read the provider key from private stdin for a live aftersales worker")
    parser.add_argument("--pdf-consultation", action="store_true",
                        help="enable the PostgreSQL PDF consultation history")
    parser.add_argument("--pdf-corpus", type=Path, help="registered local corpus to copy during initialization")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--provision-config", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--demo-account-picker", action="store_true",
                        help="initialize a local fixture with traveler and operator demo identities")
    worker_mode = parser.add_mutually_exclusive_group()
    worker_mode.add_argument("--once", action="store_true")
    worker_mode.add_argument("--loop", action="store_true")
    parser.add_argument("--worker-id")
    parser.add_argument("--lease-seconds", type=float, default=10)
    parser.add_argument("--poll-seconds", type=float, default=1)
    args = parser.parse_args(argv)
    if not args.postgres or not args.agent_fixture or not args.policy_index:
        parser.error("explicit PostgreSQL fixture and policy index are required")
    if args.command == "init":
        if args.config is None or args.provision_config is None:
            parser.error("initialization requires two explicit private configurations")
    elif args.config is not None or args.provision_config is not None:
        parser.error("runtime cannot access external or provision configuration")
    if (args.command == "api") != (args.port is not None):
        parser.error("only API requires an explicit port")
    if args.demo_account_picker and (args.command != "init" or not (args.aftersales_fixture or args.aftersales_live)):
        parser.error("the demo account picker requires simulated aftersales initialization")
    if (args.command == "worker") != (args.once or args.loop):
        parser.error("only worker requires once or loop")
    if args.provider_key_stdin != (args.aftersales_live and args.command == "worker"):
        parser.error("only a live aftersales worker requires private provider key stdin")
    if args.pdf_consultation and not (args.aftersales_fixture or args.aftersales_live):
        parser.error("PDF consultation requires a Chinese aftersales instance")
    if (args.pdf_corpus is not None) != (args.pdf_consultation and args.command == "init"):
        parser.error("supply the registered corpus only when initializing PDF consultation")
    if args.worker_id is not None and (args.command != "worker" or
            re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", args.worker_id) is None):
        parser.error("worker ID must be a safe local label")
    if (not math.isfinite(args.lease_seconds) or not 1 <= args.lease_seconds <= 30
            or not math.isfinite(args.poll_seconds) or not .1 <= args.poll_seconds <= 10):
        parser.error("invalid lease or poll duration")
    controller = listener = lock_fd = None
    previous_signals = {}
    try:
        target = state_path(args.state, must_exist=args.command != "init",
                            create_runtime=args.command == "init")
        if args.command == "api":
            validate_port(args.port)
            if args.port in RESERVED_AIRLINE_PORTS:
                raise SetupError("prior_airline_demo_port_reserved")
        _framework()
        from support_workbench.airline.policy_index import PolicyIndex
        index = PolicyIndex.load()
        options = {"aftersales": True} if args.aftersales_fixture or args.aftersales_live else {}
        if args.aftersales_live:
            options["aftersales_live"] = True
        if args.command == "init":
            if args.pdf_consultation:
                options["pdf_corpus"] = args.pdf_corpus
            if args.demo_account_picker:
                options["demo_account_picker"] = True
            state = initialize_state(target, args.config, args.provision_config, index=index, **options)
            print(json.dumps({"status": "initialized", "state": str(state.path),
                "runtime_mode": MODE, "storage_mode": "postgresql",
                "queue_backend": "postgresql-schema-advisory-lock",
                "real_model_configured": False, "provider_calls": 0,
                "credentials_file": str(state.path / "credentials.json")}), flush=True)
            return 0

        if args.pdf_consultation:
            options["pdf_consultation"] = True
        state = load_state(target, index=index, **options)
        if args.command == "api" and args.port == int(validate_dsn(state.config["dsn"])["port"]):
            raise SetupError("api_and_database_ports_must_be_distinct")
        from support_workbench.airline.service import AirlineService
        from support_workbench.airline_postgres import PostgresQueuedAgentController
        from support_workbench.airline_queue_runtime import run_once
        aftersales = None
        if options:
            from airline_aftersales import ChineseAftersalesService
            from airline_chinese_web import ChineseBusinessFixture, PROFILE
            from airline_postgres_aftersales import build_aftersales
            from support_workbench.airline.candidate_policy import CandidatePolicyIndex

            class ChinesePostgresController(PostgresQueuedAgentController):
                def _index_call(self, method, *args, **kwargs):
                    # The controller serves manual searches. The booking tools use
                    # the same index directly, with Chinese query expansion.
                    if method == 'search':
                        method = 'search_literal'
                    return super()._index_call(method, *args, **kwargs)

                def capabilities(self):
                    return {**super().capabilities(), "chinese_business_input": True,
                            "query_profile": self.policy_index.profile,
                            "date_window": self.service.date_window,
                            "aftersales_execution_mode": "durable-queue-postgresql",
                            "aftersales_real_model_configured": args.aftersales_live}

                def _validate_retrieval(self, evidence):
                    super()._validate_retrieval(evidence)
                    self._index_call('validate_search_trace', evidence, allow_legacy_booking=True)

            service = ChineseAftersalesService(state.repository, state.workspace, state.metadata["booking_end"])
            booking_index = CandidatePolicyIndex.from_index(index, profile=PROFILE)
            controller = ChinesePostgresController(service, state.store, policy_index=booking_index,
                                                   model_factory=ChineseBusinessFixture)
            key_options = {"api_key": _read_provider_key()} if args.provider_key_stdin else {}
            aftersales = build_aftersales(state, service, worker=args.command == "worker", **key_options)
        else:
            service = AirlineService(state.repository, workspace=state.workspace)
            controller = PostgresQueuedAgentController(service, state.store, policy_index=index)
        if args.command == "api":
            demo_account_picker = state.metadata.get("demo_account_picker", False)
            lock_fd = api_lock(state)
            listener = bind_listener(args.port)
            from support_workbench.airline.api import create_app
            import uvicorn
            if aftersales is None:
                app = create_app(service, state.token_hashes, agent=controller)
            else:
                from airline_chinese_web import chinese_app

                consultations = None
                publications = None
                if args.pdf_consultation:
                    from airline_postgres_pdf_publications import PdfPublications, install_publication_routes
                    from support_workbench.airline.postgres_consultation_history import PostgresConsultationHistory

                    publications = PdfPublications(state)
                    consultations = PostgresConsultationHistory(state.repository, state.workspace, publications)
                demo_identity = (args.port, state.metadata["accounts"]) if demo_account_picker else None
                app = chinese_app(service, state.token_hashes, controller, cancellation=True, manual_review=True,
                                  aftersales_agent=aftersales, consultations=consultations,
                                  demo_identity=demo_identity)
                @app.get("/flight-history-reference", include_in_schema=False)
                def flight_history_reference():
                    from fastapi.responses import FileResponse
                    return FileResponse(ROOT / "data/airline-reference/bts-mia-lax-2024-05-16.json",
                                        media_type="application/json")

                if publications is not None:
                    install_publication_routes(app, publications)
            print(json.dumps({"status": "starting", "url": "http://127.0.0.1:" + str(args.port),
                "runtime_mode": MODE, "storage_mode": "postgresql", "api_dispatches_graph": False,
                "real_model_configured": False, "provider_calls": 0}), flush=True)
            server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port,
                                                  proxy_headers=not demo_account_picker,
                                                  access_log=False, log_level="critical"))
            server.run(sockets=[listener])
            return 0

        worker_id = args.worker_id or "worker-" + str(os.getpid()) + "-" + uuid4().hex[:8]
        stop = threading.Event()
        if threading.current_thread() is threading.main_thread():
            for name in (signal.SIGTERM, signal.SIGINT):
                previous_signals[name] = signal.getsignal(name)
                signal.signal(name, lambda _signal, _frame: stop.set())
        if args.loop:
            print(json.dumps({"status": "worker-ready", "provider_calls": 0,
                              "execution_mode": MODE, "queue_backend": "postgresql-schema-advisory-lock"}), flush=True)

        def booking_job():
            return run_once(controller, worker_id, lease_seconds=args.lease_seconds)

        def aftersales_job():
            return aftersales.run_once(worker_id, lease_seconds=args.lease_seconds)

        queues = (booking_job,) if aftersales is None else (aftersales_job, booking_job)
        while not stop.is_set():
            job = queues[0]()
            if len(queues) == 2:
                if job is None:
                    job = queues[1]()
                queues = queues[::-1]
            if job is not None or args.once:
                message = {"status": "processed" if job else "idle", "job": job}
                if not args.aftersales_live:
                    message["provider_calls"] = 0
                print(json.dumps(message), flush=True)
            if args.once:
                break
            if job is None:
                stop.wait(args.poll_seconds)
        return 0
    except SetupError:
        _safe_failure(parser, "setup")
    except AgentStoreError:
        _safe_failure(parser, "queue")
    except StorageError:
        _safe_failure(parser, "storage")
    except ImportError:
        _safe_failure(parser, "framework")
    except Exception:
        _safe_failure(parser, "unavailable")
    finally:
        # Independent cleanup attempts: close failure cannot retain the socket
        # or instance lock, or reflect a private backend exception on stderr.
        for name, previous in previous_signals.items():
            try:
                signal.signal(name, previous)
            except Exception:
                pass
        if controller is not None:
            try:
                controller.close()
            except Exception:
                pass
        if listener is not None:
            try:
                listener.close()
            except Exception:
                pass
        if lock_fd is not None:
            try:
                os.close(lock_fd)
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
