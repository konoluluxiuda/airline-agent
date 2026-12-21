#!/usr/bin/env python3
"""Prepare, replay offline, or execute one explicitly approved V2 PostgreSQL case."""

from argparse import ArgumentParser
from contextlib import closing
import getpass
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import time
from urllib.parse import urlencode
import warnings

from airline_postgres_aftersales_replay import ROOT, START, Replay as FixtureReplay, browser_environment, source_hashes
from airline_postgres_replay import CLI, PYTHON, Child, environment, local, probe, require
from airline_refund_comparison_replay import ORDER


API_PORT = 18239
COMPARISON = "行程有变，帮我比较改到HAT204商务舱和直接取消，各退多少？"
FIELDS = {"flight_number": "HAT204", "cabin": "business", "reason": "change_of_plan"}
EXPECTED = {"missing": ["target_date"], "refund_cents": 90_000, "model_calls": 3, "tool_calls": 2}
CAPS = {"max_attempts": 10, "max_cost_microusd": 1_000_000}
KEY_PATTERN = re.compile(rb"sk-[A-Za-z0-9_-]{16,124}")
OFFLINE_KEY = b"sk-offline-pg-replay-0123456789"
_MOCK_WORKER = """
import json
import sys
from urllib.parse import urlsplit

import httpx
from airline_postgres_web import main
from support_workbench.airline.aftersales_live_provider import AftersalesLiveDeepSeekAdapter
from support_workbench.airline.aftersales_model import AftersalesFixture, tool_definitions
from support_workbench.airline.provider_store import MODEL

fixture = AftersalesFixture()
count = 0

def mock_send(request):
    global count
    endpoint = urlsplit(str(request.url))
    if endpoint.hostname != "api.deepseek.com" or endpoint.path != "/chat/completions":
        raise httpx.LocalProtocolError("mock_endpoint")
    if request.headers.get("authorization") != "Bearer sk-offline-pg-replay-0123456789":
        raise httpx.LocalProtocolError("mock_auth")
    body = json.loads(request.content)
    messages = []
    for message in body["messages"]:
        if message["role"] == "user":
            messages.append(message)
        elif message["content"].startswith("HOST TOOL FEEDBACK DATA "):
            feedback = json.loads(message["content"].split("\\n", 1)[1])
            messages.append({"role": "tool", "name": feedback["tool"], "content": feedback["result"]})
    action = fixture(messages, tool_definitions())
    count += 1
    return httpx.Response(200, json={
        "id": f"aftersales-pg-offline-{count}", "object": "chat.completion", "model": MODEL,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(action)},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
                  "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 100},
    })

AftersalesLiveDeepSeekAdapter._send_live = staticmethod(mock_send)
raise SystemExit(main())
"""


def plan(mode):
    return {
        "format": 1, "mode": mode, "provider_protocol": "aftersales-json-v2",
        "cases": 1, "requested_fields": FIELDS, "expected": EXPECTED,
        "budget": CAPS, "source_sha256": source_hashes(),
    }


def body(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def write_once(path, value):
    temporary = path.with_name("." + path.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(body(value))
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path, follow_symlinks=False)
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        temporary.unlink(missing_ok=True)


class ProviderChild(Child):
    """Deliver a single credential line to an owned worker without logging it."""

    def __init__(self, args, key, *, live, label="aftersales-one-shot-worker"):
        import threading

        self.label, self.lines, self.errors = label, [], []
        command = [str(PYTHON), *map(str, args)]
        env = environment()
        if not live:
            command = [str(PYTHON), "-c", _MOCK_WORKER, *map(str, args[1:])]
            env["PYTHONPATH"] = str(ROOT / "scripts") + os.pathsep + env["PYTHONPATH"]
        self.process = subprocess.Popen(command, cwd=ROOT, env=env, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        self.readers = []
        for stream, target in ((self.process.stdout, self.lines), (self.process.stderr, self.errors)):
            reader = threading.Thread(target=self._drain, args=(stream, target), daemon=True)
            reader.start()
            self.readers.append(reader)
        try:
            with self.process.stdin as stream:
                stream.write(key + b"\n")
        except BaseException:
            self.stop()
            raise

    @staticmethod
    def _drain(stream, target):
        # Retain only the known stdout envelope and a boolean marker for either
        # stream's other content. Never save subprocess exception text.
        with stream:
            for raw in stream:
                try:
                    value = json.loads(raw)
                except (ValueError, UnicodeError):
                    if not target:
                        target.append("diagnostic omitted")
                    continue
                if isinstance(value, dict) and value.get("status") in {"processed", "idle"}:
                    job = value.get("job")
                    state = job.get("state") if isinstance(job, dict) else None
                    target.append(json.dumps({"status": value["status"], "queue_result": state}))
                if (isinstance(value, dict) and value.get("status") == "worker-ready"
                        and value.get("provider_calls") == 0):
                    target.append('{"status":"worker-ready","provider_calls":0}')


class Replay(FixtureReplay):
    def __init__(self, output, *, live, key_reader):
        super().__init__(output, API_PORT)
        self.live, self.key_reader = live, key_reader
        self.worker_started = False
        self.report.update(
            stage="postgresql_queued_aftersales_v2_live_protocol", browser_executed=False,
            mode="real-pg-chromium-deepseek-v2" if live else "real-pg-chromium-mocked-v2-transport",
            remote_network_or_publication=live, remote_publication=False,
            limitations=["One simulated order and one browser conversation on a single local host.",
                         "Business results and ledger records are checked separately.",
                         "Provider costs use the ledger's estimate, not the provider invoice."],
        )

    def cli(self, command, *extra):
        return [CLI, command, "--state", self.state, "--postgres", "--agent-fixture",
                "--policy-index", "--aftersales-live", *extra]

    def start_api(self):
        super().start_api()
        caps = self.http("GET", "/agent-capabilities", actor=None)
        require(caps["aftersales_real_model_configured"] is True, "aftersales_live_mode_missing")

    def budget(self):
        from support_workbench.airline.provider_store import ProviderBudgetStore
        from support_workbench.airline_postgres_state import AFTERSALES_BUDGET_FILE, AFTERSALES_LIVE_BUDGET_CONFIG

        require(AFTERSALES_LIVE_BUDGET_CONFIG == CAPS, "live_budget_config_changed")
        return ProviderBudgetStore.check(self.state / AFTERSALES_BUDGET_FILE,
                                         workspace=self.metadata["workspace"], **CAPS)

    def worker(self):
        require(not self.worker_started, "one_shot_worker_already_started")
        require(self.pg_counts() == {"jobs": 1, "queue_dispatches": 0, "aftersales_dispatches": 0, "reviews": 0}
                and self.budget()["attempts_reserved"] == 0, "pre_dispatch_scope_changed")
        key = self.key_reader()
        require(isinstance(key, bytes) and KEY_PATTERN.fullmatch(key), "provider_key_invalid")
        self.worker_started = True
        child = ProviderChild(self.cli("worker", "--once", "--worker-id", "aftersales-live-replay",
                                       "--provider-key-stdin"), key, live=self.live)
        self.children.append(child)
        child.wait(timeout=70)
        values = child.messages()
        require(len(values) == 1 and values[0].get("status") == "processed", "one_shot_worker_did_not_process")
        self.report["worker_queue_result"] = values[0]["queue_result"]

    def assert_comparison(self, result, turn_id):
        comparison = result.get("comparison")
        self.report["run"] = {
            "run_id": turn_id, "state": result["state"], "stop_reason": result.get("stop_reason"),
            "counters": result.get("counters"), "trace": result.get("trace"),
        }
        require(result["state"] == "needs_info" and comparison is not None, "analysis_did_not_deliver_both_branches")
        fixed = self.http("GET", f"/reservations/{ORDER}/aftersales-comparison?{urlencode(FIELDS)}", actor=self.actor)
        self.record("fixed_comparison_matches_v2",
                    comparison == fixed and fixed["change"]["status"] == "needs_info"
                    and fixed["change"]["missing"] == EXPECTED["missing"]
                    and fixed["cancellation"]["status"] == "available"
                    and fixed["cancellation"]["refund_cents"] == EXPECTED["refund_cents"])
        self.report["run"]["missing"] = EXPECTED["missing"]
        self.report["run"]["refund_cents"] = EXPECTED["refund_cents"]
        self.record("both_read_only_tools_ran_before_delivery",
                    result["protocol"] == "aftersales-json-v2"
                    and result["provider_mode"] == "postgres-worker-v2-live"
                    and result["counters"] == {"model_calls": EXPECTED["model_calls"], "tool_calls": EXPECTED["tool_calls"]}
                    and {step["tool"] for step in result["trace"]} == {"preview_change", "check_cancellation"}
                    and [step["model_step"] for step in result["trace"]] == [1, 2])

    def browser_case(self):
        from playwright.sync_api import expect, sync_playwright

        origin = f"http://127.0.0.1:{self.port}"
        submissions, errors, outside = [], [], []
        with browser_environment() as env, sync_playwright() as playwright, \
                playwright.chromium.launch(headless=True, env=env) as browser:
            context = browser.new_context()

            def intercept(route):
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

            context.route("**/*", intercept)
            page = context.new_page()
            page.set_default_timeout(8000)
            page.on("pageerror", lambda _error: errors.append(True))

            def login():
                page.locator("#token").fill(self.tokens[self.actor])
                page.locator("#loginForm button[type=submit]").click()
                expect(page.locator("#identity")).to_contain_text("旅客")
                page.locator("#reservationSelect").select_option(ORDER)
                expect(page.locator("#reservationDetails")).to_contain_text("2024-05-21")

            def send(text):
                page.get_by_role("textbox", name="改签消息").fill(text)
                page.get_by_role("button", name="发送", exact=True).click()

            page.goto(origin, wait_until="networkidle")
            login()
            send(COMPARISON)
            log = page.get_by_role("log")
            expect(log).to_contain_text("退改分析结果待核对")
            request, = submissions
            turn_id = request.pop("turn_key")
            self.record("browser_lost_reply_after_api_only_queued", request == FIELDS
                        and self.value(turn_id)["state"] == "queued" and self.budget()["attempts_reserved"] == 0)
            self.http("GET", f"/aftersales-runs/{turn_id}", actor="traveler-charge", expected=403)
            self.record("cross_owner_read_rejected")
            self.api.stop()
            self.start_api()
            self.record("api_restart_preserves_original_queued_turn", self.value(turn_id)["state"] == "queued")
            self.stage = "worker_dispatched"
            self.worker()
            result = self.value(turn_id)
            self.assert_comparison(result, turn_id)
            self.stage = "browser_restarted_and_readback"
            self.api.stop()
            self.start_api()
            page.reload(wait_until="networkidle")
            login()
            send(f"查看退改分析 {turn_id}")
            expect(log).to_contain_text("900.00")
            expect(log).to_contain_text("目标出发日期")
            self.record("original_turn_read_back_without_another_submission",
                        len(submissions) == 1 and self.value(turn_id) == result and not errors and not outside)
            self.report["browser_executed"] = True

    def dispatches(self):
        from psycopg import sql

        statement = sql.SQL("SELECT model_step,state,dispatch_id,attempt_id FROM {}.airline_aftersales_dispatches "
                            "WHERE workspace=%s ORDER BY model_step").format(sql.Identifier(self.cluster.business_schema))
        return self.sql(statement, (self.metadata["workspace"],))

    def accounting(self):
        from support_workbench.airline.provider_store import estimate_microusd
        from support_workbench.airline_postgres_state import AFTERSALES_BUDGET_FILE

        budget = self.budget()
        self.report["provider_attempts_upper_bound"] = budget["attempts_reserved"]
        self.report["simulated_provider_attempts"] = 0 if self.live else budget["attempts_reserved"]
        keys = (*CAPS, "attempts_reserved", "settled_attempts", "settled_estimate_microusd",
                "unresolved_reserved_microusd", "pending_attempts", "unknown_attempts")
        self.report["provider_budget"] = {key: budget[key] for key in keys}
        ledger = (self.state / AFTERSALES_BUDGET_FILE).as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(ledger, uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            attempts = connection.execute(
                "SELECT dispatch_id,attempt_id,state,charged_microusd,reserved_microusd,"
                "input_tokens,output_tokens,cached_input_tokens,outcome,reason "
                "FROM airline_provider_attempts ORDER BY sequence"
            ).fetchall()
        pg = {(dispatch, attempt): (step, state) for step, state, dispatch, attempt in self.dispatches()}
        rows = []
        settled = held = 0
        for attempt in attempts:
            pair = (attempt["dispatch_id"], attempt["attempt_id"])
            step, pg_state = pg.get(pair, (None, None))
            usage = {field: attempt[field] for field in ("input_tokens", "output_tokens", "cached_input_tokens")}
            if attempt["state"] == "settled":
                cost = estimate_microusd(**usage)
                settled += cost
            else:
                usage = None
                cost = attempt["reserved_microusd"]
                held += cost
            rows.append({
                "dispatch_id": pair[0], "attempt_id": pair[1], "model_step": step,
                "dispatch_state": pg_state, "attempt_state": attempt["state"], "usage": usage,
                "recomputed_microusd": cost, "charged_microusd": attempt["charged_microusd"],
                "outcome": attempt["outcome"], "reason": attempt["reason"],
            })
        self.report["provider_attempts"] = rows
        self.report["provider_dispatches"] = [
            {"dispatch_id": pair[0], "attempt_id": pair[1], "model_step": step, "state": state}
            for pair, (step, state) in pg.items()
        ]
        require(budget["attempts_reserved"] == len(rows)
                and settled == budget["settled_estimate_microusd"] and held == budget["unresolved_reserved_microusd"]
                and all(row["recomputed_microusd"] == row["charged_microusd"] for row in rows),
                "provider_ledger_recomputation_mismatch")
        self.report["provider_accounting_available"] = True
        return budget

    def execute(self):
        self.stage = "new_cluster_and_initialization"
        self.cluster.start()
        require(not self.state.exists(), "new_state_collision")
        init = self.spawn("init", self.cli("init", "--config", self.cluster.app_config,
                                          "--provision-config", self.cluster.setup_config))
        self.state_owned = True
        init.wait(timeout=60)
        self.metadata = json.loads((self.state / "postgres-agent-state.json").read_bytes())
        credentials = json.loads((self.state / "credentials.json").read_bytes())
        self.tokens = {name: account["token"] for name, account in credentials["accounts"].items()}
        self.cluster.setup_config.unlink()
        self.cluster.app_config.unlink()
        before, audit = self.protected(), self.audit_rows()
        self.record("live_instance_has_empty_isolated_ledger_and_full_seed",
                    self.metadata["aftersales_provider"] == "deepseek-v2"
                    and self.budget()["attempts_reserved"] == 0
                    and before["reservation"]["rows"] == 2000 and before["flight"]["rows"] == 9000)
        self.stage = "browser_enqueue"
        self.start_api()
        self.browser_case()
        self.stage = "dispatch_ledger_and_business_verification"
        budget = self.accounting()
        dispatches = self.dispatches()
        counts = self.pg_counts()
        self.record("one_queue_claim_and_three_settled_provider_dispatches",
                    counts == {"jobs": 1, "queue_dispatches": 1, "aftersales_dispatches": 3, "reviews": 0}
                    and [tuple(row[:2]) for row in dispatches] == [(1, "received"), (2, "received"), (3, "received")]
                    and len({row[2] for row in dispatches}) == len({row[3] for row in dispatches}) == 3
                    and all(row[3] for row in dispatches)
                    and {row[2:] for row in dispatches} == {
                        (row["dispatch_id"], row["attempt_id"]) for row in self.report["provider_attempts"]
                        if row["attempt_state"] == "settled" and row["outcome"] == "received"
                    }
                    and budget["attempts_reserved"] == budget["settled_attempts"] == 3
                    and budget["unresolved_reserved_microusd"] == 0)
        if self.live:
            self.report["provider_calls"] = 3
        self.record("order_inventory_payments_and_booking_audit_unchanged",
                    before == self.protected() and audit == self.audit_rows())
        self.report["pg_counts"] = counts


def key_from_input(*, pipe):
    if pipe:
        require(not sys.stdin.isatty(), "provider_key_input_must_be_private_pipe")
        raw = sys.stdin.buffer.readline(133).rstrip(b"\r\n")
    else:
        require(sys.stdin.isatty(), "provider_key_input_requires_terminal_or_pipe_flag")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            raw = getpass.getpass("DeepSeek API key (hidden): ").encode("ascii")
    require(KEY_PATTERN.fullmatch(raw), "provider_key_invalid")
    return raw


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--offline", action="store_true", help="run the live worker protocol through local mock transport")
    actions.add_argument("--live", action="store_true", help="execute the prepared plan once")
    parser.add_argument("--approve")
    parser.add_argument("--provider-key-stdin", action="store_true")
    args = parser.parse_args(argv)
    output = (ROOT / args.output).absolute()
    if (output.parent != ROOT / "evidence" or output.resolve() != output
            or not output.name.startswith("airline-aftersales-postgres-live-")
            or args.live != bool(args.approve) or args.provider_key_stdin and not args.live):
        parser.error("new dedicated evidence directory and matching explicit execution flags required")
    expected = plan("offline" if args.offline else "live")
    digest = local.digest(body(expected))
    if not args.live:
        output.mkdir(mode=0o700)
        write_once(output / "plan.json", expected)
    else:
        from support_workbench.airline_postgres_state import _private_bytes

        require(output.stat().st_mode & 0o777 == 0o700 and _private_bytes(output / "plan.json") == body(expected)
                and digest == args.approve, "approved_plan_mismatch")
    if not args.live and not args.offline:
        print(json.dumps({"status": "prepared", "approval": digest, "provider_calls": 0}))
        return 0
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", API_PORT))
    write_once(output / "claim.json", {"approval": digest, "mode": expected["mode"]})
    replay = Replay(output, live=args.live, key_reader=(
        lambda: key_from_input(pipe=args.provider_key_stdin)) if args.live else (lambda: OFFLINE_KEY))
    began = time.monotonic()
    try:
        replay.execute()
        replay.report["status"] = "passed"
    except (Exception, KeyboardInterrupt) as error:
        replay.report.update(status="failed", failed_stage=replay.stage, error_type=type(error).__name__)
        if isinstance(error, local.ReplayError):
            replay.report["safe_error_code"] = str(error)
    finally:
        if replay.worker_started:
            if args.live and replay.report["status"] != "passed":
                replay.report["provider_calls"] = None
            for child in replay.children:
                if child.label == "aftersales-one-shot-worker":
                    try:
                        child.stop()
                    except Exception:
                        replay.report.update(status="failed", worker_cleanup_error="worker_stop_failed")
            try:
                replay.accounting()
            except Exception as error:
                replay.report.update(status="failed", provider_accounting_available=False,
                                     accounting_error_type=type(error).__name__)
                if args.live:
                    replay.report["provider_calls"] = None
        try:
            replay.cleanup(replay.report["status"] == "passed")
        except Exception:
            replay.report.update(status="failed", cleanup_error="owned_resource_cleanup_failed")
        replay.report["sources_unchanged_during_execution"] = expected["source_sha256"] == source_hashes()
        if not replay.report["sources_unchanged_during_execution"]:
            replay.report["status"] = "failed"
        replay.report["seconds"] = round(time.monotonic() - began, 3)
        write_once(output / "report.json", replay.report)
    print(json.dumps({"status": replay.report["status"], "checks": len(replay.checks),
                      "provider_calls": replay.report["provider_calls"], "report": str(output / "report.json"),
                      "failed_stage": replay.report.get("failed_stage")}))
    return int(replay.report["status"] != "passed")


if __name__ == "__main__":
    probe.configure_driver()
    raise SystemExit(main())
