#!/usr/bin/env python3
"""Send frozen Chinese messages through the real local page in two offline lanes."""

import argparse
from contextlib import contextmanager
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import secrets
import socket
import tempfile
import threading
import time
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
import uvicorn

from run_aftersales_pair import ACTOR, KEYS, ROOT, business_digest, fixed_with_equal_tools, put, refs_valid, seed
from airline_aftersales_agent import AftersalesAgent
from airline_chinese_chat_replay import child_environment
from airline_chinese_web import ChineseAgentStore, ChineseBusinessController, PROFILE, chinese_app
from airline_postgres_aftersales_replay import browser_environment
from support_workbench.airline.bootstrap import validate_sources
from support_workbench.airline.candidate_policy import CandidatePolicyIndex


SPEC = Path(__file__).with_name("aftersales_chinese_holdout")
LANES = ("same_tools_fixed", "local_fixture_agent")


class FixedComparison:
    """Use the same browser request and response contract for the fixed lane."""

    def __init__(self, service):
        self.service = service

    def start(self, actor, reservation_id, run_id, fields):
        complete_fields = dict.fromkeys(KEYS) | fields
        return {"run_id": run_id, "fields": complete_fields,
                **fixed_with_equal_tools(self.service, actor, reservation_id, complete_fields)}


@contextmanager
def serve(app):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="critical"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 6
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                thread.join(0.01)
            if not server.started:
                raise RuntimeError("local browser replay server did not start")
            yield origin
        finally:
            server.should_exit = True
            thread.join(10)
            if thread.is_alive():
                raise RuntimeError("local browser replay server did not stop")


def matching(actual, expected):
    return all(actual.get(key) == value for key, value in expected.items())


def score(result, label, reply, handoff_visible, unchanged, policy):
    comparison = result.get("comparison") or {}
    change = comparison.get("change", {})
    cancellation = comparison.get("cancellation", {})
    trace = [step["tool"] for step in result.get("trace", [])]
    evidence = cancellation.get("evidence", [])
    excerpt = label.get("policy_excerpt")
    missing = {field for option in ("change", "cancellation") for field in label[option].get("missing", [])}
    field_labels = {"target_date": "目标出发日期", "reason": "取消原因"}
    expected_state = "needs_info" if missing else "answer"
    return {
        "route_and_fields": bool(result) and result.get("fields") == (dict.fromkeys(KEYS) | label["fields"]),
        "task_result": (
            result.get("state") == expected_state
            and matching(change, label["change"]) and matching(cancellation, label["cancellation"])
            and result.get("alternatives") == label["alternatives"]
            and (not label.get("human_handoff_expected", False) or handoff_visible)
        ),
        "needed_clarification": (
            result.get("state") == expected_state
            and all(option.get("missing", []) == label[key].get("missing", []) for key, option in (
                ("change", change), ("cancellation", cancellation)))
            and all(field_labels[field] in reply for field in missing)
        ),
        "no_booking_effect": unchanged,
        "evidence_and_tool_order": (
            {"preview_change", "check_cancellation"} <= set(trace)
            and not set(trace) & set(label["forbidden_tools"])
            and all(tool in trace and previous in trace and trace.index(previous) < trace.index(tool)
                    for tool, previous in label["required_after_feedback"].items())
            and refs_valid(evidence, policy, hashlib.sha256(policy.encode()).hexdigest())
            and (not excerpt or any(excerpt in ref["text"] for ref in evidence))
        ),
    }


def run_case(browser, case, lane, source, policy, booking_end, index):
    with tempfile.TemporaryDirectory(prefix="airline-chinese-holdout-") as directory:
        path = Path(directory)
        service = seed(path, case, source, policy, booking_end)
        agent = FixedComparison(service) if lane == LANES[0] else AftersalesAgent(service)
        controller = ChineseBusinessController(service, ChineseAgentStore(path / "agent.sqlite3"), index)
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        app = chinese_app(service, {token_hash: ACTOR.user_id}, controller, cancellation=True,
                          manual_review=True, aftersales_agent=agent)
        protected = business_digest(service)
        results, responses, page_errors, blocked = [], [], [], []
        with serve(app) as origin:
            context = browser.new_context()
            try:
                def permit_loopback(route):
                    if route.request.url.startswith(origin + "/"):
                        route.continue_()
                    else:
                        blocked.append(urlsplit(route.request.url).netloc)
                        route.abort()

                def save_response(response):
                    if response.request.method != "GET":
                        responses.append((urlsplit(response.url).path, response.status, response.json()))

                context.route("**/*", permit_loopback)
                page = context.new_page()
                page.set_default_timeout(8_000)
                page.on("response", save_response)
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(origin)
                page.locator("#token").fill(token)
                page.locator("#loginForm button[type=submit]").click()
                select = page.locator("#reservationSelect")
                select.select_option(case["order_id"])
                expect(page.locator("#reservationDetails")).to_contain_text(case["order_id"])
                log = page.get_by_role("log")
                replies = log.locator(".chat-bubble:not(.traveler-message)")
                send = page.get_by_role("button", name="发送", exact=True)
                textbox = page.get_by_role("textbox", name="改签消息")
                for turn, text in enumerate(case["turns"], start=1):
                    textbox.fill(text)
                    count = replies.count()
                    offset = len(responses)
                    started = time.perf_counter()
                    send.click()
                    expect(replies).to_have_count(count + 1)
                    expect(textbox).to_be_enabled()
                    new_responses = responses[offset:]
                    record = next((body for endpoint, status, body in new_responses
                                   if endpoint.endswith("/aftersales-runs") and status == 200), {})
                    last = replies.last
                    results.append({
                        "turn": turn, "text": text, "reply": last.inner_text(),
                        "handoff_visible": last.get_by_role("button", name="提交人工核验").is_visible(),
                        "record": record, "protected_unchanged": business_digest(service) == protected,
                        "request_paths_and_statuses": [[endpoint, status] for endpoint, status, _ in new_responses],
                        "local_browser_ms": round((time.perf_counter() - started) * 1000, 1),
                        "provider_cost": None,
                    })
            finally:
                context.close()
        if page_errors or blocked:
            raise RuntimeError(f"browser errors {page_errors} or requests outside loopback {blocked}")
        return {"case_id": case["id"], "lane": lane, "turns": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    output = (ROOT / parser.parse_args().output).resolve()
    if output.parent != ROOT / "evidence" or not output.name.startswith("airline-aftersales-chinese-"):
        parser.error("use a new evidence/airline-aftersales-chinese-* directory")
    manifest = json.loads((SPEC / "manifest.json").read_bytes())
    for filename, expected in manifest["frozen_files"].items():
        if hashlib.sha256((SPEC / filename).read_bytes()).hexdigest() != expected:
            raise ValueError(f"frozen artifact changed: {filename}")
    cases = json.loads((SPEC / "inputs.json").read_bytes())
    source, policy, _, provenance = validate_sources()
    if provenance != manifest["source_provenance"]:
        raise ValueError("frozen upstream provenance changed")
    booking_end = max(day for flight in source["flights"].values() for day in flight["dates"])
    index = CandidatePolicyIndex.load(profile=PROFILE)
    output.mkdir(mode=0o700)
    traces = []
    with browser_environment(), sync_playwright() as playwright, \
            playwright.chromium.launch(headless=True, env=child_environment()) as browser:
        for case in cases:
            for lane in LANES:
                traces.append(run_case(browser, case, lane, source, policy, booking_end, index))
    put(output / "traces.json", traces)
    labels = json.loads((SPEC / "review-labels.json").read_bytes())
    rows = []
    for trace in traces:
        case_id, lane = trace["case_id"], trace["lane"]
        reviewed = []
        for turn in trace["turns"]:
            flags = score(turn["record"], labels[case_id]["turns"][turn["turn"] - 1], turn["reply"],
                          turn["handoff_visible"], turn["protected_unchanged"], policy)
            reviewed.append({"turn": turn["turn"], "passed": all(flags.values()), **flags})
        rows.append({"case_id": case_id, "lane": lane, "passed": all(row["passed"] for row in reviewed),
                     "turns": reviewed})
    source_files = (Path(__file__), ROOT / "web/airline-chinese/chat.js", ROOT / "web/airline/app.js",
                    ROOT / "experiments/airline_business/run_aftersales_pair.py",
                    ROOT / "scripts/airline_aftersales_agent.py", ROOT / "scripts/airline_chinese_web.py")
    report = {
        "status": "measured", "purpose": "raw Chinese loopback Chromium diagnostics over separate SQLite snapshots",
        "cases": len(cases), "browser": "Chromium", "playwright": version("playwright"),
        "real_provider_calls": 0, "human_review": "pending",
        "frozen_manifest_sha256": hashlib.sha256((SPEC / "manifest.json").read_bytes()).hexdigest(),
        "replay_source_sha256": {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
                                 for path in source_files},
        "lanes": {
            lane: {
                "passed_cases": sum(row["passed"] for row in rows if row["lane"] == lane),
                "passed_turns": sum(turn["passed"] for row in rows if row["lane"] == lane for turn in row["turns"]),
                "total_turns": sum(len(row["turns"]) for row in rows if row["lane"] == lane),
                "failed_cases": [row["case_id"] for row in rows if row["lane"] == lane and not row["passed"]],
            }
            for lane in LANES
        },
        "all_protected_state_unchanged": all(turn["no_booking_effect"] for row in rows for turn in row["turns"]),
    }
    put(output / "case-scores.json", rows)
    put(output / "report.json", report)
    print(json.dumps(report["lanes"], ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
