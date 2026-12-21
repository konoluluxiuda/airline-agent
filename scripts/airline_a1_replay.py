#!/usr/bin/env python3
"""Isolated A1 browser/business replay. No model, remote write or existing state.

Run with the prepared Python environment; uses its existing Playwright browser.
The evidence directory must be new. Only this replay's temporary state is removed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / "runtime/browser-cache"))
if (ROOT / "runtime/browser-fonts/fonts.conf").is_file():
    os.environ.setdefault("FONTCONFIG_FILE", str(ROOT / "runtime/browser-fonts/fonts.conf"))

import httpx
from playwright.sync_api import expect, sync_playwright

from support_workbench.airline.bootstrap import initialize_state, validate_port
from support_workbench.airline.repository import SQLiteRepository


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--port", type=int, default=18196)
    args = parser.parse_args()
    validate_port(args.port)
    output = (ROOT / args.out).resolve()
    if output.parent != ROOT / "evidence" or not output.name.startswith("airline-a1-"):
        parser.error("--out must be a new evidence/airline-a1-* directory")
    output.mkdir(mode=0o700, exist_ok=False)
    temporary = ROOT / "runtime" / ("airline-replay-" + uuid4().hex)
    server = None
    state = None
    credentials = {}
    checks, browser_errors = [], []
    result = {"status": "failed", "mode": "sqlite-reference",
              "model_calls": 0, "real_payments": False, "checks": checks,
              "limitations": ["Deterministic business/UI replay, not Agent quality.",
                              "SQLite only; PostgreSQL not exercised."]}

    def record(name, condition):
        if not condition:
            raise AssertionError(name)
        checks.append(name)

    def start_server():
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts/airline_web.py"),
             "--sqlite-reference", "--state", str(temporary), "--port", str(args.port)],
            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    response = httpx.get(base + "/", timeout=1, trust_env=False)
                    if response.status_code == 200:
                        return process
                except httpx.HTTPError:
                    pass
                time.sleep(0.05)
            raise RuntimeError("replay_server_not_ready")
        except BaseException:
            stop_server(process)
            raise

    def stop_server(process):
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)

    base = "http://127.0.0.1:" + str(args.port)
    try:
        state = initialize_state(temporary)
        credentials = json.loads((temporary / "credentials.json").read_text())["accounts"]
        server = start_server()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1050})
            page.on("pageerror", lambda error: browser_errors.append(type(error).__name__))
            page.goto(base, wait_until="networkidle")

            def login(alias, role):
                result["stage"] = "login-" + alias
                page.locator("#token").fill(credentials[alias]["token"])
                page.locator('#loginForm button[type="submit"]').click()
                expect(page.locator("#identity")).to_contain_text(role)
                expect(page.locator("#token")).to_have_value("")

            def select_order(order):
                page.locator("#loadOrders").click()
                expect(page.locator(f'#reservationSelect option[value="{order}"]')).to_have_count(1)
                page.locator("#reservationSelect").select_option(order)
                expect(page.locator("#reservationDetails")).to_contain_text(order)
                page.locator("#createRequest").click()
                expect(page.locator("#requestInfo")).to_contain_text("修订 1")

            login("traveler-charge", "旅客")
            select_order("0BMOWC")
            page.locator("#searchFlights").click()
            expect(page.locator("#flightResults")).to_contain_text("需要补充")
            record("missing_date_requests_information_in_page", True)
            page.locator("#targetDate").fill("2024-05-16")
            page.locator("#targetCabin").select_option("economy")
            page.locator("#searchFlights").click()
            candidate = page.locator("#flightResults label").filter(has_text="HAT008")
            expect(candidate).to_have_count(1)
            candidate.locator("input").check()
            page.locator("#paymentId").fill("gift_card_1617909")
            page.locator("#createQuote").click()
            expect(page.locator("#quoteDetails")).to_contain_text("需补差 42.00")
            expect(page.locator("#quoteDetails")).to_contain_text("159.00")
            quote_id = page.locator("#lookupQuoteId").input_value()
            record("historical_fare159_two_passengers_delta4200", bool(quote_id))
            expect(page.locator("#quoteDetails details")).not_to_have_count(0)
            page.screenshot(path=str(output / "01-traveler-quote.png"), full_page=True)
            page.locator("#ownerConsent").check()
            page.locator("#confirmQuote").click()
            expect(page.locator("#quoteState")).to_have_text("旅客已确认")

            with httpx.Client(base_url=base, trust_env=False) as client:
                headers = {"Authorization": "Bearer " + credentials["traveler-charge"]["token"]}
                quote = client.get("/quotes/" + quote_id, headers=headers).json()
                response = client.post("/quotes/" + quote_id + "/submit", headers=headers,
                                       json={"digest": quote["digest"], "idempotency_key": "blocked-traveler"})
                record("traveler_cannot_submit_even_after_own_confirmation", response.status_code == 403)
                other = {"Authorization": "Bearer " + credentials["traveler-refund"]["token"]}
                record("another_owner_cannot_read_quote", client.get("/quotes/" + quote_id, headers=other).status_code == 403)

            login("operator", "办理人员")
            expect(page.locator("#lookupQuoteId")).to_have_value("")
            record("identity_switch_clears_business_state", "159.00" not in page.locator("#quoteDetails").inner_text())
            record("identity_switch_clears_previous_payment_hint", "gift_card_1617909" not in page.locator("#paymentHint").inner_text())
            page.locator("#lookupQuoteId").fill(quote_id)
            page.locator("#loadQuote").click()
            expect(page.locator("#quoteState")).to_have_text("旅客已确认")
            record("operator_reads_traveler_confirmation", True)
            page.locator("#operatorConsent").check()
            page.locator("#submitQuote").click()
            expect(page.locator("#receiptDetails")).to_contain_text("已办理")
            record("operator_submission_shows_committed_receipt", True)
            receipt_text = page.locator("#receiptDetails").inner_text()
            page.screenshot(path=str(output / "02-operator-receipt.png"), full_page=True)
            page.locator("#checkReceipt").click()
            expect(page.locator("#notice")).to_contain_text("已核对持久办理记录")
            expect(page.locator("#receiptDetails")).to_contain_text("已办理")
            record("receipt_query_returns_same_content", page.locator("#receiptDetails").inner_text() == receipt_text)
            record("operator_commit_and_read_receipt_without_resubmit", True)

            stop_server(server)
            server = start_server()
            page.reload(wait_until="networkidle")
            expect(page.locator("#identity")).to_contain_text("尚未连接")
            login("operator", "办理人员")
            page.locator("#lookupQuoteId").fill(quote_id)
            page.locator("#loadQuote").click()
            expect(page.locator("#quoteState")).to_have_text("已办理")
            page.locator("#checkReceipt").click()
            expect(page.locator("#notice")).to_contain_text("已核对持久办理记录")
            expect(page.locator("#receiptDetails")).to_contain_text("已办理")
            record("restarted_receipt_query_returns_same_content", page.locator("#receiptDetails").inner_text() == receipt_text)
            record("process_restart_and_page_refresh_recover_same_receipt", True)

            login("traveler-refund", "旅客")
            select_order("00GMVN")
            page.locator("#targetDate").fill("2024-05-16")
            page.locator("#targetCabin").select_option("business")
            page.locator("#searchFlights").click()
            candidate = page.locator("#flightResults label").filter(has_text="HAT204")
            expect(candidate).to_have_count(1)
            candidate.locator("input").check()
            page.locator("#paymentId").fill("credit_card_3029145")
            page.locator("#createQuote").click()
            expect(page.locator("#quoteDetails")).to_contain_text("应退差 643.00")
            expect(page.locator("#quoteDetails")).to_contain_text("900.00")
            refund_id = page.locator("#lookupQuoteId").input_value()
            record("historical_fare900_refund64300_in_page", bool(refund_id))
            page.locator("#ownerConsent").check()
            page.locator("#confirmQuote").click()
            expect(page.locator("#quoteState")).to_have_text("旅客已确认")
            login("operator", "办理人员")
            page.locator("#lookupQuoteId").fill(refund_id)
            page.locator("#loadQuote").click()
            expect(page.locator("#quoteState")).to_have_text("旅客已确认")
            page.locator("#operatorConsent").check()
            page.locator("#submitQuote").click()
            expect(page.locator("#receiptDetails")).to_contain_text("-643.00")
            record("refund_confirmation_and_operator_commit_in_page", True)
            page.screenshot(path=str(output / "03-refund-receipt.png"), full_page=True)

            login("traveler-basic", "旅客")
            select_order("1KUOX2")
            page.locator("#targetDate").fill("2024-05-16")
            page.locator("#targetCabin").select_option("economy")
            page.locator("#searchFlights").click()
            expect(page.locator("#flightResults label").first).to_be_visible()
            page.locator("#flightResults label input").first.check()
            payment = page.locator("#paymentOptions option").first.get_attribute("value")
            page.locator("#paymentId").fill(payment)
            page.locator("#createQuote").click()
            expect(page.locator("#notice")).to_contain_text("不符合本实例政策")
            page.screenshot(path=str(output / "04-basic-refusal.png"), full_page=True)
            record("basic_date_change_denied_in_page", True)
            login("viewer", "只读身份")
            record("viewer_session_connected", True)
            result["stage"] = "viewer-controls"
            expect(page.locator("#loadPolicy")).to_be_disabled()
            expect(page.locator("#loadOrders")).to_be_disabled()
            record("viewer_has_no_booking_or_policy_controls", True)
            record("no_uncaught_browser_errors", not browser_errors)
            browser.close()

        repo = SQLiteRepository(temporary / "airline.sqlite3")
        repo.initialize()
        with repo.transaction(state.workspace) as tx:
            order = tx.get("reservation", "0BMOWC")["data"]
            owner = state.metadata["accounts"]["traveler-charge"]["owner_id"]
            profile = tx.get("profile", owner)["data"]
            old = tx.get("flight", "HAT250@2024-05-17")["data"]
            new = tx.get("flight", "HAT008@2024-05-16")["data"]
            refund_old = tx.get("flight", "HAT204@2024-05-21")["data"]
            refund_new = tx.get("flight", "HAT204@2024-05-16")["data"]
            refund_owner = state.metadata["accounts"]["traveler-refund"]["owner_id"]
            refund_profile = tx.get("profile", refund_owner)["data"]
            source = json.loads((ROOT / state.metadata["sources"]["db"]["path"]).read_text())
            receipts, ledger = tx.list("receipt"), tx.list("ledger")
            record("persisted_order_target_matches_confirmed_proposal", order["flights"][0]["flight_number"] == "HAT008")
            record("persisted_gift_balance272_to230", profile["payment_methods"]["gift_card_1617909"]["amount"] == 230)
            record("old_seats3_to5_and_new_seats19_to17", old["available_seats"]["economy"] == 5 and new["available_seats"]["economy"] == 17)
            record("refund_seats7_to8_and18_to17", refund_old["available_seats"]["business"] == 8 and refund_new["available_seats"]["business"] == 17)
            expected_profile = {"user_id": refund_owner,
                                "payment_methods": source["users"][refund_owner]["payment_methods"]}
            record("refund_credit_profile_not_invented_or_mutated", refund_profile == expected_profile)
            record("two_commits_have_exactly_two_receipts_and_ledgers", len(receipts) == 2 and len(ledger) == 2)
        manifest = json.loads((ROOT / "runtime/container-image.json").read_text())
        mismatches = [name for name, expected in manifest["source_hashes"].items()
                      if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != expected]
        record("frozen_support_runtime_hashes_unchanged", not mismatches)
        result.update(status="passed", stage="completed", check_count=len(checks), frozen_files_checked=len(manifest["source_hashes"]),
                      source_commit=state.metadata["upstream_commit"], browser_errors=browser_errors)
    except Exception as error:
        # No raw exceptions, credentials, browser traces or typed token fields.
        result["failure_type"] = type(error).__name__
        result["failed_after_check"] = checks[-1] if checks else None
        if state is not None:
            message = str(error)
            for entry in credentials.values():
                message = message.replace(entry["token"], "[redacted]")
            (output / "failure.txt").write_text(message[:4000] + "\n")
    finally:
        stop_server(server)
        if temporary.is_dir() and temporary.parent == ROOT / "runtime" and temporary.name.startswith("airline-replay-"):
            shutil.rmtree(temporary)
        result["temporary_state_removed"] = not temporary.exists()
        (output / "report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
