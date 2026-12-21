#!/usr/bin/env python3
"""Exercise independent PostgreSQL PDF parse and aftersales workers."""

from argparse import ArgumentParser
import json
from pathlib import Path
import shutil
import signal
import socket
import time
from uuid import uuid4

from airline_postgres_aftersales_replay import ROOT, START, TARGET, source_hashes
from airline_postgres_pdf_replay import CORPUS, POLICY_QUESTION, Replay as PdfReplay
from airline_postgres_replay import local, probe, require


API_PORT = 18241
JOBS_CLI = ROOT / "scripts/airline_postgres_pdf_jobs.py"
HOLD_JOB = "acceptance-held-parser"
REAL_JOB = "acceptance-real-mineru"
FAILED_JOB = "acceptance-failed-parser"
_HOLD_WORKER = """
import json
from pathlib import Path
import sys
from threading import Event

sys.path.insert(0, str(Path.cwd() / "scripts"))
from airline_postgres_pdf_jobs import PdfImportJobs, load_state

def held_parser(_mineru, _workspace):
    print(json.dumps({"status": "parser-held-after-dispatch"}), flush=True)
    Event().wait()

state = load_state(Path(sys.argv[1]), aftersales=True, pdf_consultation=True)
jobs = PdfImportJobs(state, mineru=Path(sys.argv[2]), parse=held_parser)
jobs.run_once("held-pdf-parser", lease_seconds=2)
"""


class Replay(PdfReplay):
    def __init__(self, output, corpus, mineru):
        super().__init__(output, corpus)
        self.port = API_PORT
        self.mineru = mineru
        self.report.update(
            stage="postgresql_pdf_worker_isolation",
            mode="local-postgresql-independent-mineru-and-aftersales-workers",
            loopback_port=API_PORT,
            limitations=[
                "Single host with separate operating system worker processes.",
                "A controlled hold exercises loss after durable dispatch; a different task runs actual MinerU.",
                "The aftersales worker uses the V2 fixture transport.",
                "PDF parsing yields a private candidate that requires a separate publication decision.",
            ],
        )

    def prepare_instance(self):
        from support_workbench.airline.postgres_pdf_corpus import CORPUS_DIRECTORY, copy_corpus

        self.cluster.start()
        require(not self.state.exists(), "new_state_collision")
        digest = copy_corpus(self.corpus, self.staging_corpus)
        init = self.spawn("init", self.cli("init", "--config", self.cluster.app_config,
                                          "--provision-config", self.cluster.setup_config))
        self.state_owned = True
        init.wait(timeout=60)
        self.metadata = json.loads((self.state / "postgres-agent-state.json").read_bytes())
        credentials = json.loads((self.state / "credentials.json").read_bytes())
        self.tokens = {name: account["token"] for name, account in credentials["accounts"].items()}
        self.cluster.setup_config.unlink()
        self.cluster.app_config.unlink()
        shutil.rmtree(self.staging_corpus)
        self.start_api()
        self.catalog = self.state / CORPUS_DIRECTORY / "catalog.json"
        require(digest == self.report["corpus_catalog_sha256"] == local.digest(self.catalog.read_bytes()),
                "initial_catalog_binding_mismatch")
        self.record("initialized_isolated_database_with_bound_active_corpus")

    def record_consultation(self, conversation=None):
        answer = self.http("POST", "/consultations",
                           {"conversation_id": conversation, "turn_id": str(uuid4()), "text": POLICY_QUESTION},
                           actor=self.actor)
        references = answer["turns"][-1]["citations"]
        require({(item["source_id"], item["page"]) for item in references}
                == {("caac-passenger-service", 6), ("caac-passenger-service", 7)}, "original_consultation_unavailable")
        selected = references[0]
        path = f'/consultations/{answer["conversation_id"]}/documents/{selected["source_id"]}/{selected["version"]}'
        original = self.corpus / selected["source_id"] / selected["version"] / "original.pdf"
        require(self.original_pdf(path) == original.read_bytes(), "original_consultation_pdf_changed")
        return answer

    def queue_facts(self, job_id):
        from psycopg import sql

        queue = sql.Identifier(self.cluster.queue_schema)
        workspace = self.metadata["workspace"] + "-pdf-import"
        jobs = self.sql(sql.SQL("""SELECT run_id, state, generation, attempts
            FROM {}.airline_queue_jobs WHERE workspace=%s AND request_id=%s""").format(queue), (workspace, job_id))
        require(len(jobs) == 1, "pdf_job_identity_invalid")
        run_id, state, generation, attempts = jobs[0]
        dispatches = self.sql(sql.SQL("""SELECT dispatch_id, state, discard_count
            FROM {}.airline_agent_dispatches WHERE workspace=%s AND run_id=%s ORDER BY sequence""").format(queue),
                              (workspace, run_id))
        return {"state": state, "generation": generation, "attempts": attempts,
                "dispatches": [{"dispatch_id": row[0], "state": row[1], "discard_count": row[2]} for row in dispatches]}

    def read_fault_claim(self, job_id):
        from psycopg import sql

        workspace = self.metadata["workspace"] + "-pdf-import"
        names = ("workspace", "run_id", "actor_id", "request_id", "revision", "worker_id", "token", "generation")
        result = self.sql(sql.SQL("""SELECT workspace,run_id,actor_id,request_id,revision,worker_id,token,generation
            FROM {}.airline_queue_jobs WHERE workspace=%s AND request_id=%s AND state='leased'""").format(
                sql.Identifier(self.cluster.queue_schema)), (workspace, job_id))
        require(len(result) == 1, "fault_claim_unavailable")
        return dict(zip(names, result[0], strict=True))

    def assert_late_completion_rejected(self, claim, dispatch):
        from support_workbench.airline.agent_store import AgentStoreError
        from support_workbench.airline_postgres import PostgresQueueStore

        store = PostgresQueueStore(self.cluster.dsn, self.cluster.queue_schema)
        try:
            with store.bound(claim):
                store.complete(claim["workspace"], claim["actor_id"], claim["run_id"], dispatch,
                               {"state": "candidate_ready"})
        except AgentStoreError as error:
            require(error.code in {"run_not_active", "lease_lost"}, "unexpected_late_completion_failure")
        else:
            require(False, "late_parser_completion_accepted")
        discarded = self.queue_facts(HOLD_JOB)["dispatches"]
        self.record("expired_parser_claim_cannot_deliver_late_result",
                    discarded == [{"dispatch_id": dispatch, "state": "reserved_unknown", "discard_count": 1}])

    def job_command(self, label, command, *extra, timeout=15, rejection=None):
        child = self.spawn(label, [JOBS_CLI, command, "--state", self.state, *extra])
        child.wait(timeout=timeout, expected=(2,) if rejection else (0,))
        if rejection:
            require(f"airline PDF job stopped ({rejection})" in "".join(child.errors),
                    "parser_worker_rejected_for_unexpected_reason")
            return None
        require(len(child.lines) == 1, "pdf_job_command_output_invalid")
        return json.loads(child.lines[0])

    def assert_catalog(self):
        require(local.digest(self.catalog.read_bytes()) == self.report["corpus_catalog_sha256"],
                "parser_changed_active_catalog")

    def check_workers(self):
        enqueued = self.job_command("held-enqueue", "enqueue", "--job-key", HOLD_JOB)
        original = self.queue_facts(HOLD_JOB)
        self.record("parser_has_its_own_durable_queue",
                    enqueued["queue"]["state"] == original["state"] == "queued"
                    and enqueued["parse_dispatches"] == 0 and self.pg_counts()["jobs"] == 0)
        repeated = self.job_command("held-duplicate", "enqueue", "--job-key", HOLD_JOB)
        self.record("same_parser_job_key_deduplicates_enqueue",
                    repeated["run_id"] == enqueued["run_id"] and self.queue_facts(HOLD_JOB) == original)
        parser = self.spawn("held-parser", ["-c", _HOLD_WORKER, self.state, self.mineru])

        def parser_is_held():
            require(parser.process.poll() is None, "held_parser_process_exited")
            return any(message.get("status") == "parser-held-after-dispatch" for message in parser.messages())

        self.wait_for(parser_is_held, seconds=12, code="parser_hold_not_reached")
        claim = self.read_fault_claim(HOLD_JOB)
        held = self.queue_facts(HOLD_JOB)
        require(held["state"] == "leased" and held["generation"] == held["attempts"] == 1
                and [row["state"] for row in held["dispatches"]] == ["reserved_unknown"],
                "parser_was_not_held_after_durable_dispatch")
        self.record("parser_is_alive_and_blocked_after_dispatch")

        start = time.monotonic()
        consultation = self.record_consultation()
        elapsed_consultation = round((time.monotonic() - start) * 1000, 3)
        self.record("published_pdf_stays_available_while_parser_is_blocked", parser_is_held())
        self.assert_catalog()

        self.job_command("competing-parser", "worker", "--once", "--mineru", self.mineru,
                         rejection="pdf_import_worker_busy")
        self.record("second_parser_worker_cannot_claim_while_slot_is_held", self.queue_facts(HOLD_JOB) == held)

        start = time.monotonic()
        turn = str(uuid4())
        result = self.http("POST", START, {"turn_key": turn, **TARGET}, actor=self.actor)
        require(result["state"] == "queued", "aftersales_not_independently_queued")
        aftersales = self.spawn("after-sales-during-parser-hold",
                                self.cli("worker", "--once", "--worker-id", "after-sales-during-parser-hold"))
        aftersales.wait()
        commands = aftersales.messages()
        self.record("aftersales_worker_completes_while_parser_is_blocked",
                    len(commands) == 1 and commands[0]["status"] == "processed" and parser_is_held()
                    and aftersales.process.pid != parser.process.pid and self.queue_facts(HOLD_JOB) == held)
        self.assert_result(self.value(turn), source="after_sales_while_parser_blocked")
        elapsed_aftersales = round((time.monotonic() - start) * 1000, 3)

        self.stage = "killed_parser_and_lease_reaping"
        parser.stop(hard=True)
        self.record("parser_worker_killed_after_durable_dispatch", parser.process.poll() == -signal.SIGKILL)
        start = time.monotonic()
        self.wait_for(
            lambda: self.job_command("pdf-reaper", "reap")["unknown"] == 1,
            seconds=6, code="parser_dispatch_loss_not_reaped_as_unknown",
        )
        elapsed_reap = round((time.monotonic() - start) * 1000, 3)
        unknown = self.job_command("held-status", "status", "--job-key", HOLD_JOB)
        self.record("lost_parser_is_unknown_without_success_artifact",
                    unknown["state"] == "unknown" and unknown["queue"]["state"] == "unknown"
                    and unknown["reason"] == "worker_lease_expired"
                    and unknown["parse_dispatches"] == 1 and unknown["result"] is None
                    and self.queue_facts(HOLD_JOB)["dispatches"] == held["dispatches"])
        self.assert_late_completion_rejected(claim, held["dispatches"][0]["dispatch_id"])
        idle = self.job_command("parser-no-replay", "worker", "--once", "--mineru", self.mineru)
        self.record("new_parser_worker_does_not_replay_unknown_dispatch",
                    idle is None and self.job_command("recovered-status", "status", "--job-key", HOLD_JOB) == unknown)
        readback = self.conversation(consultation["conversation_id"])
        self.record("consultation_remains_readable_after_parser_is_killed", readback == consultation)
        self.assert_catalog()
        self.report["overlap"] = {
            "consultation_pages": [6, 7], "consultation_and_pdf_read_ms": elapsed_consultation,
            "aftersales_enqueue_worker_and_read_ms": elapsed_aftersales, "parser_kill_to_unknown_ms": elapsed_reap,
            "parser_lease_seconds": 2, "parser_process": parser.process.pid,
            "aftersales_process": aftersales.process.pid, "parser_job": unknown, "sample_count": 1,
        }

    def check_candidate(self):
        from airline_postgres_pdf_jobs import CANDIDATES_DIRECTORY, SOURCE_ID, SOURCE_VERSION
        from support_workbench.airline.pdf_consultation import PdfConsultationLibrary

        enqueued = self.job_command("real-enqueue", "enqueue", "--job-key", REAL_JOB)
        require(enqueued["queue"]["state"] == "queued" and enqueued["inputs"]["mode"] == "local_parse",
                "real_parser_job_not_enqueued")
        finished = self.job_command("real-mineru-worker", "worker", "--once", "--mineru", self.mineru,
                                    "--lease-seconds", 8, timeout=65)
        status = self.job_command("real-parse-status", "status", "--job-key", REAL_JOB)
        self.report["real_parser_job"] = status
        facts = self.queue_facts(REAL_JOB)
        self.record("actual_mineru_worker_completed_private_candidate",
                    finished is not None and finished["state"] == status["state"] == "completed"
                    and status["parse_dispatches"] == facts["attempts"] == 1
                    and [row["state"] for row in facts["dispatches"]] == ["completed"]
                    and status["result"]["state"] == "candidate_ready")
        result = status["result"]
        candidate = self.state / result["candidate"]
        require(candidate == self.state / CANDIDATES_DIRECTORY / enqueued["run_id"] / "corpus",
                "candidate_outside_job_directory")
        library = PdfConsultationLibrary(candidate)
        references = library.search(POLICY_QUESTION)["citations"]
        candidate_original = library.document(SOURCE_ID, SOURCE_VERSION)
        self.record("parsed_candidate_contains_original_pdf_and_expected_page_evidence",
                    result["pages"] == 22 and result["articles"] == 6
                    and local.digest(candidate_original.read_bytes()) == result["pdf_sha256"]
                    and {reference["page"] for reference in references} == {6, 7})
        self.assert_catalog()
        self.record("completed_candidate_leaves_active_catalog_unchanged")

    def check_parse_failure(self):
        original = self.record_consultation()
        executable = self.state / "acceptance-failing-parser"
        executable.write_text("#!/bin/sh\nexit 17\n", encoding="ascii")
        executable.chmod(0o700)
        self.job_command("failed-enqueue", "enqueue", "--job-key", FAILED_JOB)
        spent = self.job_command("failed-parser-worker", "worker", "--once", "--mineru", executable)
        status = self.job_command("failed-parse-status", "status", "--job-key", FAILED_JOB)
        require(spent is not None and spent["state"] == status["state"] == "failed"
                and status["parse_dispatches"] == 1 and status["result"]["reason"] == "offline_mineru_failed",
                "failed_parser_job_result_invalid")
        self.assert_catalog()
        self.record("parser_failure_keeps_the_existing_policy_and_citations_available",
                    self.conversation(original["conversation_id"]) == original
                    and self.record_consultation()["turns"][-1]["citations"] == original["turns"][-1]["citations"])
        self.report["failed_parser_job"] = status

    def execute(self):
        self.stage = "initialize_isolated_postgresql"
        self.prepare_instance()
        self.stage = "simultaneous_parser_and_aftersales"
        before, audit = self.protected(), self.audit_rows()
        self.check_workers()
        self.stage = "parse_real_candidate"
        self.check_candidate()
        self.stage = "known_parser_failure"
        self.check_parse_failure()
        self.stage = "restart_and_protected_state"
        self.api.stop()
        self.start_api()
        self.assert_catalog()
        self.record("restart_serves_original_catalog_and_order_state",
                    self.protected() == before and self.audit_rows() == audit and self.pg_counts()["reviews"] == 0)
        self.report["pg_counts"] = self.pg_counts()


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--corpus", type=Path, default=CORPUS)
    parser.add_argument("--mineru", type=Path, required=True)
    args = parser.parse_args(argv)
    output = (ROOT / args.output).absolute()
    corpus = (ROOT / args.corpus).absolute()
    if (output.parent != ROOT / "evidence" or output.exists() or output.is_symlink()
            or not output.name.startswith("airline-postgres-pdf-jobs-") or not (corpus / "catalog.json").is_file()
            or not args.mineru.is_absolute() or not args.mineru.is_file()):
        parser.error("new local evidence directory, registered corpus and local MinerU executable required")
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", API_PORT))
    output.mkdir(mode=0o700)
    replay = Replay(output, corpus, args.mineru)
    hashes = source_hashes()
    began = time.monotonic()
    try:
        replay.execute()
        replay.report["status"] = "passed"
    except (Exception, KeyboardInterrupt) as error:
        replay.report.update(status="failed", failed_stage=replay.stage, error_type=type(error).__name__)
        if isinstance(error, local.ReplayError):
            replay.report["safe_error_code"] = str(error)
    finally:
        try:
            replay.cleanup(replay.report["status"] == "passed")
        except Exception:
            replay.report.update(status="failed", cleanup_error="owned_resource_cleanup_failed")
        replay.report["source_sha256"] = hashes
        replay.report["sources_unchanged_during_execution"] = hashes == source_hashes()
        if not replay.report["sources_unchanged_during_execution"]:
            replay.report["status"] = "failed"
        replay.report["seconds"] = round(time.monotonic() - began, 3)
        with (output / "report.json").open("x", encoding="utf-8") as report:
            json.dump(replay.report, report, ensure_ascii=False, indent=2)
            report.write("\n")
    print(json.dumps({"status": replay.report["status"], "checks": len(replay.checks),
                      "provider_calls": 0, "report": str(output / "report.json"),
                      "failed_stage": replay.report.get("failed_stage")}))
    return int(replay.report["status"] != "passed")


if __name__ == "__main__":
    probe.configure_driver()
    raise SystemExit(main())
