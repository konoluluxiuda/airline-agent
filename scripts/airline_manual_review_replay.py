#!/usr/bin/env python3
"""Replay durable human review against an isolated Chinese airline workbench."""

from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

from airline_chinese_chat_replay import ROOT, ReplayError, child_environment, require
from airline_refund_comparison_replay import ORDER, RefundReplay


COMPARISON = "航司取消航班，帮我比较改到2024年5月16日的HAT204商务舱和直接取消，各退多少？"
FINDING = "已核对当前订单。请联系航司核实原航班状态。"
REVIEW_TASKS = "/review-tasks"
CREATE_REVIEW = f"/reservations/{ORDER}/review-tasks"
SOURCES = (
    Path(__file__).resolve(),
    ROOT / "scripts/airline_chinese_chat_replay.py",
    ROOT / "scripts/airline_refund_comparison_replay.py",
    ROOT / "scripts/airline_chinese_web.py",
    ROOT / "scripts/airline_aftersales.py",
    ROOT / "src/support_workbench/airline/cancellation.py",
    ROOT / "src/support_workbench/airline/manual_review.py",
    ROOT / "src/support_workbench/airline/manual_review_store.py",
    ROOT / "src/support_workbench/airline/repository.py",
    ROOT / "web/airline/app.js",
    ROOT / "web/airline/index.html",
    ROOT / "web/airline-chinese/chat.css",
    ROOT / "web/airline-chinese/chat.js",
    ROOT / "web/airline-chinese/chinese.js",
)


def source_hashes():
    return {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in SOURCES}


class ManualReviewReplay(RefundReplay):
    def cmd(self, *args):
        return super().cmd("--manual-review", *args)

    def protected_booking(self):
        uri = (self.state / "airline.sqlite3").as_uri() + "?mode=ro"
        kinds = ("reservation", "flight", "profile", "request", "quote", "confirmation", "receipt", "ledger")
        placeholders = ", ".join("?" for _ in kinds)
        with closing(sqlite3.connect(uri, uri=True)) as db:
            return db.execute(
                f"SELECT kind, entity_id, version, data_json FROM airline_entities WHERE workspace=? "
                f"AND kind IN ({placeholders}) ORDER BY kind, entity_id",
                (self.session["workspace"], *kinds),
            ).fetchall()

    def browser_checks(self):
        from playwright.sync_api import expect, sync_playwright

        capabilities = self.http("GET", "/agent-capabilities")
        require(capabilities.get("manual_review") is True and capabilities.get("cancellation_comparison") is True
                and capabilities["mode"] == "fixture" and not capabilities["real_model_configured"],
                "manual_review_fixture_capability_missing")
        before = self.protected_booking()
        page_errors = []
        lost_reply = []
        creations = []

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
                    if path == CREATE_REVIEW:
                        creations.append(request.post_data_json)
                        if not lost_reply:
                            response = route.fetch(max_redirects=0)
                            require(response.ok, "manual_review_not_saved_before_response_loss")
                            lost_reply.append(response.json())
                            route.abort()
                            return
                route.continue_()

            context.route("**/*", route_request)
            page = context.new_page()
            page.set_default_timeout(8000)
            page.on("pageerror", lambda _error: page_errors.append(True))

            def login(actor):
                page.locator("#token").fill(self.tokens[actor])
                page.locator("#loginForm button[type=submit]").click()
                role = "办理人员" if actor == "operator" else "旅客"
                expect(page.locator("#identity")).to_contain_text(role)

            def post(text):
                page.get_by_role("textbox", name="改签消息").fill(text)
                page.get_by_role("button", name="发送", exact=True).click()

            self.stage = "comparison_does_not_enqueue"
            page.goto(self.origin, wait_until="networkidle")
            login("traveler-refund")
            page.locator("#reservationSelect").select_option(ORDER)
            expect(page.locator("#reservationDetails")).to_contain_text("2024-05-21")
            post(COMPARISON)
            log = page.get_by_role("log")
            compare_reply = log.locator(".chat-bubble").last
            expect(compare_reply).to_contain_text("需要人工核实")
            expect(compare_reply).to_contain_text("643.00")
            submit_review = compare_reply.get_by_role("button", name="提交人工核验", exact=True)
            expect(submit_review).to_be_enabled()
            self.record(self.stage, not self.writes and self.http("GET", REVIEW_TASKS)["items"] == []
                        and self.protected_booking() == before)

            self.stage = "lost_submission_response_is_recoverable"
            submit_review.click()
            expect(page.locator("#notice")).to_contain_text("人工核验提交结果待核对")
            require(len(lost_reply) == 1, "missing_lost_create_reply")
            ticket = lost_reply[0]
            ticket_id = ticket["task_id"]
            require(re.fullmatch(r"[a-f0-9]{32}", ticket_id) is not None, "invalid_review_id")
            task_path = f"{REVIEW_TASKS}/{ticket_id}"
            require(ticket["status"] == "open" and ticket["source"] == "cancellation_review"
                    and ticket["reason"] == "airline_cancelled"
                    and self.http("GET", REVIEW_TASKS)["items"] == [ticket], "lost_reply_did_not_persist_ticket")
            post("查看人工核验")
            expect(log.locator(".chat-bubble").last).to_contain_text(ticket_id)
            self.record(self.stage)

            self.stage = "repeated_submission_returns_same_review"
            post(COMPARISON)
            compare_reply.get_by_role("button", name="提交人工核验", exact=True).click()
            expect(log.locator(".chat-bubble").last).to_contain_text(ticket_id)
            self.record(self.stage, len(creations) == 2 and creations[0] == creations[1]
                        and self.http("GET", REVIEW_TASKS)["items"] == [ticket])

            self.stage = "review_limited_to_owner_and_operator"
            self.http("GET", task_path, actor="traveler-charge", expected=403)
            self.http("GET", REVIEW_TASKS, actor="viewer", expected=403)
            self.http("POST", task_path + "/claim", body={"version": ticket["version"]}, expected=403)
            self.record(self.stage, self.http("GET", REVIEW_TASKS, actor="traveler-charge")["items"] == []
                        and self.http("GET", task_path) == ticket)

            self.stage = "operator_claims_review"
            login("operator")
            queue = page.get_by_role("region", name="人工核验待办")
            expect(queue).to_be_visible()
            queue.get_by_role("button", name="刷新待办", exact=True).click()
            expect(queue).to_contain_text(ticket_id)
            queue.get_by_role("button", name="领取待办", exact=True).click()
            summary = queue.get_by_role("textbox", name="旅客可见的核验说明")
            expect(summary).to_be_visible()
            claimed = self.http("GET", task_path, actor="operator")
            self.record(self.stage, claimed["status"] == "claimed" and claimed["claimed_by_me"] is True
                        and claimed["version"] == ticket["version"] + 1)

            self.stage = "operator_records_finding"
            queue.get_by_role("combobox", name="核验结论").select_option("needs_airline_confirmation")
            summary.fill(FINDING)
            queue.get_by_role("button", name="保存核验结果", exact=True).click()
            expect(queue).to_contain_text(FINDING)
            resolved = self.http("GET", task_path)
            self.record(self.stage, resolved["status"] == "resolved" and resolved["summary"] == FINDING
                        and resolved["outcome"] == "needs_airline_confirmation"
                        and resolved["version"] == claimed["version"] + 1)

            self.stage = "restarted_instance_preserves_result"
            self.restart()
            page.reload(wait_until="networkidle")
            login("traveler-refund")
            post(f"查看人工核验 {ticket_id}")
            expect(log.locator(".chat-bubble").last).to_contain_text(FINDING)
            expect(log.locator(".chat-bubble").last).to_contain_text(ticket_id)
            self.record(self.stage, self.http("GET", task_path) == resolved)

            self.stage = "explicit_handoff_for_selected_order"
            post("转人工")
            expect(log.locator(".chat-bubble").last).to_contain_text("请先选择一笔本人订单")
            require(len(creations) == 2, "handoff_without_selected_order_created_ticket")
            page.locator("#reservationSelect").select_option(ORDER)
            expect(page.locator("#reservationDetails")).to_contain_text("2024-05-21")
            post("转人工")
            expect(log.locator(".chat-bubble").last).to_contain_text("已提交人工核验")
            generic = [item for item in self.http("GET", REVIEW_TASKS)["items"]
                       if item["source"] == "traveler_requested"]
            self.record(self.stage, len(generic) == 1 and generic[0]["status"] == "open"
                        and generic[0]["reservation_id"] == ORDER and generic[0]["task_id"] != ticket_id
                        and creations[-1] == {"reservation_version": ticket["reservation_version"]})

            self.stage = "no_booking_or_payment_writes"
            self.record(self.stage, self.writes == [CREATE_REVIEW, CREATE_REVIEW, task_path + "/claim",
                                                   task_path + "/resolve", CREATE_REVIEW]
                        and self.protected_booking() == before and not page_errors and not self.external_requests)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = (ROOT / args.output).absolute()
    require(output.parent == ROOT / "evidence" and output.name.startswith("airline-manual-review-")
            and not output.exists() and not output.is_symlink(), "new_manual_review_replay_output_required")
    output.mkdir(mode=0o700)
    replay = ManualReviewReplay()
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
        "checks": replay.checks, "check_count": len(replay.checks), "provider_calls": 0,
        "external_browser_requests": replay.external_requests,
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
