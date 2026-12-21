#!/usr/bin/env python3
"""Verify the role handoff in a named workbench across process restarts."""

from argparse import ArgumentParser
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
from selectors import DefaultSelector, EVENT_READ
import shutil
import subprocess
import sys
import time
from uuid import uuid4

from airline_postgres_aftersales_replay import COMPARISON, ORDER, browser_environment
from airline_postgres_replay import ROOT, require


API_PORT = 18250
LAUNCHER = ROOT / "scripts/airline_postgres_interview_demo.py"
SOURCES = (
    "scripts/airline_postgres_case_replay.py",
    "scripts/airline_postgres_interview_demo.py",
    "scripts/airline_postgres_web.py",
    "scripts/airline_postgres_replay.py",
    "scripts/airline_postgres_probe.py",
    "scripts/airline_chinese_web.py",
    "scripts/airline_aftersales_cases.py",
    "src/support_workbench/airline/service.py",
    "src/support_workbench/airline/cancellation.py",
    "web/airline/app.js",
    "web/airline-chinese/chat.js",
)


def source_hashes():
    return {path: sha256((ROOT / path).read_bytes()).hexdigest() for path in SOURCES}


class CaseReplay:
    def __init__(self):
        self.name = "case-" + uuid4().hex[:10]
        self.state = ROOT / "runtime" / f"airline-a12-desk-{self.name}"
        self.database = ROOT / "runtime" / f"airline-a12-db-desk-{self.name}"
        self.lock = self.state.with_name(self.state.name + ".lock")
        require(all(not path.exists() and not path.is_symlink() for path in (self.state, self.database, self.lock)),
                "new_workspace_collision")
        self.owns_workspace = False
        self.stopped = True
        self.checks = []
        self.receipt = None
        self.stage = "launch"

    @contextmanager
    def workbench(self, *, resumed):
        process = subprocess.Popen(
            [sys.executable, str(LAUNCHER), "--offline", "--workspace", self.name, "--port", str(API_PORT)],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.stopped = False
        try:
            deadline = time.monotonic() + 45
            with DefaultSelector() as reader:
                reader.register(process.stdout, EVENT_READ)
                while time.monotonic() < deadline and process.poll() is None:
                    if not reader.select(.25):
                        continue
                    line = process.stdout.readline()
                    if not line:
                        break
                    event = json.loads(line)
                    if event.get("status") == "ready":
                        require(event.get("state") == str(self.state), "unexpected_workspace_state")
                        self.owns_workspace = True
                        require(event.get("mode") == "local_fixture" and event.get("resumed") is resumed
                                and event.get("provider_calls") == 0,
                                "expected_offline_workspace_mode_missing")
                        yield event["url"]
                        return
            raise RuntimeError("workbench_ready_timeout")
        finally:
            if process.poll() is None:
                process.terminate()
            output, _ = process.communicate(timeout=30)
            self.stopped = process.returncode == 0 and any(
                json.loads(line).get("workspace_retained") is True for line in output.splitlines()
            )
            require(self.stopped, "named_workspace_shutdown_unconfirmed")

    def cleanup(self):
        if self.owns_workspace and self.stopped:
            for path in (self.state, self.database):
                shutil.rmtree(path)
            self.lock.unlink()
        return all(not path.exists() for path in (self.state, self.database, self.lock))

    @staticmethod
    def traveler(page, url):
        from playwright.sync_api import expect

        page.goto(url)
        expect(page.get_by_role("region", name="我的售后")).to_be_visible()
        return page.get_by_role("region", name="我的售后")

    @staticmethod
    def manager(page, url):
        from playwright.sync_api import expect

        page.goto(url)
        page.get_by_role("combobox", name="演示身份").select_option("operator")
        expect(page.get_by_role("region", name="待办理方案")).to_be_visible()
        return page.get_by_role("region", name="待办理方案")

    def execute(self):
        from playwright.sync_api import expect, sync_playwright

        with browser_environment() as environment, sync_playwright() as playwright, \
                playwright.chromium.launch(headless=True, env=environment) as browser:
            self.stage = "traveler_confirmation"
            with self.workbench(resumed=False) as url:
                context = browser.new_context()
                traveler = context.new_page()
                self.traveler(traveler, url)
                traveler.locator("#reservationSelect").select_option(ORDER)
                traveler.get_by_role("textbox", name="改签消息").fill(COMPARISON)
                traveler.get_by_role("button", name="发送", exact=True).click()
                choice = traveler.get_by_role("button", name="选择取消退款方案")
                read = traveler.get_by_role("button", name="查询本轮退改分析")
                for _ in range(30):
                    if choice.is_visible():
                        break
                    if read.is_visible() and read.is_enabled():
                        read.click()
                    traveler.wait_for_timeout(250)
                choice.click()
                expect(traveler.locator("#quoteDetails")).to_contain_text("900.00")
                self.checks.append("chat_creates_refund_proposal")
                queue = self.manager(context.new_page(), url)
                expect(queue).to_contain_text("暂无已确认的待办理方案")
                self.checks.append("draft_excluded_from_operator_queue")
                traveler.locator("#ownerConsent").check()
                traveler.get_by_role("button", name="旅客明确确认方案").click()
                expect(traveler.locator("#quoteState")).to_have_text("旅客已确认")
                self.checks.append("traveler_confirmation_persisted")
                context.close()

            self.stage = "operator_after_restart"
            with self.workbench(resumed=True) as url:
                context = browser.new_context()
                operator = context.new_page()
                queue = self.manager(operator, url)
                expect(queue.get_by_role("listitem").filter(has_text=ORDER)).to_contain_text("旅客已确认")
                queue.get_by_role("button", name="查看方案").click()
                expect(operator.locator("#quoteDetails")).to_contain_text("900.00")
                self.checks.append("confirmed_work_found_after_restart_without_quote_id")
                operator.locator("#operatorConsent").check()
                operator.get_by_role("button", name="办理人员提交").click()
                expect(operator.locator("#quoteState")).to_have_text("已办理")
                receipt = operator.locator("#receiptDetails").get_by_text("凭据：", exact=True)
                self.receipt = receipt.locator("..").locator("span").last.inner_text()
                require(bool(self.receipt), "submitted_receipt_missing")
                expect(queue.get_by_role("listitem")).to_have_count(0)
                self.checks.append("submitted_work_removed_from_operator_queue")
                context.close()

            self.stage = "traveler_after_restart"
            with self.workbench(resumed=True) as url:
                context = browser.new_context()
                traveler = context.new_page()
                cases = self.traveler(traveler, url)
                entry = cases.get_by_role("listitem").filter(has_text=ORDER)
                expect(entry).to_contain_text("已办理")
                entry.get_by_role("button", name="打开售后").click()
                expect(traveler.locator("#receiptDetails")).to_contain_text(self.receipt)
                expect(traveler.locator("#receiptDetails")).to_contain_text("900.00")
                expect(traveler.locator("#reservationDetails")).to_contain_text("订单已取消")
                self.checks.append("traveler_reads_original_receipt_from_list_after_restart")
                context.close()


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    output = (ROOT / args.output).absolute()
    if (output.parent != ROOT / "evidence" or output.resolve() != output
            or not output.name.startswith("airline-postgres-cases-")):
        parser.error("use a new evidence/airline-postgres-cases-* directory")
    output.mkdir(mode=0o700)
    replay = CaseReplay()
    hashes = source_hashes()
    result = {"status": "failed", "provider_calls": 0, "real_airline_transactions": 0,
              "checks": replay.checks, "loopback_port": API_PORT, "source_sha256": hashes}
    try:
        replay.execute()
        result.update(status="passed", receipt=bool(replay.receipt))
    except Exception as error:
        result.update(stage=replay.stage, error_type=type(error).__name__)
        print(type(error).__name__, str(error), file=sys.stderr)
    finally:
        result["cleanup_confirmed"] = replay.cleanup()
        result["sources_unchanged_during_execution"] = source_hashes() == hashes
        if not (result["cleanup_confirmed"] and result["sources_unchanged_during_execution"]):
            result["status"] = "failed"
        (output / "report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": result["status"], "checks": len(replay.checks),
                      "report": str(output / "report.json")}, ensure_ascii=False))
    return int(result["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
