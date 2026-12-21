#!/usr/bin/env python3
"""Replay the local aftersales Agent and its owner-scoped receipt in Chromium."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from airline_chinese_chat_replay import ROOT, ReplayError, child_environment, require
from airline_manual_review_replay import ManualReviewReplay, SOURCES as REVIEW_SOURCES
from airline_refund_comparison_replay import COMPARISON, ORDER


START = f"/reservations/{ORDER}/aftersales-runs"
TASKS = f"/reservations/{ORDER}/review-tasks"
TARGET = {"target_date": "2024-05-16", "flight_number": "HAT204", "cabin": "business",
          "reason": "change_of_plan"}
TOOLS = {"preview_change", "check_cancellation", "find_alternatives", "read_cancellation_policy"}
RUN_SOURCE_PATTERNS = (
    "scripts/airline_aftersales_agent*.py",
    "src/support_workbench/airline/aftersales*.py",
)


def source_hashes():
    sources = {Path(__file__).resolve(), *REVIEW_SOURCES}
    for pattern in RUN_SOURCE_PATTERNS:
        sources.update(ROOT.glob(pattern))
    sources.add(ROOT / "src/support_workbench/airline/agent_graph.py")
    return {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(sources)}


class AftersalesAgentReplay(ManualReviewReplay):
    def __init__(self):
        super().__init__()
        self.route_samples = {}

    def cmd(self, *args):
        return super().cmd("--aftersales-agent", *args)

    def browser_checks(self):
        from playwright.sync_api import expect, sync_playwright

        caps = self.http("GET", "/agent-capabilities")
        require(caps["aftersales_agent"] is True and caps["manual_review"] is True
                and caps["mode"] == "fixture" and not caps["real_model_configured"],
                "aftersales_fixture_disabled")
        before = self.protected_booking()
        submissions = []
        results = []
        page_errors = []

        with sync_playwright() as playwright, playwright.chromium.launch(headless=True, env=child_environment()) as browser:
            context = browser.new_context()

            def route_request(route):
                request = route.request
                if not request.url.startswith(self.origin + "/"):
                    self.external_requests += 1
                    route.abort()
                    return
                path = urlsplit(request.url).path
                if request.method == "POST":
                    self.writes.append(path)
                if request.method != "POST" or path != START:
                    route.continue_()
                    return
                submissions.append(request.post_data_json)
                result = route.fetch(max_redirects=0)
                require(result.ok, "aftersales_run_failed")
                results.append(result.json())
                if self.stage == "lost_reply_and_restart":
                    route.abort()
                else:
                    route.fulfill(response=result)

            context.route("**/*", route_request)
            page = context.new_page()
            page.set_default_timeout(8000)
            page.on("pageerror", lambda _error: page_errors.append(True))

            def login():
                page.locator("#token").fill(self.tokens["traveler-refund"])
                page.locator("#loginForm button[type=submit]").click()
                expect(page.locator("#identity")).to_contain_text("旅客")
                page.locator("#reservationSelect").select_option(ORDER)
                expect(page.locator("#reservationDetails")).to_contain_text("2024-05-21")

            def post(text):
                page.get_by_role("textbox", name="改签消息").fill(text)
                page.get_by_role("button", name="发送", exact=True).click()

            def expect_route(*, present, absent=()):
                run = results[-1]
                trace = run["trace"]
                names = {step["tool"] for step in trace}
                counts = run["counters"]
                require(set(present) <= names <= TOOLS and not names.intersection(absent),
                        "unexpected_agent_tool_route")
                require(len(trace) == counts["tool_calls"]
                        and counts["model_calls"] == counts["tool_calls"] + 1,
                        "tool_feedback_did_not_reenter_decision")
                self.route_samples[self.stage] = {
                    "state": run["state"], "trace": trace, "counters": counts,
                }

            page.goto(self.origin, wait_until="networkidle")
            login()
            reply = page.get_by_role("log").locator(".chat-bubble").last

            self.stage = "compare_with_host_facts"
            post(COMPARISON)
            expect(reply).to_contain_text("643.00")
            expect(reply).to_contain_text("900.00")
            reply.get_by_text("查看退改分析依据", exact=True).click()
            expect(reply).to_contain_text("preview_change")
            expect(reply).to_contain_text("check_cancellation")
            expect_route(present={"preview_change", "check_cancellation"},
                         absent={"find_alternatives", "read_cancellation_policy"})
            fixed = self.http("GET", f"/reservations/{ORDER}/aftersales-comparison?{urlencode(TARGET)}")
            self.record(self.stage, results[-1]["comparison"] == fixed)

            self.stage = "clarification_uses_observed_missing_fields"
            post("帮我比较改到HAT204商务舱和直接取消，各退多少？")
            expect(reply).to_contain_text("目标出发日期")
            expect(reply).to_contain_text("取消原因")
            expect_route(present={"preview_change", "check_cancellation"})
            require(results[-1]["state"] == "needs_info", "missing_fields_did_not_pause")
            post("2024年5月16日")
            expect(reply).to_contain_text("643.00")
            expect(reply).to_contain_text("取消原因")
            post("行程有变")
            expect(reply).to_contain_text("900.00")
            self.record(self.stage, all(submissions[-1].get(field) == value for field, value in TARGET.items()))

            self.stage = "unavailable_target_triggers_alternative_search"
            post(COMPARISON.replace("HAT204", "HAT999"))
            expect(reply).to_contain_text("指定航班目前不可用")
            reply.get_by_text("查看候选航班", exact=True).click()
            expect(reply).to_contain_text("HAT204")
            expect_route(present={"preview_change", "check_cancellation", "find_alternatives"},
                         absent={"read_cancellation_policy"})
            reply.get_by_role("button", name="比较此航班", exact=True).click()
            expect(reply).to_contain_text("643.00")
            self.record(self.stage, submissions[-1]["flight_number"] == "HAT204")

            self.stage = "review_requires_separate_traveler_action"
            post(COMPARISON.replace("行程有变", "航司取消航班"))
            expect(reply).to_contain_text("需要人工核实")
            expect(reply.get_by_role("button", name="提交人工核验")).to_be_enabled()
            expect_route(present={"preview_change", "check_cancellation", "read_cancellation_policy"})
            self.record(self.stage, self.http("GET", "/review-tasks")["items"] == [] and TASKS not in self.writes)

            self.stage = "lost_reply_and_restart"
            post(COMPARISON)
            expect(reply).to_contain_text("退改分析结果待核对")
            saved = results[-1]
            run_id = submissions[-1]["turn_key"]
            path = f"/aftersales-runs/{run_id}"
            require(saved["run_id"] == run_id, "unexpected_aftersales_run_identifier")
            page.get_by_role("button", name="查询本轮退改分析", exact=True).click()
            expect(reply).to_contain_text("900.00")
            require(self.http("GET", path) == saved, "recovered_receipt_changed")
            self.http("GET", path, actor="traveler-charge", expected=403)
            self.restart()
            page.reload(wait_until="networkidle")
            login()
            post(f"查看退改分析 {run_id}")
            expect(reply).to_contain_text("643.00")
            expect(reply).to_contain_text("900.00")
            self.record(self.stage, self.http("GET", path) == saved)

            self.stage = "read_only_business_invariants"
            self.record(self.stage, self.writes == [START] * 8 and self.protected_booking() == before
                        and not page_errors and self.external_requests == 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = (ROOT / args.output).absolute()
    require(output.parent == ROOT / "evidence" and output.name.startswith("airline-aftersales-agent-")
            and not output.exists() and not output.is_symlink(), "new_aftersales_agent_replay_output_required")
    output.mkdir(mode=0o700)
    replay = AftersalesAgentReplay()
    status, failure = "failed", None
    frozen = {}
    try:
        frozen = source_hashes()
        replay.start()
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = child_environment()["PLAYWRIGHT_BROWSERS_PATH"]
        replay.browser_checks()
        require(frozen == source_hashes(), "sources_changed_during_replay")
        status = "passed"
    except ReplayError as error:
        failure = str(error)
    except Exception as error:
        failure = type(error).__name__
    finally:
        try:
            replay.stop()
        except Exception as error:
            status, failure = "failed", "cleanup_" + type(error).__name__
    report = {
        "status": status, "failed_stage": replay.stage if failure else None, "failure_code": failure,
        "checks": replay.checks, "check_count": len(replay.checks), "routes": replay.route_samples,
        "provider_calls": 0, "external_browser_requests": replay.external_requests,
        "temporary_state_removed": not replay.state.exists(), "bound_source_sha256": frozen,
    }
    (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({key: report[key] for key in ("status", "check_count", "failed_stage", "failure_code")}))
    return int(status != "passed")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ReplayError as error:
        raise SystemExit(str(error)) from None
