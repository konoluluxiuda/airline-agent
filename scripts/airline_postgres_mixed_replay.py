#!/usr/bin/env python3
"""Replay mixed airline traffic on a new local PostgreSQL instance."""

from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import math
from pathlib import Path
import re
import socket
import time
from urllib.parse import urlencode
from uuid import uuid4

from airline_postgres_aftersales_replay import ROOT, TARGET, source_hashes
from airline_postgres_pdf_jobs_replay import JOBS_CLI, Replay as PdfJobsReplay
from airline_postgres_pdf_replay import CORPUS, POLICY_QUESTION
from airline_postgres_replay import local, probe, require
from airline_refund_comparison_replay import ORDER, ORIGINAL_FLIGHT, PAYMENT


PORT = 18242
ANALYSIS_OWNER = "traveler-charge"
ANALYSIS_ORDER = "0BMOWC"
ANALYSIS_TARGET = {**TARGET, "flight_number": "HAT008", "cabin": "economy"}
ANALYSIS_START = f"/reservations/{ANALYSIS_ORDER}/aftersales-runs"
PARSER_JOB = "mixed-actual-mineru"
CLIENTS = 12
LOCK_LOG_THRESHOLD_MS = 5
BACKLOG_THRESHOLD_MS = 250
_LOCK_ACQUIRED = re.compile(r"acquired \w+ on ([^\n]+?) after ([\d.]+) ms")


def stats(samples):
    ordered = sorted(samples)
    if not ordered:
        return {"count": 0, "p50_ms": None, "p95_ms": None, "max_ms": None}
    return {"count": len(ordered), "p50_ms": round(ordered[math.ceil(len(ordered) * .50) - 1], 3),
            "p95_ms": round(ordered[math.ceil(len(ordered) * .95) - 1], 3),
            "max_ms": round(ordered[-1], 3)}


class Replay(PdfJobsReplay):
    def __init__(self, output, corpus, mineru):
        super().__init__(output, corpus, mineru)
        self.port = PORT
        self.report.update(stage="postgresql_airline_mixed_traffic", loopback_port=PORT,
                           mode="single-host-mixed-loopback-postgresql-local-fixture-and-mineru",
                           limitations=[
                               "A bounded burst on one host, without a capacity or production SLO claim.",
                               "The consultation and original PDF are real local data; all orders and payments are simulated.",
                               "Aftersales uses the V2 fixture transport; client results are polled every 200 ms.",
                               "PostgreSQL reports acquired locks only above the configured logging threshold.",
                               "The backlog alert is a probe in this replay, not a deployed monitoring service.",
                           ])

    def enable_lock_logging(self):
        import psycopg

        with psycopg.connect(self.cluster.admin_dsn, autocommit=True) as admin:
            admin.execute("ALTER SYSTEM SET log_lock_waits = on")
            admin.execute(f"ALTER SYSTEM SET deadlock_timeout = '{LOCK_LOG_THRESHOLD_MS}ms'")
            admin.execute("ALTER SYSTEM SET log_error_verbosity = terse")
            admin.execute("SELECT pg_reload_conf()")
        self.wait_for(lambda: self.sql("SHOW log_lock_waits")[0][0] == "on"
                      and self.sql("SHOW deadlock_timeout")[0][0] == f"{LOCK_LOG_THRESHOLD_MS}ms",
                      seconds=3, code="test_cluster_lock_logging_not_enabled")
        self.lock_log = self.cluster.state / "postgres.log"

    def lock_metrics(self, start, stop=None):
        with self.lock_log.open("rb") as handle:
            handle.seek(start)
            logged = (handle.read() if stop is None else handle.read(stop - start)).decode(errors="replace")
        samples = {"advisory": [], "transaction_or_tuple": [], "other": []}
        for lock, elapsed in _LOCK_ACQUIRED.findall(logged):
            kind = ("advisory" if lock.startswith("advisory lock") else
                    "transaction_or_tuple" if lock.startswith(("transaction ", "tuple ")) else "other")
            samples[kind].append(float(elapsed))
        return {kind: stats(values) for kind, values in samples.items()}

    def enqueue(self, turn):
        result = self.http("POST", ANALYSIS_START, {"turn_key": turn, **ANALYSIS_TARGET}, actor=ANALYSIS_OWNER)
        require(result["run_id"] == turn and result["state"] == "queued", "analysis_enqueue_mismatch")

    def queue_timestamps(self, job_keys, suffix):
        from psycopg import sql

        return self.sql(sql.SQL("""
            SELECT j.request_id, j.state, j.attempts, j.worker_id, r.started_at,
                min(e.at) FILTER (WHERE e.event='queue_claimed'), r.finished_at,
                min(d.reserved_at), max(d.completed_at)
            FROM {queue}.airline_queue_jobs j
            JOIN {queue}.airline_agent_runs r USING (workspace, run_id)
            LEFT JOIN {queue}.airline_agent_events e USING (workspace, run_id)
            LEFT JOIN {queue}.airline_agent_dispatches d USING (workspace, run_id)
            WHERE j.workspace=%s AND j.request_id=ANY(%s)
            GROUP BY j.sequence, r.sequence ORDER BY j.sequence
            """).format(queue=sql.Identifier(self.cluster.queue_schema)),
            (self.metadata["workspace"] + suffix, list(job_keys)))

    def check_backlog_and_lock(self):
        import psycopg
        from support_workbench.airline_postgres import _lock_key

        turn = str(uuid4())
        start = self.lock_log.stat().st_size
        with ThreadPoolExecutor(max_workers=1) as pool, \
                psycopg.connect(self.cluster.admin_dsn, autocommit=True) as observer:
            with psycopg.connect(self.cluster.dsn) as locker:
                locker.execute("SELECT pg_advisory_xact_lock(%s)", (_lock_key(self.cluster.queue_schema),))
                pending = pool.submit(self.enqueue, turn)

                def advisory_wait_seen():
                    if pending.done():
                        pending.result()
                        raise local.ReplayError("enqueue_completed_before_lock_release")
                    return observer.execute("""SELECT EXISTS(SELECT 1 FROM pg_stat_activity
                        WHERE usename=%s AND wait_event_type='Lock' AND wait_event='advisory'
                              AND %s=ANY(pg_blocking_pids(pid)))""",
                        (self.cluster.app_role, locker.info.backend_pid)).fetchone()[0]

                self.wait_for(advisory_wait_seen, seconds=1.5, code="queue_lock_wait_not_seen_in_postgres")
                time.sleep(.12)
                require(not pending.done(), "controlled_wait_did_not_block_enqueue")
            pending.result(timeout=4)
        measured = self.lock_metrics(start)["advisory"]
        self.record("postgres_logs_observed_queue_lock_duration",
                    measured["count"] >= 1 and measured["max_ms"] >= 100)

        def pending_age():
            from psycopg import sql

            return self.sql(sql.SQL("""SELECT (extract(epoch FROM clock_timestamp()) - r.started_at) * 1000
                FROM {queue}.airline_agent_runs r JOIN {queue}.airline_queue_jobs j USING (workspace,run_id)
                WHERE j.workspace=%s AND j.request_id=%s AND j.state='queued'""").format(
                queue=sql.Identifier(self.cluster.queue_schema)),
                (self.metadata["workspace"] + "-aftersales", turn))

        observation = []

        def alert():
            observation[:] = pending_age()
            return bool(observation and observation[0][0] >= BACKLOG_THRESHOLD_MS)

        self.wait_for(alert, seconds=3, code="queue_backlog_threshold_not_reached")
        age = round(float(observation[0][0]), 3)
        self.record("backlog_probe_fires_with_queued_turn")
        self.record("backlog_probe_clears_after_worker_drains",
                    self.once("backlog-recovery")["status"] == "processed" and not pending_age()
                    and self.http("GET", f"/aftersales-runs/{turn}", actor=ANALYSIS_OWNER)["state"] == "answer")
        self.report["controlled_checks"] = {
            "postgres_advisory_wait": measured,
            "queue_alert": {"turn_id": turn, "threshold_ms": BACKLOG_THRESHOLD_MS, "observed_ms": age,
                            "fired": True, "cleared": True},
        }

    def prepare_competing_quotes(self):
        query = urlencode(TARGET)
        value = self.http("GET", f"/reservations/{ORDER}/aftersales-comparison?{query}", actor=self.actor)
        cancellation = value["cancellation"]
        require(cancellation["refund_cents"] == 90000 and cancellation["payment_id"] == PAYMENT,
                "unexpected_refund_seed")
        quotes = []
        for index in range(2):
            selected = self.http("POST", f"/reservations/{ORDER}/cancellation-selection", {
                "reason": TARGET["reason"], "reservation_version": cancellation["reservation_version"],
                "selection_key": f"mixed-cancellation-{index}",
            }, actor=self.actor)["quote"]
            self.http("POST", f"/quotes/{selected['quote_id']}/confirm", {"digest": selected["digest"]},
                      actor=self.actor)
            quotes.append(selected)
        self.record("competing_quotes_separately_confirmed_at_same_order_version",
                    quotes[0]["quote_id"] != quotes[1]["quote_id"]
                    and quotes[0]["proposal"]["read_versions"] == quotes[1]["proposal"]["read_versions"])
        return quotes

    def submit(self, index, quote):
        body = {"digest": quote["digest"], "idempotency_key": f"mixed-submit-{index}"}
        headers = {"Authorization": "Bearer " + self.tokens["operator"], "Content-Type": "application/json"}
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=6)
        try:
            conn.request("POST", f"/quotes/{quote['quote_id']}/submit", json.dumps(body), headers)
            reply = conn.getresponse()
            response = json.loads(reply.read(1_000_001))
            return reply.status, response
        finally:
            conn.close()

    def analysis(self, turn, fixed):
        began = time.monotonic()
        self.enqueue(turn)
        enqueue_ms = (time.monotonic() - began) * 1000
        calls = 0
        deadline = time.monotonic() + 22
        while time.monotonic() < deadline:
            result = self.http("GET", f"/aftersales-runs/{turn}", actor=ANALYSIS_OWNER)
            calls += 1
            if result["state"] == "answer":
                require(result["comparison"] == fixed, "concurrent_analysis_differed_from_fixed")
                tools = [step["tool"] for step in result["trace"]]
                require({"preview_change", "check_cancellation"} <= set(tools)
                        and result["counters"] == {"model_calls": len(tools) + 1, "tool_calls": len(tools)},
                        "concurrent_analysis_tool_trace_invalid")
                return {"polls": calls, "enqueue_ms": enqueue_ms, "tools": tools}
            require(result["state"] in {"queued", "running"}, "concurrent_analysis_stopped")
            time.sleep(.2)
        raise local.ReplayError("concurrent_analysis_timeout")

    def consultation_and_pdf(self, original):
        turn_id = str(uuid4())
        began = time.monotonic()
        answer = self.http("POST", "/consultations",
                           {"conversation_id": None, "turn_id": turn_id, "text": POLICY_QUESTION}, actor=self.actor)
        consultation_ms = (time.monotonic() - began) * 1000
        refs = answer["turns"][-1]["citations"]
        require({(ref["source_id"], ref["version"], ref["page"]) for ref in refs}
                == {("caac-passenger-service", "2021-03", 6), ("caac-passenger-service", "2021-03", 7)},
                "mixed_citation_mismatch")
        conversation = answer["conversation_id"]
        path = f"/consultations/{conversation}/documents/caac-passenger-service/2021-03"
        began = time.monotonic()
        document = self.original_pdf(path)
        document_ms = (time.monotonic() - began) * 1000
        require(document == original, "mixed_original_pdf_changed")
        return {"conversation_id": conversation, "turn_id": turn_id, "consultation_ms": consultation_ms,
                "original_ms": document_ms}

    def booking_snapshot(self):
        from psycopg import sql

        rows = self.sql(sql.SQL("""SELECT kind,entity_id,version,data_json FROM {}.airline_entities
            WHERE workspace=%s AND kind=ANY(%s) ORDER BY kind,entity_id""").format(
            sql.Identifier(self.cluster.business_schema)),
            (self.metadata["workspace"], ["reservation", "flight", "profile", "receipt", "ledger"]))
        return {(kind, entity): (version, json.loads(data)) for kind, entity, version, data in rows}

    def analysis_reference(self):
        from psycopg import sql
        from support_workbench.airline.cancellation import _evidence

        reference = self.http("GET", f"/reservations/{ANALYSIS_ORDER}/aftersales-comparison?"
                              + urlencode(ANALYSIS_TARGET), actor=ANALYSIS_OWNER)
        if reference["cancellation"]["status"] == "needs_review":
            policy, = self.sql(sql.SQL("""SELECT data_json FROM {}.airline_entities
                WHERE workspace=%s AND kind='policy' AND entity_id='active'""").format(
                sql.Identifier(self.cluster.business_schema)), (self.metadata["workspace"],))
            reference["cancellation"]["evidence"] = _evidence({"data": json.loads(policy[0])})
        return reference

    def check_booking(self, before, audit, submissions):
        responses = [value for _, _, _, value in submissions]
        receipts = [body for status, body in responses if status == 200]
        changes = [body for body in receipts if body.get("replayed") is False]
        stale = [body for status, body in responses if status == 409]
        self.record("competing_quotes_and_retries_create_one_receipt",
                    len(changes) == 1 and len(receipts) == len(stale) == 3
                    and all(body == {**changes[0], "replayed": body["replayed"]} for body in receipts)
                    and all(body["detail"] == "stale_quote" for body in stale))
        receipt = changes[0]
        key = receipt["receipt_id"]
        owner = receipt["owner_id"]
        after = self.booking_snapshot()
        order_key, inventory_key, profile_key = (("reservation", ORDER), ("flight", ORIGINAL_FLIGHT),
                                                ("profile", owner))
        self.record("only_target_order_inventory_and_profile_changed",
                    set(before) <= set(after)
                    and {kind for kind, value in before.items() if after[kind] != value}
                    == {order_key, inventory_key, profile_key}
                    and set(after) - set(before) == {("receipt", key), ("ledger", key)}
                    and all(after[item][0] == before[item][0] + 1
                            for item in (order_key, inventory_key, profile_key)))
        order = after[order_key][1]
        old_order = before[order_key][1]
        seat_change = (after[inventory_key][1]["available_seats"]["business"]
                       - before[inventory_key][1]["available_seats"]["business"])
        balance_change = (after[profile_key][1]["payment_methods"][PAYMENT]["amount"]
                          - before[profile_key][1]["payment_methods"][PAYMENT]["amount"])
        ledger = after["ledger", key][1]
        new_audit = self.audit_rows()
        commits = [row for event, row in new_audit.items() if event not in audit and row[1] == "booking_committed"]
        self.record("balances_inventory_and_single_audit_match_the_receipt",
                    order == {**old_order, "status": "cancelled", "cancellation_reason": TARGET["reason"],
                              "payment_history": old_order["payment_history"] + [{"payment_id": PAYMENT, "amount": -900}]}
                    and seat_change == 1 and balance_change == 900
                    and after["receipt", key][1] == receipt and receipt["signed_delta_cents"] == -90000
                    and ledger["signed_amount_cents"] == -90000 and ledger["payment_id"] == PAYMENT
                    and ledger["external_payment_executed"] is False and len(commits) == 1
                    and json.loads(commits[0][2])["receipt_id"] == key
                    and self.http("GET", f"/receipts/{key}", actor=self.actor) == receipt)
        self.report["booking"] = {"changed_reservation": ORDER, "receipt_id": key, "receipt_rows_added": 1,
                                  "ledger_rows_added": 1, "booking_commits": 1, "replayed_submissions": 2,
                                  "stale_submissions": len(stale), "gift_card_balance_delta_cents": 90000,
                                  "released_seats": seat_change}

    def mixed_burst(self):
        quotes = self.prepare_competing_quotes()
        fixed = self.analysis_reference()
        before, audit = self.booking_snapshot(), self.audit_rows()
        workers = [self.spawn(f"mixed-worker-{index}", self.cli("worker", "--loop", "--poll-seconds", ".1",
                    "--lease-seconds", "10", "--worker-id", f"mixed-worker-{index}")) for index in range(2)]

        def ready():
            require(all(child.process.poll() is None for child in workers), "mixed_worker_exited_before_ready")
            return all(any(row.get("status") == "worker-ready" for row in child.messages()) for child in workers)

        self.wait_for(ready, seconds=12, code="mixed_workers_not_ready")

        self.job_command("mixed-parser-enqueue", "enqueue", "--job-key", PARSER_JOB)
        lock_start = self.lock_log.stat().st_size
        parser = self.spawn("mixed-real-parser", [JOBS_CLI, "worker", "--state", self.state, "--once",
                            "--mineru", self.mineru, "--lease-seconds", "8"])
        self.wait_for(lambda: self.queue_facts(PARSER_JOB)["state"] == "leased",
                      seconds=10, code="mixed_parser_did_not_claim")
        turns = [str(uuid4()) for _ in range(8)]
        original = (self.corpus / "caac-passenger-service/2021-03/original.pdf").read_bytes()

        def timed(fn, *args):
            tick, started_at = time.monotonic(), time.time()
            value = fn(*args)
            return started_at, time.time(), (time.monotonic() - tick) * 1000, value

        with ThreadPoolExecutor(max_workers=CLIENTS) as clients:
            started = time.monotonic()
            traffic = {"consultation_and_pdf": [], "aftersales": [], "submission": []}
            for index in range(12):
                traffic["consultation_and_pdf"].append(clients.submit(timed, self.consultation_and_pdf, original))
                if index < len(turns):
                    traffic["aftersales"].append(clients.submit(timed, self.analysis, turns[index], fixed))
                if index < 6:
                    side = index % 2
                    traffic["submission"].append(clients.submit(timed, self.submit, side, quotes[side]))
            results = {kind: [future.result() for future in futures] for kind, futures in traffic.items()}
            elapsed = time.monotonic() - started
        parser.wait(timeout=50)
        lock_end = self.lock_log.stat().st_size
        for worker in workers:
            worker.stop()

        rows = self.queue_timestamps(turns, "-aftersales")
        self.record("aftersales_jobs_finish_once_across_two_workers",
                    len(rows) == len(turns) and {row[3] for row in rows} == {"mixed-worker-0", "mixed-worker-1"}
                    and all(row[1:3] == ("finished", 1) and row[4] <= row[5] <= row[6] for row in rows))
        self.record("all_consultations_keep_original_pdf_and_distinct_history",
                    len({sample[3]["conversation_id"] for sample in results["consultation_and_pdf"]}) == 12)
        pdf = self.job_command("mixed-parser-status", "status", "--job-key", PARSER_JOB)
        pdf_row, = self.queue_timestamps([PARSER_JOB], "-pdf-import")
        self.record("actual_parser_finishes_in_private_candidate", pdf["state"] == "completed"
                    and pdf["parse_dispatches"] == 1 and pdf["result"]["pages"] == 22
                    and pdf["queue_wait_ms"] >= 0 and pdf_row[7] <= pdf_row[8])
        self.assert_catalog()
        overlaps = {kind: sum(start <= pdf_row[8] and end >= pdf_row[7] for start, end, _, _ in values)
                    for kind, values in results.items()}
        self.record("all_three_traffic_types_overlap_actual_parse_dispatch",
                    all(count > 0 for count in overlaps.values()))
        count = sum(len(values) for values in results.values())
        self.report["mixed"] = {
            "client_concurrency_cap": CLIENTS,
            "client_flow_count": count,
            "client_flow_elapsed_seconds": round(elapsed, 3),
            "client_flows_per_second": round(count / elapsed, 3),
            "client_flow_latency": {kind: stats([row[2] for row in values]) for kind, values in results.items()},
            "http_segment_latency": {
                "consultations": stats([row[3]["consultation_ms"] for row in results["consultation_and_pdf"]]),
                "original_pdf_reads": stats([row[3]["original_ms"] for row in results["consultation_and_pdf"]]),
                "aftersales_enqueue": stats([row[3]["enqueue_ms"] for row in results["aftersales"]]),
            },
            "aftersales_read_polls": sum(sample[3]["polls"] for sample in results["aftersales"]),
            "aftersales_tool_paths": [row[3]["tools"] for row in results["aftersales"]],
            "aftersales_queue_wait": stats([(row[5] - row[4]) * 1000 for row in rows]),
            "aftersales_db_end_to_end": stats([(row[6] - row[4]) * 1000 for row in rows]),
            "aftersales_runs": [{"turn_id": row[0], "worker_id": row[3],
                                 "queue_wait_ms": round((row[5] - row[4]) * 1000, 3)} for row in rows],
            "consultations": [{key: row[3][key] for key in ("conversation_id", "turn_id")}
                              for row in results["consultation_and_pdf"]],
            "parser": {"run_id": pdf["run_id"], "queue_wait_ms": pdf["queue_wait_ms"],
                       "dispatch_ms": round((pdf_row[8] - pdf_row[7]) * 1000, 3),
                       "overlapping_client_flows": overlaps},
            "postgres_lock_logging_threshold_ms": LOCK_LOG_THRESHOLD_MS,
            "postgres_lock_waits": self.lock_metrics(lock_start, lock_end),
        }
        self.check_booking(before, audit, results["submission"])

    def execute(self):
        self.stage = "initialize_isolated_postgresql"
        self.prepare_instance()
        self.enable_lock_logging()
        self.stage = "controlled_lock_and_backlog"
        self.check_backlog_and_lock()
        self.stage = "mixed_burst"
        self.mixed_burst()


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--mineru", required=True, type=Path)
    parser.add_argument("--corpus", default=CORPUS, type=Path)
    args = parser.parse_args()
    output = (ROOT / args.output).absolute()
    corpus = (ROOT / args.corpus).absolute()
    if (output.parent != ROOT / "evidence" or output.exists() or output.is_symlink()
            or not output.name.startswith("airline-postgres-mixed-") or not (corpus / "catalog.json").is_file()
            or not args.mineru.is_absolute() or not args.mineru.is_file()):
        parser.error("new mixed replay evidence directory, registered corpus and local MinerU executable required")
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", PORT))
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
                      "report": str(output / "report.json"), "failed_stage": replay.report.get("failed_stage"),
                      "safe_error_code": replay.report.get("safe_error_code")}))
    return int(replay.report["status"] != "passed")


if __name__ == "__main__":
    probe.configure_driver()
    raise SystemExit(main())
