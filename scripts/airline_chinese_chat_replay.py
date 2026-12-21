#!/usr/bin/env python3
"""Repeat the Chinese payment/quote interaction against an isolated fixture."""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts/airline_chinese_web.py"
ORDER = "0BMOWC"
INITIAL = "请帮我改签至HAT008航班，经济舱，用礼品卡gift_card_1617909支付。"
DATE = "目标日期是2024年5月16日。"
CARDS = "当前有哪些可以使用的卡，余额多少"
LITTLE_CARD = "请改签至2024年5月16日的HAT008航班，经济舱，用礼品卡gift_card_5483230支付。"
BIG_CARD = "请改用我已登记的礼品卡gift_card_1617909支付。"
NON_MUTATING = (
    "不要改签至2024年5月16日",
    "谢谢，HAT008",
    "请改签至2024年5月16日或2024年5月17日的HAT008航班。",
)
SOURCES = (
    CLI, Path(__file__).resolve(),
    ROOT / "web/airline-chinese/chat.js", ROOT / "web/airline-chinese/chinese.js",
    ROOT / "web/airline/app.js", ROOT / "requirements/airline-agent.lock",
)


class ReplayError(RuntimeError):
    """Failure labels contain no browser data or credentials."""


def require(condition, label):
    if not condition:
        raise ReplayError(label)


def source_hashes():
    return {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in SOURCES}


def child_environment():
    return {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "TZ") if key in os.environ} | {
        "PYTHONDONTWRITEBYTECODE": "1", "LANGCHAIN_TRACING": "false",
        "LANGCHAIN_TRACING_V2": "false", "LANGSMITH_TRACING": "false",
        "PLAYWRIGHT_BROWSERS_PATH": str(ROOT / "runtime/browser-cache"),
        "FONTCONFIG_FILE": str(ROOT / "runtime/browser-fonts/fonts.conf"),
    }


def read_api(port, path, token=None):
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        client.request("GET", path, headers={"Authorization": "Bearer " + token} if token else {})
        response = client.getresponse()
        require(response.status == 200, "loopback_get_rejected")
        return json.loads(response.read())
    finally:
        client.close()


def ephemeral_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


class Replay:
    def __init__(self):
        self.state = ROOT / "runtime" / ("airline-zh-review-" + uuid4().hex)
        self.identity = None
        self.server = None
        self.port = ephemeral_port()
        self.origin = f"http://127.0.0.1:{self.port}"
        self.token = None
        self.checks = []
        self.stage = "init"
        self.writes = []
        self.external_requests = 0

    def cmd(self, *args):
        return [sys.executable, str(CLI), "--state", str(self.state), *map(str, args)]

    def start(self):
        require(not self.state.exists() and not self.state.is_symlink(), "state_name_collision")
        with subprocess.Popen(self.cmd("--init"), cwd=ROOT, env=child_environment(),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as init:
            try:
                code = init.wait(timeout=25)
            except subprocess.TimeoutExpired:
                init.kill()
                init.wait(timeout=5)
                raise ReplayError("fixture_init_timeout") from None
        require(code == 0 and self.state.is_dir() and not self.state.is_symlink(), "fixture_init_failed")
        stat = self.state.stat()
        self.identity = stat.st_dev, stat.st_ino
        data = json.loads((self.state / "credentials.json").read_bytes())
        self.token = data["accounts"]["traveler-charge"]["token"]
        require(bool(self.token), "fixture_test_identity_missing")
        self.stage = "startup"
        self.server = subprocess.Popen(self.cmd("--port", self.port), cwd=ROOT, env=child_environment(),
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            require(self.server.poll() is None, "fixture_server_exited")
            try:
                caps = read_api(self.port, "/agent-capabilities")
                session = read_api(self.port, "/session", self.token)
            except (OSError, http.client.HTTPException):
                time.sleep(.05)
                continue
            require(caps["mode"] == "fixture" and not caps["real_model_configured"] and caps["chinese_business_input"],
                    "expected_fixture_capabilities")
            require(session["role"] == "traveler" and session["workspace"] == data["workspace"],
                    "unexpected_loopback_instance")
            return
        raise ReplayError("fixture_server_not_ready")

    def stop(self):
        if self.server and self.server.poll() is None:
            self.server.terminate()
            try:
                self.server.wait(timeout=6)
            except subprocess.TimeoutExpired:
                self.server.kill()
                self.server.wait(timeout=5)
        if self.identity is not None:
            stat = self.state.lstat()
            require(not self.state.is_symlink() and (stat.st_dev, stat.st_ino) == self.identity,
                    "refusing_unowned_state_cleanup")
            shutil.rmtree(self.state)

    def read(self, path):
        return read_api(self.port, path, self.token)

    def snapshot(self, request_id):
        app = self.read(f"/requests/{request_id}")
        current = self.read(f"/requests/{request_id}/agent-runs/current")["run"]
        return (app["revision"], app["quote_id"], app["text"],
                current["run_id"] if current else None, current["counters"] if current else None)

    def browser_checks(self):
        from playwright.sync_api import expect, sync_playwright

        page_errors = []
        held = {"active": False, "run": None, "drop_quote_response": False}

        def route_request(route):
            url = route.request.url
            if not url.startswith(self.origin + "/"):
                self.external_requests += 1
                route.abort()
                return
            path = url[len(self.origin):]
            if held["drop_quote_response"] and route.request.method == "POST" and path.endswith("/quotes"):
                held["drop_quote_response"] = False
                response = route.fetch(max_redirects=0)
                require(response.ok, "quote_must_be_saved_before_dropping_response")
                route.abort()
            elif held["active"] and route.request.method == "POST" and path.endswith("/agent-runs"):
                response = route.fetch(max_redirects=0)
                payload = response.json()
                if response.ok and payload.get("run_id"):
                    held["run"] = payload["run_id"]
                    payload.update(state="running", action=None, transcript=None)
                    route.fulfill(response=response, json=payload)
                else:
                    route.fulfill(response=response)
            elif held["active"] and held["run"] and path == f"/agent-runs/{held['run']}":
                response = route.fetch(max_redirects=0)
                payload = response.json()
                if response.ok:
                    payload.update(state="running", action=None, transcript=None)
                    route.fulfill(response=response, json=payload)
                else:
                    route.fulfill(response=response)
            else:
                route.continue_()

        with sync_playwright() as pw, pw.chromium.launch(headless=True, env=child_environment()) as browser:
            page = browser.new_page()
            page.set_default_timeout(6000)
            page.on("pageerror", lambda _error: page_errors.append(True))
            page.on("request", lambda req: self.writes.append(req.url[len(self.origin):])
                    if req.url.startswith(self.origin + "/") and req.method != "GET" else None)
            page.route("**/*", route_request)
            page.goto(self.origin, wait_until="networkidle")
            page.locator("#token").fill(self.token)
            page.locator("#loginForm button[type=submit]").click()
            expect(page.locator("#chineseOrderAccess")).to_contain_text("已读取")
            expect(page.locator("#createQuote")).to_be_hidden()
            expect(page.locator("#agentEvents")).to_be_hidden()
            page.locator("#reservationSelect").select_option(ORDER)
            expect(page.locator("#reservationDetails")).to_be_visible()
            textbox = page.get_by_role("textbox", name="改签消息")
            send = page.get_by_role("button", name="发送", exact=True)
            log = page.get_by_role("log")

            def post(text):
                textbox.fill(text)
                send.click()

            def last_answer():
                return log.locator(".chat-bubble:not(.traveler-message)").last

            self.stage = "card_query_before_application"
            post(CARDS)
            for balance in ("272.00", "121.00", "3.00"):
                expect(last_answer()).to_contain_text(balance)
            require(not self.writes, "payment_read_created_an_application")
            self.checks.append(self.stage)

            self.stage = "preview_followup_before_application"
            post("请查一下2024年5月16日改签需要多少钱")
            expect(last_answer()).to_contain_text("请提供目标航班号")
            post("HAT008")
            expect(last_answer()).to_contain_text("共需补差 42.00")
            require(not self.writes and not page.locator('#lookupRequestId').input_value(),
                    "preview_followup_created_an_application")
            self.checks.append(self.stage)

            self.stage = "card_query_while_agent_pending"
            held["active"] = True
            post(INITIAL)
            expect(page.locator("#agentState")).to_have_text("运行中")
            app_id = page.locator("#lookupRequestId").input_value()
            require(bool(re.fullmatch(r"[a-f0-9]{32}", app_id)), "application_id_invalid")
            writes = self.writes[:]
            page.get_by_role("button", name="查看付款方式", exact=True).click()
            expect(last_answer()).to_contain_text("272.00")
            require(self.writes == writes, "pending_payment_read_wrote")
            held["active"] = False
            expect(log).to_contain_text("请告诉我目标出发日期", timeout=12000)
            require(self.snapshot(app_id)[4]["total_models"] == 3, "unexpected_first_turn_model_count")
            self.checks.append(self.stage)

            self.stage = "m04_missing_date_then_quote"
            post(DATE)
            expect(page.locator("#quoteDetails")).to_contain_text("需补差 42.00", timeout=12000)
            quote_before = self.snapshot(app_id)
            require(quote_before[0] == 2 and quote_before[1] and quote_before[4]["total_models"] == 7,
                    "unexpected_m04_revision_or_budget")
            expect(page.get_by_text("报价核验信息", exact=True)).to_be_visible()
            expect(page.locator("#quoteDetails").get_by_text("方案摘要", exact=False)).to_be_hidden()
            writes = self.writes[:]
            post("查看办理结果")
            expect(last_answer()).to_contain_text("暂未查到这份方案的办理凭据")
            require(self.writes == writes and self.snapshot(app_id) == quote_before, "receipt_lookup_wrote")
            self.checks.append(self.stage)

            self.stage = "read_only_queries_and_negation_preserve_quote"
            page.locator("#ownerConsent").check()
            writes = self.writes[:]
            post(CARDS)
            expect(last_answer()).to_contain_text("272.00")
            post("如果改到2024年5月16日需要多少钱")
            expect(last_answer()).to_contain_text("按当前方案中的目标航班查询")
            expect(last_answer()).to_contain_text("共需补差 42.00")
            post("请帮我查一下能否改签至2024年5月16日的HAT008航班")
            expect(last_answer()).to_contain_text("HAT008（经济舱）目前可改，剩余 19 座")
            expect(last_answer()).to_contain_text("未核验付款方式")
            for text in NON_MUTATING:
                post(text)
                expect(log.locator(".traveler-message").last).to_contain_text(text)
                expect(textbox).to_have_value("")
            require(self.writes == writes, "read_only_or_negated_input_wrote")
            require(self.snapshot(app_id) == quote_before, "read_only_input_changed_request_quote_or_budget")
            expect(page.locator("#ownerConsent")).to_be_checked()
            self.checks.append(self.stage)

            self.stage = "m05_exact_path_bad_card_then_good_card"
            runs = sum(path.endswith("/agent-runs") for path in self.writes)
            post(LITTLE_CARD)
            expect(last_answer()).to_contain_text("礼品卡余额不足", timeout=12000)
            bad = self.snapshot(app_id)
            require(bad[0] == 3 and bad[1] is None, "failed_reprice_retained_active_quote")
            expect(page.locator("#confirmQuote")).to_be_disabled()
            post(BIG_CARD)
            expect(page.locator("#quoteDetails")).to_contain_text("需补差 42.00", timeout=12000)
            fresh = self.snapshot(app_id)
            require(fresh[0] == 4 and fresh[1] and fresh[1] != quote_before[1], "new_payment_quote_missing")
            require(sum(path.endswith("/agent-runs") for path in self.writes) == runs, "deterministic_reprice_started_agent")
            self.checks.append(self.stage)

            self.stage = "manual_itinerary_edits_invalidate_chat_payment_shortcut"
            page.get_by_text("验收工具", exact=True).click()
            page.get_by_text("手工操作", exact=True).click()
            page.locator("#targetDate").fill("2024-05-17")
            page.locator("#targetDate").dispatch_event("change")
            expect(page.locator("#quoteDetails")).not_to_contain_text("需补差")
            writes = self.writes[:]
            post(BIG_CARD)
            expect(log.locator(".traveler-message").last).to_contain_text(BIG_CARD)
            expect(last_answer()).to_contain_text(re.compile("航班|行程"))
            expect(textbox).to_have_value("")
            require(self.writes == writes, "bare_card_change_reused_old_manual_itinerary")
            require(self.snapshot(app_id) == fresh, "rejected_bare_change_wrote_to_application")
            self.checks.append(self.stage)

            self.stage = "lost_manual_quote_response_restores_saved_quote_without_replay"
            page.locator("#targetDate").fill("2024-05-16")
            page.locator("#searchFlights").click()
            target = page.locator("#flightResults label").filter(has_text="HAT008")
            target.locator('input[type="radio"]').check()
            page.locator("#paymentSelect").select_option("gift_card_1617909")
            held["drop_quote_response"] = True
            page.locator("#createQuote").click()
            expect(page.locator("#quoteDetails")).to_contain_text("核价结果尚未确认")
            expect(page.locator("#createQuote")).to_be_disabled()
            writes = self.writes[:]
            saved = self.snapshot(app_id)
            require(saved[1] and saved[1] != fresh[1], "saved_manual_quote_missing")
            page.get_by_role("button", name="查看本轮结果", exact=True).click()
            expect(page.locator("#quoteDetails")).to_contain_text("需补差 42.00")
            expect(page.locator("#lookupQuoteId")).to_have_value(saved[1])
            require(self.writes == writes and self.snapshot(app_id) == saved, "manual_quote_recovery_wrote")
            self.checks.append(self.stage)

            self.stage = "refresh_restores_budget_when_latest_revision_has_no_run"
            page.locator("#supplementText").fill("保留原来指定的航班。")
            page.locator("#supplement").click()
            expect(page.locator("#requestInfo")).to_contain_text("修订 5")
            page.get_by_text("运行与政策详情", exact=True).click()
            page.locator("#startAgent").click()
            expect(page.locator("#agentState")).to_have_text("方案就绪", timeout=12000)
            page.locator("#supplementText").fill("保留原来指定的航班。")
            page.locator("#supplement").click()
            expect(page.locator("#requestInfo")).to_contain_text("修订 6")
            page.locator("#startAgent").click()
            expect(page.locator("#agentState")).to_have_text("预算或时限停止", timeout=12000)
            page.locator("#supplementText").fill("保留原来指定的航班。")
            page.locator("#supplement").click()
            expect(page.locator("#requestInfo")).to_contain_text("修订 7")
            page.reload()
            page.locator("#token").fill(self.token)
            page.locator("#loginForm button[type=submit]").click()
            expect(page.locator("#chineseOrderAccess")).to_contain_text("已读取")
            writes = self.writes[:]
            post(f"恢复申请 {app_id}")
            expect(page.get_by_text("累计 Agent 预算已用完。仍可查询航班、差额和付款方式。")).to_be_visible()
            require(self.writes == writes, "chat_restore_wrote")
            post("查看办理结果")
            expect(last_answer()).to_contain_text("查看办理结果 方案ID")
            require(self.writes == writes, "receipt_help_wrote")
            writes = self.writes[:]
            post(INITIAL)
            expect(page.locator("#notice")).to_contain_text("累计 Agent 预算已用完")
            require(self.writes == writes and self.snapshot(app_id)[0] == 7, "restored_budget_check_wrote")
            self.checks.append(self.stage)

            require(not page_errors, "page_script_error")
            require(not self.external_requests, "unexpected_external_browser_request")
            require(not any(path.endswith(("/confirm", "/submit")) for path in self.writes),
                    "unexpected_business_confirmation_or_submit")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    output = (ROOT / args.output).absolute()
    require(output.parent == ROOT / "evidence" and output.name.startswith("airline-chinese-chat-")
            and not output.exists() and not output.is_symlink(), "new_chat_replay_output_required")
    output.mkdir(mode=0o700)
    replay = Replay()
    frozen = source_hashes()
    status = "failed"
    failure = None
    try:
        replay.start()
        replay.stage = "browser_setup"
        environment = child_environment()
        os.environ.clear()
        os.environ.update(environment)
        replay.browser_checks()
        require(source_hashes() == frozen, "sources_changed_during_replay")
        status = "passed"
    except ReplayError as error:
        failure = str(error)
    except Exception as error:
        # Playwright errors can embed DOM values; store only a type and stage.
        failure = type(error).__name__
    finally:
        try:
            replay.stop()
        except Exception as error:
            status, failure = "failed", "cleanup_" + type(error).__name__
    report = {
        "status": status, "failed_stage": replay.stage if failure else None, "failure_code": failure,
        "checks": replay.checks, "check_count": len(replay.checks),
        "provider_calls": 0, "external_browser_requests": replay.external_requests,
        "temporary_state_removed": not replay.state.exists(),
        "agent_starts": sum(path.endswith("/agent-runs") for path in replay.writes),
        "bound_source_sha256": frozen,
    }
    with (output / "report.json").open("x", encoding="utf-8") as dst:
        json.dump(report, dst, ensure_ascii=False, indent=2)
        dst.write("\n")
    print(json.dumps({key: report[key] for key in ("status", "check_count", "failed_stage", "failure_code")}))
    return int(status != "passed")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ReplayError as error:
        raise SystemExit(str(error)) from None
