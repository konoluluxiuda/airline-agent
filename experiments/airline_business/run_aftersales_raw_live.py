#!/usr/bin/env python3
"""Run the two frozen Chinese entry challenges against real DeepSeek."""

from argparse import ArgumentParser
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
import time
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / name) for name in ("scripts", "src")]

from airline_postgres_aftersales_live_replay import ProviderChild, key_from_input
from airline_postgres_raw_input_replay import Replay, browser_environment, send_message, source_hashes
from airline_postgres_replay import probe, require
from run_aftersales_chinese_holdout import score
from support_workbench.airline.bootstrap import validate_sources
from support_workbench.airline.provider_store import estimate_microusd
from support_workbench.airline_postgres_state import AFTERSALES_BUDGET_FILE


SPEC = Path(__file__).with_name("aftersales_chinese_holdout")
CHALLENGES = ("ZH-AFTERSALES-07", "ZH-AFTERSALES-08")


class LiveReplay(Replay):
    def start_live_worker(self, key):
        command = self.cli("worker", "--loop", "--worker-id", "raw-live", "--provider-key-stdin")
        worker = ProviderChild(command, key, live=True, label="raw-live-worker")
        self.children.append(worker)
        self.wait_for(lambda: any(event["status"] == "worker-ready" for event in worker.messages()),
                      seconds=20, code="live_worker_not_ready")

    def bind_benchmark_traveler(self, owner_id):
        from psycopg import sql

        # Only this new disposable instance changes membership. It still uses the
        # ordinary traveler authentication and the benchmark's original orders.
        statement = sql.SQL("UPDATE {}.airline_members SET owner_id=%s "
                            "WHERE workspace=%s AND actor_id=%s AND role='traveler' "
                            "RETURNING role").format(sql.Identifier(self.cluster.business_schema))
        member = self.metadata["accounts"]["traveler"]["actor_id"]
        rows = self.sql(statement, (owner_id, self.metadata["workspace"], member), setup=True)
        require(rows == [("traveler",)], "benchmark_traveler_binding_failed")

    def account(self):
        from psycopg import sql

        budget = self.budget()
        with closing(sqlite3.connect(f"{(self.state / AFTERSALES_BUDGET_FILE).as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            attempts = [dict(row) for row in db.execute(
                "SELECT run_id,dispatch_id,attempt_id,state,charged_microusd,reserved_microusd,"
                "input_tokens,output_tokens,cached_input_tokens,outcome,reason "
                "FROM airline_provider_attempts ORDER BY sequence")]
        statement = sql.SQL("SELECT run_id,model_step,dispatch_id,attempt_id,state "
                            "FROM {}.airline_aftersales_dispatches WHERE workspace=%s").format(
                                sql.Identifier(self.cluster.business_schema))
        pg = {row[2]: (row[0], row[1], row[3], row[4])
              for row in self.sql(statement, (self.metadata["workspace"],))}
        settled = 0
        mismatches = 0
        for attempt in attempts:
            linked = pg.get(attempt["dispatch_id"])
            if not linked or (linked[0], linked[2]) != (attempt["run_id"], attempt["attempt_id"]):
                mismatches += 1
            attempt["model_step"] = linked[1] if linked else None
            attempt["dispatch_state"] = linked[3] if linked else None
            if attempt["state"] == "settled":
                usage = {name: attempt[name] for name in ("input_tokens", "output_tokens", "cached_input_tokens")}
                amount = estimate_microusd(**usage)
                settled += amount
                mismatches += amount != attempt["charged_microusd"]
        return {
            "attempts": attempts,
            "attempts_reserved": budget["attempts_reserved"],
            "received": sum(row["state"] == "settled" and row["outcome"] == "received" for row in attempts),
            "unknown_or_pending": budget["unknown_attempts"] + budget["pending_attempts"],
            "cost_estimate_microusd": settled,
            "unresolved_reserved_microusd": budget["unresolved_reserved_microusd"],
            "ledger_consistent": (mismatches == 0 and len(attempts) == budget["attempts_reserved"]
                                  and settled == budget["settled_estimate_microusd"]),
        }

    def browser_turns(self, browser, case, result):
        from playwright.sync_api import expect

        order = case["order_id"]
        origin = f"http://127.0.0.1:{self.port}"
        start = f"/reservations/{order}/aftersales-runs"
        previous = None
        with browser.new_context() as context:
            def guard_browser(route):
                request = route.request
                permitted = (request.url.startswith(origin + "/") and
                             (request.method == "GET" or urlsplit(request.url).path in ("/demo-session", start)))
                if not permitted:
                    result["blocked_browser_requests"] += 1
                    route.abort()
                else:
                    route.continue_()

            context.route("**/*", guard_browser)
            page = context.new_page()
            page.set_default_timeout(8000)
            page.goto(origin, wait_until="networkidle")
            page.locator("#reservationSelect").select_option(order)
            expect(page.locator("#reservationDetails")).to_contain_text(order)
            for number, text in enumerate(case["turns"], 1):
                turn_log = {"turn": number, "text": text}
                result["turns"].append(turn_log)
                if number > 1 and not previous:
                    turn_log["status"] = "blocked_by_previous_result"
                    break
                began = time.monotonic()
                with page.expect_response(lambda response: response.request.method == "POST"
                                          and response.url == origin + start) as submitted:
                    send_message(page, text)
                response = submitted.value
                payload = response.request.post_data_json
                turn_id = payload.get("turn_key")
                require(response.ok and payload == ({"turn_key": turn_id, "text": text} |
                        ({"previous_turn_key": previous} if previous else {})), "browser_raw_input_not_preserved")
                turn_log["run_id"] = turn_id
                completed = {}

                def terminal():
                    run = self.value(turn_id)
                    if run["state"] in {"queued", "running"}:
                        return False
                    completed.update(run)
                    return True

                self.wait_for(terminal, seconds=67, code="raw_live_result_timeout")
                turn_log["elapsed_ms"] = round((time.monotonic() - began) * 1000, 1)
                turn_log["result"] = {name: completed[name] for name in
                    ("state", "stop_reason", "fields", "counters", "trace", "comparison", "alternatives", "provider_mode")}
                for name in ("intent_validation", "intent_field"):
                    if name in completed:
                        turn_log["result"][name] = completed[name]
                attempts_before_read = self.budget()["attempts_reserved"]
                if completed["state"] == "needs_info" and completed["comparison"]:
                    page.reload(wait_until="networkidle")
                    previous = turn_id
                else:
                    previous = None
                details = page.locator("details").filter(has_text=turn_id).locator("summary")
                expect(details).to_be_visible(timeout=12000)
                turn_log["automatic_delivery"] = True
                bubble = details.locator("xpath=ancestor::div[contains(concat(' ', normalize-space(@class), ' '), ' chat-bubble ')][1]")
                expect(bubble).to_be_visible()
                turn_log["reply"] = bubble.inner_text()
                turn_log["handoff_visible"] = bubble.get_by_role("button", name="提交人工核验").is_visible()
                turn_log["read_without_new_attempt"] = self.budget()["attempts_reserved"] == attempts_before_read


def run_challenge(browser, key, case, source):
    order = source["reservations"][case["order_id"]]
    replay = LiveReplay()
    result = {"case_id": case["id"], "order_id": case["order_id"], "turns": [],
              "blocked_browser_requests": 0, "cleanup_confirmed": False}
    before = None
    try:
        replay.prepare_instance()
        replay.bind_benchmark_traveler(order["user_id"])
        before = replay.protected(), replay.audit_rows(), replay.pg_counts()["reviews"]
        replay.start_live_worker(key)
        caps = replay.http("GET", "/agent-capabilities", actor=None)
        require(caps.get("aftersales_raw_input") is True, "live_raw_capability_absent")
        replay.browser_turns(browser, case, result)
    except Exception as error:
        result["execution_error"] = type(error).__name__
        if getattr(error, "code", None):
            result["execution_code"] = error.code
    finally:
        try:
            if before is not None:
                result["protected_unchanged"] = before == (replay.protected(), replay.audit_rows(), replay.pg_counts()["reviews"])
                result["provider"] = replay.account()
        except Exception as error:
            result["accounting_error"] = type(error).__name__
        finally:
            try:
                replay.cleanup(False)
                result["cleanup_confirmed"] = True
            except Exception as error:
                result["cleanup_error"] = type(error).__name__
    return result


def main():
    from playwright.sync_api import sync_playwright

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--provider-key-stdin", action="store_true")
    parser.add_argument("--case", choices=CHALLENGES, action="append",
                        help="run only the selected challenge on a fresh instance")
    args = parser.parse_args()
    output = (ROOT / args.output).absolute()
    if (output.parent != ROOT / "evidence" or output.resolve() != output
            or not output.name.startswith("airline-postgres-raw-live-")):
        parser.error("use a new evidence/airline-postgres-raw-live-* directory")
    manifest_bytes = (SPEC / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    for filename, expected in manifest["frozen_files"].items():
        require(sha256((SPEC / filename).read_bytes()).hexdigest() == expected, "frozen_input_changed")
    cases = [item for item in json.loads((SPEC / "inputs.json").read_bytes()) if item["id"] in CHALLENGES]
    require(tuple(item["id"] for item in cases) == CHALLENGES and sum(len(item["turns"]) for item in cases) == 3,
            "unexpected_challenge_set")
    if args.case:
        cases = [item for item in cases if item["id"] in args.case]
    source, policy, _, provenance = validate_sources()
    require(provenance == manifest["source_provenance"], "unexpected_source_data")
    output.mkdir(mode=0o700)
    hashes = source_hashes()
    hashes[str(Path(__file__).relative_to(ROOT))] = sha256(Path(__file__).read_bytes()).hexdigest()
    report = {"mode": "postgresql-chromium-real-deepseek", "frozen_manifest_sha256": sha256(manifest_bytes).hexdigest(),
              "max_attempts_per_turn": 5, "attempts_upper_bound_for_batch": 5 * sum(len(item["turns"]) for item in cases),
              "real_airline_transactions": 0, "source_sha256": hashes,
              "cases": [], "human_review": "pending"}
    key = key_from_input(pipe=args.provider_key_stdin)
    with browser_environment() as environment, sync_playwright() as playwright, \
            playwright.chromium.launch(headless=True, env=environment) as browser:
        for case in cases:
            report["cases"].append(run_challenge(browser, key, case, source))
    del key
    labels = json.loads((SPEC / "review-labels.json").read_bytes())
    for case in report["cases"]:
        expected = labels[case["case_id"]]["turns"]
        for turn, label in zip(case["turns"], expected):
            run = turn.get("result", {})
            turn["checks"] = score(run, label, turn.get("reply", ""), turn.get("handoff_visible", False),
                                   case.get("protected_unchanged", False), policy)
            turn["passed"] = all(turn["checks"].values()) and turn.get("read_without_new_attempt") is True
        case["passed"] = (len(case["turns"]) == len(expected) and all(turn["passed"] for turn in case["turns"])
                          and case.get("provider", {}).get("ledger_consistent") is True
                          and case["provider"]["unknown_or_pending"] == 0 and case["blocked_browser_requests"] == 0
                          and case["cleanup_confirmed"] and "execution_error" not in case)
    report["sources_unchanged"] = all(sha256((ROOT / path).read_bytes()).hexdigest() == value
                                      for path, value in hashes.items())
    report["status"] = "passed" if report["sources_unchanged"] and all(case["passed"] for case in report["cases"]) else "measured_with_failures"
    with (output / "report.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps({"status": report["status"], "case_results": {
        case["case_id"]: case["passed"] for case in report["cases"]}, "report": str(output / "report.json")}))
    return int(report["status"] != "passed")


if __name__ == "__main__":
    probe.configure_driver()
    raise SystemExit(main())
