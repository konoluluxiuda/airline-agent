#!/usr/bin/env python3
"""Verify the queued Chinese aftersales path with a fresh local PostgreSQL instance."""

from argparse import ArgumentParser
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import socket
import time
from urllib.parse import urlencode
from uuid import uuid4

from airline_postgres_replay import ROOT, Replay as PostgresReplay, local, require
from airline_refund_comparison_replay import COMPARISON, ORDER


START = f"/reservations/{ORDER}/aftersales-runs"
TARGET = {"target_date": "2024-05-16", "flight_number": "HAT204", "cabin": "business",
          "reason": "change_of_plan"}
API_PORT = 18238


@contextmanager
def browser_environment():
    from airline_chinese_chat_replay import child_environment

    name = "PLAYWRIGHT_BROWSERS_PATH"
    previous = os.environ.get(name)
    environment = child_environment()
    os.environ[name] = environment[name]
    try:
        yield environment
    finally:
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous


class Replay(PostgresReplay):
    actor = "traveler-refund"

    def __init__(self, output, port):
        super().__init__(output, port)
        self.report.update(
            stage="postgresql_queued_aftersales",
            mode="loopback-chinese-web-postgresql-separate-worker-v2-local-fixture",
            limitations=[
                "Single host with local PostgreSQL and an independent worker process.",
                "V2 protocol is exercised through its local fixture transport.",
                "This replay compares and reads results without submitting a booking or a review.",
            ],
        )

    def cli(self, command, *extra):
        return super().cli(command, "--aftersales-fixture", *extra)

    def start_api(self):
        super().start_api()
        caps = self.http("GET", "/agent-capabilities", actor=None)
        require(caps["aftersales_agent"] is True and caps["manual_review"] is True
                and caps["aftersales_execution_mode"] == "durable-queue-postgresql",
                "chinese_aftersales_or_manual_review_disabled")

    def pg_counts(self):
        from psycopg import sql

        base = self.metadata["workspace"]
        counts = {}
        for schema, table, name, workspace in (
            (self.cluster.queue_schema, "airline_queue_jobs", "jobs", base + "-aftersales"),
            (self.cluster.queue_schema, "airline_agent_dispatches", "queue_dispatches", base + "-aftersales"),
            (self.cluster.business_schema, "airline_aftersales_dispatches", "aftersales_dispatches", base),
            (self.cluster.business_schema, "airline_review_tasks", "reviews", base),
        ):
            query = sql.SQL("SELECT count(*) FROM {}.{} WHERE workspace = %s").format(
                sql.Identifier(schema), sql.Identifier(table))
            counts[name] = self.sql(query, (workspace,))[0][0]
        return counts

    def asset(self, path, expected):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            body = response.read(1_000_001)
            return response.status == 200 and len(body) <= 1_000_000 and expected in body
        finally:
            connection.close()

    def value(self, run_id):
        return self.http("GET", f"/aftersales-runs/{run_id}", actor=self.actor)

    def check_lease_expiry(self):
        from support_workbench.airline.agent_store import AgentStoreError
        from support_workbench.airline_postgres import PostgresQueueStore

        store = PostgresQueueStore(self.cluster.dsn, self.cluster.queue_schema)
        workspace = self.metadata["workspace"] + "-aftersales"

        turn = str(uuid4())
        self.http("POST", START, {"turn_key": turn, **TARGET}, actor=self.actor)
        early_claim = store.claim(workspace, "crashed-before-dispatch", lease_seconds=1)
        self.record("claimed_turn_is_readable_as_running", self.value(turn)["state"] == "running")
        self.wait_for(lambda: store.reap(workspace)["requeued"] == 1,
                      seconds=4, code="unstarted_aftersales_lease_not_requeued")
        self.record("lease_can_be_reclaimed_before_dispatch",
                    self.value(turn)["state"] == "queued"
                    and self.once("reclaimed-worker")["job"]["queue"]["generation"] == early_claim["generation"] + 1)
        self.assert_result(self.value(turn), source="reclaimed")

        turn = str(uuid4())
        self.http("POST", START, {"turn_key": turn, **TARGET}, actor=self.actor)
        claim = store.claim(workspace, "crashed-after-reserve", lease_seconds=2)
        with store.bound(claim):
            dispatch = store.reserve(workspace, claim["actor_id"], claim["run_id"], "model")
        self.wait_for(lambda: store.reap(workspace)["unknown"] == 1,
                      seconds=5, code="dispatched_aftersales_lease_not_unknown")
        self.record("lost_reserved_dispatch_stays_unknown_and_is_not_replayed",
                    self.value(turn)["state"] == "stopped" and self.once("unknown-worker")["status"] == "idle")
        try:
            with store.bound(claim):
                store.complete(workspace, claim["actor_id"], claim["run_id"], dispatch, {})
        except AgentStoreError as error:
            self.record("expired_worker_cannot_publish_late_feedback",
                        getattr(error, "code", None) in {"run_not_active", "lease_lost"})
        else:
            self.record("expired_worker_cannot_publish_late_feedback", False)

    def assert_result(self, result, *, source):
        require(result["state"] == "answer" and result["counters"] == {"model_calls": 3, "tool_calls": 2}
                and {step["tool"] for step in result["trace"]} == {"preview_change", "check_cancellation"}
                and [step["model_step"] for step in result["trace"]] == [1, 2],
                "terminal_comparison_missing_persisted_trace")
        fixed = self.http("GET", f"/reservations/{ORDER}/aftersales-comparison?{urlencode(TARGET)}",
                          actor=self.actor)
        self.record(f"{source}_terminal_result_matches_fixed_comparison",
                    result["comparison"] == fixed and fixed["cancellation"]["refund_cents"] == 90000
                    and fixed["change"]["delta_cents"] == -64300)
        self.cases.append({"source": source, "run_id": result["run_id"], "state": result["state"],
                           "trace": result["trace"], "counters": result["counters"],
                           "refund_cents": fixed["cancellation"]["refund_cents"],
                           "change_delta_cents": fixed["change"]["delta_cents"]})

    def browser_case(self):
        from playwright.sync_api import expect, sync_playwright

        origin = f"http://127.0.0.1:{self.port}"
        submissions = []
        page_errors = []
        outside = []

        with browser_environment() as environment, sync_playwright() as playwright, \
                playwright.chromium.launch(headless=True, env=environment) as browser:
            context = browser.new_context()

            def route_request(route):
                request = route.request
                if not request.url.startswith(origin + "/"):
                    outside.append(True)
                    route.abort()
                elif request.method == "POST" and request.url == origin + START:
                    submissions.append(request.post_data_json)
                    response = route.fetch(max_redirects=0)
                    require(response.ok and response.json()["state"] == "queued", "browser_enqueue_failed")
                    route.abort()
                else:
                    route.continue_()

            context.route("**/*", route_request)
            page = context.new_page()
            page.set_default_timeout(8000)
            page.on("pageerror", lambda _error: page_errors.append(True))

            def login():
                page.locator("#token").fill(self.tokens[self.actor])
                page.locator("#loginForm button[type=submit]").click()
                expect(page.locator("#identity")).to_contain_text("旅客")
                page.locator("#reservationSelect").select_option(ORDER)
                expect(page.locator("#reservationDetails")).to_contain_text("2024-05-21")

            def post(text):
                page.get_by_role("textbox", name="改签消息").fill(text)
                page.get_by_role("button", name="发送", exact=True).click()

            page.goto(origin, wait_until="networkidle")
            login()
            post(COMPARISON)
            log = page.get_by_role("log")
            expect(log).to_contain_text("退改分析结果待核对")
            sent, = submissions
            run_id = sent["turn_key"]
            self.record("lost_browser_post_reply_preserves_queued_turn_id",
                        self.value(run_id)["state"] == "queued"
                        and {key: sent[key] for key in TARGET} == TARGET)
            self.api.stop()
            self.start_api()
            self.record("api_restart_preserves_queued_turn_id", self.value(run_id)["state"] == "queued")
            self.record("independent_worker_processes_the_queued_turn", self.once("browser-worker")["status"] == "processed")
            result = self.value(run_id)
            self.assert_result(result, source="browser")
            self.api.stop()
            self.start_api()
            page.reload(wait_until="networkidle")
            login()
            post(f"查看退改分析 {run_id}")
            expect(log).to_contain_text("643.00")
            expect(log).to_contain_text("900.00")
            self.record("refreshed_chinese_chat_reads_completed_run_without_resubmitting",
                        self.value(run_id) == result and len(submissions) == 1 and not page_errors and not outside)

    def execute(self, *, browser=False):
        self.stage = "new-cluster-and-aftersales-initialization"
        self.cluster.start()
        require(not self.state.exists(), "new_state_collision")
        init = self.spawn("init", self.cli("init", "--config", self.cluster.app_config,
                                          "--provision-config", self.cluster.setup_config))
        # The state name is a new UUID and the owned child is its only creator.
        # Remember ownership even if initialization fails midway.
        self.state_owned = True
        init.wait(timeout=60)
        self.metadata = json.loads((self.state / "postgres-agent-state.json").read_text())
        credentials = json.loads((self.state / "credentials.json").read_text())
        self.tokens = {name: value["token"] for name, value in credentials["accounts"].items()}
        self.cluster.setup_config.unlink()
        self.cluster.app_config.unlink()
        before = self.protected()
        initial_audit = self.audit_rows()
        self.record("isolated_postgresql_seed_loaded",
                    before["reservation"]["rows"] == 2000 and before["flight"]["rows"] == 9000)

        self.stage = "owner_scoped_enqueue_and_restart"
        self.start_api()
        self.record("chinese_chat_page_and_script_served",
                    self.asset("/", b"/assets/chat.js") and self.asset("/assets/chat.js", b"startAftersalesRun"))
        run_id = str(uuid4())
        request = {"turn_key": run_id, **TARGET}
        self.http("POST", START, request, actor=None, expected=401)
        self.http("POST", START, request, actor="viewer", expected=403)
        self.http("POST", START, request, actor="traveler-charge", expected=403)
        queued = self.http("POST", START, request, actor=self.actor)
        self.record("api_only_enqueues_before_a_worker_starts",
                    queued["state"] == "queued" and queued["run_id"] == run_id and self.pg_counts() == {
                        "jobs": 1, "queue_dispatches": 0, "aftersales_dispatches": 0, "reviews": 0,
                    })
        path = f"/aftersales-runs/{run_id}"
        self.http("GET", path, actor="traveler-charge", expected=403)
        self.http("GET", path, actor="viewer", expected=403)
        duplicate = self.http("POST", START, request, actor=self.actor)
        self.http("POST", START, {**request, "target_date": "2024-05-17"}, actor=self.actor, expected=409)
        self.record("same_turn_is_idempotent_and_different_input_is_rejected",
                    duplicate["run_id"] == run_id and self.pg_counts()["jobs"] == 1)

        self.api.stop()
        self.start_api()
        self.record("queued_result_readable_after_api_restart", self.value(run_id)["state"] == "queued")

        self.stage = "independent_worker_and_persistent_result"
        worker = self.once("aftersales-worker")
        self.record("independent_worker_reports_processing", worker["status"] == "processed")
        result = self.value(run_id)
        self.assert_result(result, source="http")
        self.record("queue_and_provider_dispatches_are_distinct",
                    self.pg_counts() == {"jobs": 1, "queue_dispatches": 1, "aftersales_dispatches": 3, "reviews": 0})
        self.api.stop()
        self.start_api()
        self.record("finished_result_readable_after_api_restart", self.value(run_id) == result)
        self.record("completed_turn_is_not_run_again", self.once("no-replay-worker")["status"] == "idle")

        self.stage = "lease_recovery"
        self.check_lease_expiry()

        if browser:
            self.stage = "browser_disconnect_and_readback"
            self.browser_case()

        self.stage = "protected_business_invariants"
        after = self.protected()
        self.record("comparison_keeps_orders_inventory_payments_and_booking_audit_unchanged",
                    before == after and initial_audit == self.audit_rows() and self.pg_counts()["reviews"] == 0)
        self.report["business_integrity"] = before
        self.report["pg_counts"] = self.pg_counts()
        self.report["browser_executed"] = browser


def source_hashes():
    paths = [
        Path(__file__).resolve(),
        *ROOT.glob("scripts/airline_postgres*.py"),
        *ROOT.glob("scripts/airline_aftersales*.py"),
        ROOT / "scripts/airline_discovery_agent.py", ROOT / "scripts/airline_flight_preferences.py",
        ROOT / "scripts/airline_flight_negotiation.py",
        *ROOT.glob("scripts/airline_chinese*.py"),
        *ROOT.glob("src/support_workbench/airline/*.py"),
        *ROOT.glob("src/support_workbench/airline_postgres*.py"),
        *ROOT.glob("src/support_workbench/airline_queue*.py"),
        *ROOT.glob("web/airline/*"),
        *ROOT.glob("web/airline-chinese/*"),
    ]
    return {str(path.relative_to(ROOT)): local.digest(path.read_bytes()) for path in sorted(set(paths)) if path.is_file()}


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--browser", action="store_true")
    args = parser.parse_args(argv)
    output = (ROOT / args.output).absolute()
    if (output.parent != ROOT / "evidence" or output.exists() or output.is_symlink()
            or not output.name.startswith("airline-aftersales-postgres-")):
        parser.error("new_aftersales_postgres_evidence_directory_required")
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", API_PORT))

    output.mkdir(mode=0o700)
    replay = Replay(output, API_PORT)
    hashes = source_hashes()
    began = time.monotonic()
    try:
        replay.execute(browser=args.browser)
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
        (output / "report.json").write_text(json.dumps(replay.report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": replay.report["status"], "checks": len(replay.checks), "provider_calls": 0,
                      "report": str(output / "report.json"), "failed_stage": replay.report.get("failed_stage")}))
    return int(replay.report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
