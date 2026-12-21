#!/usr/bin/env python3
"""Replay comparison, approval, simulated refund, and disconnected receipt recovery."""

from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time
from urllib.parse import parse_qs, urlsplit

from airline_chinese_chat_replay import (
    ROOT,
    Replay,
    ReplayError,
    child_environment,
    read_api,
    require,
)


ORDER = "00GMVN"
ORIGINAL_FLIGHT = "HAT204@2024-05-21"
TARGET_FLIGHT = "HAT204@2024-05-16"
PAYMENT = "gift_card_7654035"
COMPARISON = "行程有变，帮我比较改到2024年5月16日的HAT204商务舱和直接取消，各退多少？"
SOURCES = (
    Path(__file__).resolve(),
    ROOT / "scripts/airline_chinese_web.py",
    ROOT / "scripts/airline_aftersales.py",
    ROOT / "src/support_workbench/airline/cancellation.py",
    ROOT / "web/airline/app.js",
    ROOT / "web/airline/index.html",
    ROOT / "web/airline-chinese/chat.css",
    ROOT / "web/airline-chinese/chat.js",
    ROOT / "web/airline-chinese/chinese.js",
)


def source_hashes():
    return {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in SOURCES}


class RefundReplay(Replay):
    def __init__(self):
        super().__init__()
        self.tokens = {}

    def cmd(self, *args):
        return super().cmd("--cancellation-comparison", *args)

    def start(self):
        super().start()
        accounts = json.loads((self.state / "credentials.json").read_bytes())["accounts"]
        self.tokens = {name: data["token"] for name, data in accounts.items()}
        self.session = read_api(self.port, "/session", self.tokens["traveler-refund"])

    def record(self, name, condition=True):
        require(condition, name)
        self.checks.append(name)

    def http(self, method, path, *, actor="traveler-refund", body=None, expected=200):
        headers = {"Authorization": "Bearer " + self.tokens[actor], "Content-Type": "application/json"}
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=4)) as client:
            client.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
            response = client.getresponse()
            require(response.status == expected, f"{self.stage}_unexpected_status_{response.status}")
            return json.loads(response.read())

    def snapshot_booking(self):
        workspace = self.session["workspace"]
        owner = self.session["owner_id"]
        uri = (self.state / "airline.sqlite3").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute("BEGIN")

            def entity(kind, entity_id):
                row = db.execute("SELECT data_json FROM airline_entities WHERE workspace=? AND kind=? AND entity_id=?",
                                 (workspace, kind, entity_id)).fetchone()
                require(row is not None, "missing_seed_entity")
                return json.loads(row[0])

            rows = db.execute("SELECT kind, data_json FROM airline_entities WHERE workspace=? "
                              "AND kind IN ('receipt', 'ledger') ORDER BY kind, entity_id", (workspace,))
            records = {"ledger": [], "receipt": []}
            for kind, data in rows:
                records[kind].append(json.loads(data))
            return {
                "order": entity("reservation", ORDER),
                "original_seats": entity("flight", ORIGINAL_FLIGHT)["available_seats"]["business"],
                "target_seats": entity("flight", TARGET_FLIGHT)["available_seats"]["business"],
                "balance": entity("profile", owner)["payment_methods"][PAYMENT]["amount"],
                **records,
            }

    def restart(self):
        self.server.terminate()
        self.server.wait(timeout=8)
        self.server = subprocess.Popen(self.cmd("--port", self.port), cwd=ROOT, env=child_environment(),
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            require(self.server.poll() is None, "restarted_fixture_exited")
            try:
                session = read_api(self.port, "/session", self.tokens["traveler-refund"])
            except (OSError, http.client.HTTPException):
                time.sleep(.05)
                continue
            require(session == self.session, "restart_changed_instance_identity")
            return
        raise ReplayError("restarted_fixture_not_ready")

    def browser_checks(self):
        from playwright.sync_api import expect, sync_playwright

        capabilities = self.http("GET", "/agent-capabilities")
        require(capabilities.get("cancellation_comparison") is True and capabilities["mode"] == "fixture"
                and not capabilities["real_model_configured"], "refund_fixture_capability_missing")
        before = self.snapshot_booking()
        require(before["balance"] == 299 and before["original_seats"] == 7 and before["target_seats"] == 18
                and not before["receipt"] and not before["ledger"], "seed_mismatch")
        page_errors = []
        submissions = []
        compare_requests = []
        selections = []
        selected_quote_ids = []

        with sync_playwright() as playwright, playwright.chromium.launch(headless=True, env=child_environment()) as browser:
            context = browser.new_context()

            def route_request(route):
                request = route.request
                if not request.url.startswith(self.origin + "/"):
                    self.external_requests += 1
                    route.abort()
                    return
                url = urlsplit(request.url)
                if request.method == "POST":
                    self.writes.append(url.path)
                if request.method == "GET" and url.path.endswith("/aftersales-comparison"):
                    compare_requests.append((url.path, parse_qs(url.query)))
                if request.method == "POST" and url.path.endswith("/cancellation-selection"):
                    selections.append(request.post_data_json)
                    if len(selections) == 1:
                        result = route.fetch(max_redirects=0)
                        require(result.ok, "cancellation_selection_not_saved_before_response_loss")
                        selected_quote_ids.append(result.json()["quote"]["quote_id"])
                        route.abort()
                        return
                if request.method == "POST" and url.path.endswith("/submit"):
                    # Deliver the request once, then drop the wire response.
                    submissions.append(request.post_data_json)
                    result = route.fetch(max_redirects=0)
                    require(result.ok, "refund_not_committed_before_response_loss")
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
                role = {"traveler-refund": "旅客", "operator": "办理人员"}[actor]
                expect(page.locator("#identity")).to_contain_text(role)

            def post(text):
                page.get_by_role("textbox", name="改签消息").fill(text)
                page.get_by_role("button", name="发送", exact=True).click()

            def load_quote(quote_id):
                page.locator("#lookupQuoteId").fill(quote_id)
                page.locator("#loadQuote").click()

            self.stage = "read_only_comparison"
            page.goto(self.origin, wait_until="networkidle")
            login("traveler-refund")
            page.locator("#reservationSelect").select_option(ORDER)
            expect(page.locator("#reservationDetails")).to_contain_text("2024-05-21")
            post(COMPARISON)
            log = page.get_by_role("log")
            expect(log).to_contain_text("643.00")
            expect(log).to_contain_text("900.00")
            require(not self.writes and len(compare_requests) == 1
                    and compare_requests[0][0] == f"/reservations/{ORDER}/aftersales-comparison"
                    and compare_requests[0][1].get("reason") == ["change_of_plan"]
                    and page.locator("#lookupRequestId").input_value() == ""
                    and self.snapshot_booking() == before, "read_only_comparison_changed_state")
            self.record(self.stage)

            self.stage = "cancellation_reason_followup_is_read_only"
            post(COMPARISON.removeprefix("行程有变，"))
            ask_reason = log.locator(".chat-bubble").last
            expect(ask_reason).to_contain_text("请说明取消原因")
            expect(ask_reason.get_by_role("button", name="选择取消退款方案")).to_have_count(0)
            post("行程有变")
            ready = log.locator(".chat-bubble").last
            expect(ready).to_contain_text("643.00")
            expect(ready.get_by_role("button", name="选择取消退款方案")).to_be_enabled()
            require(not self.writes and self.snapshot_booking() == before,
                    "cancellation_reason_followup_changed_state")
            self.record(self.stage)

            self.stage = "manual_review_keeps_change_available"
            post(COMPARISON.replace("行程有变", "航司取消航班"))
            review = log.locator(".chat-bubble").last
            expect(review).to_contain_text("需要人工核实")
            expect(review.get_by_role("button", name="选择取消退款方案")).to_have_count(0)
            expect(review.get_by_role("button", name="选择改签方案")).to_be_enabled()
            prior_choices = log.get_by_role("button", name="选择取消退款方案")
            expect(prior_choices).to_have_count(2)
            for choice in prior_choices.all():
                expect(choice).to_be_disabled()
            require(not self.writes and self.snapshot_booking() == before, "manual_review_created_a_booking_effect")
            self.record(self.stage)

            self.stage = "choose_change_through_fixture"
            review.get_by_role("button", name="选择改签方案").click()
            textbox = page.get_by_role("textbox", name="改签消息")
            proposed_change = textbox.input_value()
            require(all(part in proposed_change for part in ("2024-05-16", "HAT204", "商务舱"))
                    and not self.writes, "change_choice_missing_context_or_wrote_before_send")
            post(proposed_change + "本人已登记的信用卡credit_card_3029145支付。")
            expect(page.locator("#quoteDetails")).to_contain_text("643.00", timeout=12000)
            expect(page.locator("#agentState")).to_have_text("方案就绪")
            change_quote_id = page.locator("#lookupQuoteId").input_value()
            change_quote = self.http("GET", f"/quotes/{change_quote_id}")
            require(change_quote["proposal"]["delta_cents"] == -64300 and self.snapshot_booking() == before
                    and sum(path.endswith("/agent-runs") for path in self.writes) == 1,
                    "selected_change_did_not_use_original_fixture")
            writes = self.writes[:]
            post(COMPARISON)
            ready = log.locator(".chat-bubble").last
            expect(ready.get_by_role("button", name="选择取消退款方案")).to_be_enabled()
            require(self.writes == writes and self.http("GET", f"/quotes/{change_quote_id}") == change_quote,
                    "comparison_mutated_existing_change_quote")
            self.record(self.stage)

            self.stage = "choose_cancellation"
            choose = ready.get_by_role("button", name="选择取消退款方案")
            choose.click()
            expect(page.locator("#notice")).to_contain_text("方案准备结果待核对")
            expect(page.locator("#confirmQuote")).to_be_disabled()
            expect(choose).to_be_enabled()
            choose.click()
            expect(page.locator("#lookupQuoteId")).to_have_value(selected_quote_ids[0])
            expect(page.locator("#quoteDetails")).to_contain_text("900.00")
            quote_id = page.locator("#lookupQuoteId").input_value()
            require(bool(re.fullmatch(r"[a-f0-9]{32}", quote_id)), "cancellation_quote_id_invalid")
            quote = self.http("GET", f"/quotes/{quote_id}")
            proposal = quote["proposal"]
            require(proposal["delta_cents"] == -90000 and proposal["payment_id"] == PAYMENT
                    and proposal["operation"] == "cancel_refund", "cancellation_selection_returned_wrong_quote")
            require(self.writes[len(writes):] == [f"/reservations/{ORDER}/cancellation-selection"] * 2
                    and len(selections) == 2 and selections[0] == selections[1], "cancellation_selection_changed_retry")
            require(self.snapshot_booking() == before, "cancellation_selection_applied_order")
            self.record(self.stage)

            self.stage = "comparison_preserves_selected_cancellation"
            writes_after_selection = self.writes[:]
            post(COMPARISON)
            active = log.locator(".chat-bubble").last
            expect(active).to_contain_text("若要准备改签方案，请新建对话")
            expect(active.get_by_role("button", name="选择改签方案")).to_have_count(0)
            expect(page.locator("#quoteDetails")).to_contain_text(quote_id)
            require(self.writes == writes_after_selection and self.http("GET", f"/quotes/{quote_id}") == quote,
                    "comparison_replaced_cancellation_quote")
            self.record(self.stage)

            self.stage = "confirmation_required"
            submit_path = f"/quotes/{quote_id}/submit"
            denied = self.http("POST", submit_path, actor="operator",
                               body={"digest": quote["digest"], "idempotency_key": "before-owner-confirmation"},
                               expected=409)
            require(denied["detail"] == "confirmation_required" and self.snapshot_booking() == before,
                    "unconfirmed_cancellation_was_applied")
            page.locator("#ownerConsent").check()
            page.locator("#confirmQuote").click()
            expect(page.locator("#quoteState")).to_have_text("旅客已确认")
            require(self.snapshot_booking() == before, "confirmation_changed_payment_or_inventory")
            self.record(self.stage)

            self.stage = "operator_submit_with_lost_reply"
            login("operator")
            load_quote(quote_id)
            expect(page.locator("#quoteState")).to_have_text("旅客已确认")
            page.locator("#operatorConsent").check()
            page.locator("#submitQuote").click()
            expect(page.locator("#notice")).to_contain_text("操作结果尚未确认")
            page.locator("#checkReceipt").click()
            expect(page.locator("#receiptDetails")).to_contain_text("已办理")
            receipt = self.http("GET", f"/quotes/{quote_id}/receipt")["receipt"]
            require(receipt["signed_delta_cents"] == -90000 and receipt["payment_id"] == PAYMENT
                    and receipt["operation"] == "cancel_refund"
                    and receipt["reservation_id"] == ORDER and len(submissions) == 1,
                    "cancellation_receipt_not_unique")
            expect(page.locator("#receiptDetails")).to_contain_text(receipt["receipt_id"])
            after = self.snapshot_booking()
            require(after["balance"] == before["balance"] + 900
                    and after["original_seats"] == before["original_seats"] + 1
                    and after["target_seats"] == before["target_seats"]
                    and after["order"]["status"] == "cancelled"
                    and after["order"]["flights"] == before["order"]["flights"]
                    and len(after["receipt"]) == len(after["ledger"]) == 1
                    and after["ledger"][0]["signed_amount_cents"] == -90000
                    and after["ledger"][0]["external_payment_executed"] is False, "cancellation_effects_invalid")
            self.record(self.stage)

            self.stage = "idempotent_refund_and_restart"
            replayed = self.http("POST", submit_path, actor="operator", body=submissions[0])
            require(replayed == {**receipt, "replayed": True} and self.snapshot_booking() == after,
                    "repeat_submit_refunded_twice")
            load_quote(change_quote_id)
            expect(page.locator("#quoteState")).to_have_text("已被更新")
            expect(page.locator("#submitQuote")).to_be_disabled()
            require(self.snapshot_booking() == after, "stale_change_booking_effect")
            self.record("prior_change_quote_is_superseded")
            self.restart()
            page.reload(wait_until="networkidle")
            login("traveler-refund")
            post(f"查看办理结果 {quote_id}")
            expect(log).to_contain_text(receipt["receipt_id"])
            require(self.snapshot_booking() == after and self.http("GET", f"/receipts/{receipt['receipt_id']}") == receipt,
                    "restart_lost_receipt")
            self.record(self.stage)

            self.stage = "local_fixture_boundary"
            self.record(self.stage, not page_errors and not self.external_requests and sum(
                path.endswith("/agent-runs") for path in self.writes) == 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    output = (ROOT / args.output).absolute()
    require(output.parent == ROOT / "evidence" and output.name.startswith("airline-refund-comparison-")
            and not output.exists() and not output.is_symlink(), "new_refund_replay_output_required")
    output.mkdir(mode=0o700)
    replay = RefundReplay()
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
