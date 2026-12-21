#!/usr/bin/env python3
"""Open the local PostgreSQL airline workbench with the live DeepSeek agent by default."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import socket
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event

from airline_postgres_aftersales_live_replay import ProviderChild, key_from_input
from airline_postgres_pdf_jobs_replay import Replay as PdfJobsReplay
from airline_postgres_pdf_replay import CORPUS
from airline_postgres_replay import ROOT, probe, require


DEFAULT_PORT = 18246


class InterviewDemo(PdfJobsReplay):
    def __init__(self, corpus, *, live, workspace=None):
        super().__init__(None, corpus, None)
        self.live = live
        if workspace is not None:
            self.state = ROOT / "runtime" / f"airline-a12-desk-{workspace}"
            self.cluster.state = ROOT / "runtime" / f"airline-a12-db-desk-{workspace}"
            self.staging_corpus = self.cluster.state / "consultation-source"

    def cli(self, command, *extra):
        if command == "init":
            extra += ("--demo-account-picker",)
        arguments = super().cli(command, *extra)
        if self.live:
            arguments[arguments.index("--aftersales-fixture")] = "--aftersales-live"
        return arguments

    def start_api(self):
        super().start_api(aftersales_live=self.live)

    def start_worker(self, provider_key):
        label = "interview-worker"
        command = self.cli("worker", "--loop", "--worker-id", "interview-demo")
        if not self.live:
            return self.spawn(label, command)
        worker = ProviderChild([*command, "--provider-key-stdin"], provider_key, live=True, label=label)
        self.children.append(worker)
        return worker

    def reopen(self):
        from support_workbench.airline.bootstrap import SetupError
        from support_workbench.airline_postgres_state import (
            CONFIG_FILE, STATE_FILE, _open_directory_chain, _private_bytes, read_config, state_path, validate_dsn,
        )

        state_path(self.state, must_exist=True)
        metadata = json.loads(_private_bytes(self.state / STATE_FILE))
        expected_provider = "deepseek-v2" if self.live else None
        config = read_config(self.state / CONFIG_FILE)
        endpoint = validate_dsn(config["dsn"])
        socket_path = self.cluster.state / "socket"
        if (metadata.get("aftersales_provider") != expected_provider
                or metadata.get("aftersales_fixture") is not (not self.live)):
            raise SetupError("workbench_provider_mode_mismatch")
        if (metadata.get("demo_account_picker") is not True
                or not metadata.get("pdf_corpus_sha256")
                or (endpoint["host"], endpoint["port"]) != (str(socket_path), "18212")):
            raise SetupError("workbench_state_or_mode_mismatch")
        for directory in (self.cluster.state, socket_path, self.cluster.state / "data"):
            descriptor = _open_directory_chain(directory)
            try:
                info = os.fstat(descriptor)
                if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                    raise SetupError("workbench_cluster_directory_not_private")
            finally:
                os.close(descriptor)
        data = self.cluster.state / "data"
        status = subprocess.run([str(probe.BIN / "pg_ctl"), "-D", str(data), "status"],
                                cwd=ROOT, env=self.cluster.env, capture_output=True, timeout=5)
        if status.returncode != 3:
            raise SetupError("workbench_cluster_not_stopped")
        self.cluster.owns_state = True
        self.cluster.command("pg_ctl", "-D", data, "-l", self.cluster.state / "postgres.log", "-w", "start")
        self.cluster.started = True
        self.start_api()


def report(**fields):
    print(json.dumps(fields, ensure_ascii=False), flush=True)


def port_available(port):
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))


def workspace_lock(workspace):
    from support_workbench.airline.bootstrap import SetupError
    from support_workbench.airline_postgres_state import _open_directory_chain, state_path

    state = state_path(ROOT / "runtime" / f"airline-a12-desk-{workspace}", create_runtime=True)
    parent = _open_directory_chain(state.parent)
    descriptor = None
    try:
        descriptor = os.open(state.name + ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) & 0o077):
            raise SetupError("workbench_lock_not_private")
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result, descriptor = descriptor, None
        return result
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(parent)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=DEFAULT_PORT, type=int)
    parser.add_argument("--corpus", type=Path, help="existing registered local PDF corpus")
    parser.add_argument("--workspace", help="retain and reopen the same private local workbench by name")
    mode_flags = parser.add_mutually_exclusive_group()
    mode_flags.add_argument("--live", dest="live", action="store_true",
                            help="use DeepSeek for flight discovery and aftersales analysis (default)")
    mode_flags.add_argument("--offline", dest="live", action="store_false",
                            help="use the offline demo without a provider key or model charges")
    parser.set_defaults(live=True)
    parser.add_argument("--provider-key-stdin", action="store_true", help="read the live key from a private pipe")
    args = parser.parse_args(argv)
    if args.provider_key_stdin and not args.live:
        parser.error("--provider-key-stdin cannot be used with --offline")
    if args.workspace is not None and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,15}", args.workspace) is None:
        parser.error("workspace name must use 1–16 lowercase letters, digits or hyphens")
    probe.configure_driver()
    from support_workbench.airline.bootstrap import SetupError, validate_port
    from support_workbench.airline_postgres_state import RESERVED_AIRLINE_PORTS

    try:
        validate_port(args.port)
        if args.port in RESERVED_AIRLINE_PORTS or args.port == 18212:
            raise SetupError("demo_port_reserved")
        port_available(args.port)
    except (OSError, SetupError):
        parser.error("use a free, independent loopback port")
    corpus = (ROOT / args.corpus).absolute() if args.corpus else CORPUS
    provider_key = None
    if args.live:
        try:
            provider_key = key_from_input(pipe=args.provider_key_stdin)
        except KeyboardInterrupt:
            return 130
        except Exception:
            parser.error("默认使用真实 Agent。请在交互终端输入 DeepSeek API key，或用 --provider-key-stdin 从私有管道读取。离线演示请加 --offline。")

    mode = "live_aftersales" if args.live else "local_fixture"
    stop = Event()
    handlers = {kind: signal.signal(kind, lambda _signum, _frame: stop.set())
                for kind in (signal.SIGINT, signal.SIGTERM)}
    demo, failed, stage = None, False, "prepare"
    lock_fd = None
    retain = resumed = False
    try:
        if args.workspace is not None:
            stage = "workspace"
            lock_fd = workspace_lock(args.workspace)
            state = ROOT / "runtime" / f"airline-a12-desk-{args.workspace}"
            database = ROOT / "runtime" / f"airline-a12-db-desk-{args.workspace}"
            resumed = state.is_dir()
            require(resumed == database.is_dir() and not database.is_symlink(), "workbench_directories_mismatch")
            if resumed:
                corpus = state / "pdf-consultation"
        stage = "prepare"
        require((corpus / "catalog.json").is_file(), "pdf_catalog_unavailable")
        report(status="starting", mode=mode)
        with TemporaryDirectory(prefix="airline-demo-corpus-") as temporary:
            if args.corpus is None and not resumed:
                from support_workbench.airline import pdf_consultation as pdf, us_refund_reference as us_refund
                from support_workbench.airline.postgres_pdf_corpus import copy_corpus

                combined = Path(temporary) / "corpus"
                copy_corpus(corpus, combined)
                bundle = ROOT / "data/airline-policy/us-dot"
                pdf.register_pdf(combined, pdf=bundle / "original.pdf", middle_json=bundle / "middle.json",
                                 source_id=us_refund.SOURCE_ID, version=us_refund.VERSION, profile=us_refund.PROFILE,
                                 title=us_refund.TITLE, source_url=us_refund.URL, expected_sha256=us_refund.PDF_SHA,
                                 page_range=(3, 7))
                corpus = combined
            demo = InterviewDemo(corpus, live=args.live, workspace=args.workspace)
            demo.port = args.port
            if resumed:
                retain = True
                demo.reopen()
            else:
                demo.prepare_instance()
                retain = args.workspace is not None
                if retain:
                    demo.cluster.stopped.set()
        if not stop.is_set():
            stage = "worker"
            worker = demo.start_worker(provider_key)
            provider_key = None

            def worker_ready():
                require(worker.process.poll() is None, "demo_worker_exited")
                require(demo.api.process.poll() is None, "demo_api_exited")
                return stop.is_set() or any(
                    event.get("status") == "worker-ready" and event.get("provider_calls") == 0
                    for event in worker.messages())

            demo.wait_for(worker_ready, seconds=20, code="demo_worker_ready_timeout")
            if not stop.is_set():
                stage = "serve"
                report(status="ready", url=f"http://127.0.0.1:{args.port}",
                       state=str(demo.state), mode=mode, real_airline_transactions=0,
                       **({"workspace": args.workspace, "resumed": resumed} if retain else {}),
                       **({} if args.live else {"provider_calls": 0}))
                while not stop.wait(.25):
                    require(demo.api.process.poll() is None, "demo_api_exited")
                    require(worker.process.poll() is None, "demo_worker_exited")
    except Exception as error:
        if isinstance(error, SetupError) and str(error) == "workbench_provider_mode_mismatch":
            print("请按创建时的模式重新打开工作区：原离线工作区加 --offline，原真实工作区使用默认命令。"
                  "要从初始订单体验另一种模式，请换一个工作区名称。", file=sys.stderr, flush=True)
        else:
            print(f"airline demo failed ({stage})", file=sys.stderr, flush=True)
        failed = True
    finally:
        try:
            if demo is not None:
                demo.cleanup(not failed, retain=retain)
                report(status="stopped", cleanup="confirmed", **({"workspace_retained": True} if retain else {}))
        except Exception:
            print("airline demo cleanup incomplete", file=sys.stderr, flush=True)
            failed = True
        finally:
            if lock_fd is not None:
                os.close(lock_fd)
            for kind, handler in handlers.items():
                signal.signal(kind, handler)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
