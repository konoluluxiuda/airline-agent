#!/usr/bin/env python3
"""Run a Chinese browser journey from PDF consultation to a simulated refund."""

from argparse import ArgumentParser
import json
from pathlib import Path
import re
import shutil
import socket
import time

from airline_postgres_aftersales_replay import (
    COMPARISON, ORDER, ROOT, START, TARGET, browser_environment, source_hashes,
)
from airline_postgres_pdf_replay import CORPUS, POLICY_QUESTION, Replay as PdfReplay
from airline_postgres_replay import local, probe, require
from airline_refund_comparison_replay import ORIGINAL_FLIGHT, PAYMENT, TARGET_FLIGHT


API_PORT = 18243


class Replay(PdfReplay):
    def __init__(self, output, corpus):
        super().__init__(output, corpus)
        self.port = API_PORT
        self.report.update(
            stage="postgresql_chinese_booking_journey",
            mode="local-postgresql-chromium-pdf-aftersales-and-simulated-refund",
            loopback_port=self.port,
            limitations=[
                "PostgreSQL, API, Chromium and the worker run on one host.",
                "The aftersales worker uses the V2 fixture transport.",
                "The voluntary cancellation follows one seeded simulated order.",
                "The fault harness defers delivery of the original browser submit until after the pending receipt check. "
                "Its response never reaches the browser.",
            ],
        )

    def execute(self):
        from support_workbench.airline.postgres_pdf_corpus import CORPUS_DIRECTORY, copy_corpus

        self.stage = "initialize"
        self.cluster.start()
        require(not self.state.exists(), "new_state_collision")
        digest = copy_corpus(self.corpus, self.staging_corpus)
        init = self.spawn("init", self.cli("init", "--config", self.cluster.app_config,
                                          "--provision-config", self.cluster.setup_config))
        self.state_owned = True
        init.wait(timeout=60)
        self.metadata = json.loads((self.state / "postgres-agent-state.json").read_bytes())
        credentials = json.loads((self.state / "credentials.json").read_bytes())
        self.tokens = {name: account["token"] for name, account in credentials["accounts"].items()}
        self.cluster.setup_config.unlink()
        self.cluster.app_config.unlink()
        shutil.rmtree(self.staging_corpus)
        self.start_api()
        installed = self.state / CORPUS_DIRECTORY / "catalog.json"
        self.record("independent_database_and_bound_pdf_catalog",
                    digest == self.report["corpus_catalog_sha256"] == local.digest(installed.read_bytes())
                    and self.pg_counts() == {"jobs": 0, "queue_dispatches": 0, "aftersales_dispatches": 0, "reviews": 0})
        self.browser_checks()
        self.report["pg_counts"] = self.pg_counts()

    def booking_state(self, owner):
        from psycopg import sql

        rows = self.sql(sql.SQL("""
            SELECT kind, entity_id, version, data_json FROM {}.airline_entities
            WHERE workspace = %s AND (
                (kind = 'reservation' AND entity_id = %s) OR
                (kind = 'profile' AND entity_id = %s) OR
                (kind = 'flight' AND entity_id IN (%s, %s)) OR kind IN ('receipt', 'ledger')
            )
        """).format(sql.Identifier(self.cluster.business_schema)),
                        (self.metadata["workspace"], ORDER, owner, ORIGINAL_FLIGHT, TARGET_FLIGHT))
        records = {(kind, entity_id): (version, json.loads(data)) for kind, entity_id, version, data in rows}
        return {
            "reservation": records["reservation", ORDER],
            "profile": records["profile", owner],
            "original_flight": records["flight", ORIGINAL_FLIGHT],
            "target_flight": records["flight", TARGET_FLIGHT],
            "receipts": {key: value for (kind, key), (_, value) in records.items() if kind == "receipt"},
            "ledger": {key: value for (kind, key), (_, value) in records.items() if kind == "ledger"},
        }

    def browser_checks(self):
        from playwright.sync_api import expect, sync_playwright

        origin = f"http://127.0.0.1:{self.port}"
        owner = self.http("GET", "/session", actor=self.actor)["owner_id"]
        before = self.booking_state(owner)
        before_protected = self.protected()
        before_audit = self.audit_rows()
        writes, page_errors, outside = [], [], []
        delayed_submit = None
        self.record("seed_has_no_booking_and_expected_wallet_and_inventory",
                    not before["receipts"] and not before["ledger"]
                    and before["profile"][1]["payment_methods"][PAYMENT]["amount"] == 299
                    and before["original_flight"][1]["available_seats"]["business"] == 7
                    and before["target_flight"][1]["available_seats"]["business"] == 18
                    and before_protected["reservation"]["rows"] == 2000
                    and before_protected["flight"]["rows"] == 9000)
        with browser_environment() as environment, sync_playwright() as playwright, \
                playwright.chromium.launch(headless=True, env=environment) as browser:
            context = browser.new_context()

            def route_request(route):
                nonlocal delayed_submit
                request = route.request
                if not request.url.startswith(origin + "/"):
                    outside.append(True)
                    route.abort()
                    return
                if request.method == "POST":
                    path = request.url.removeprefix(origin)
                    writes.append((path, request.post_data_json))
                    if delayed_submit and path == delayed_submit["path"]:
                        require(delayed_submit["body"] is None, "unexpected_browser_resubmission")
                        delayed_submit["body"] = request.post_data_json
                        route.abort()
                        return
                route.continue_()

            context.route("**/*", route_request)
            page = context.new_page()
            page.set_default_timeout(8_000)
            page.on("pageerror", lambda _error: page_errors.append(True))
            log = page.get_by_role("log")
            textbox = page.get_by_role("textbox", name="改签消息")

            def login(actor, role):
                page.locator("#token").fill(self.tokens[actor])
                page.locator("#loginForm button[type=submit]").click()
                expect(page.locator("#identity")).to_contain_text(role)

            def send(text):
                textbox.fill(text)
                page.get_by_role("button", name="发送", exact=True).click()

            self.stage = "consultation"
            page.goto(origin, wait_until="networkidle")
            login(self.actor, "旅客")
            expect(page.locator("#reservationSelect")).to_have_value("")
            send("你好")
            expect(log.locator(".consultation-message.traveler-message")).to_have_count(1)
            expect(log).to_contain_text("你好！我可以查询票规")
            send(POLICY_QUESTION)
            answer = log.locator(".chat-bubble:not(.traveler-message)").last
            expect(answer).to_contain_text("第二十三条")
            expect(answer).to_contain_text("第二十四条")
            conversation_id = page.get_by_label("已保存会话", exact=True).input_value()
            conversation = self.conversation(conversation_id)
            citations = conversation["turns"][-1]["citations"]
            self.record("greeting_and_cited_policy_saved_before_order_selection",
                        [turn["text"] for turn in conversation["turns"]] == ["你好", POLICY_QUESTION]
                        and {(item["source_id"], item["page"]) for item in citations}
                        == {("caac-passenger-service", 6), ("caac-passenger-service", 7)}
                        and self.pg_counts()["jobs"] == 0 and self.protected() == before_protected)
            source = citations[0]
            doc_path = f'/consultations/{conversation_id}/documents/{source["source_id"]}/{source["version"]}'
            original = (self.corpus / source["source_id"] / source["version"] / "original.pdf").read_bytes()
            self.record("consultation_original_matches_registered_pdf", self.original_pdf(doc_path) == original)

            self.stage = "queued_comparison"
            page.locator("#reservationSelect").select_option(ORDER)
            expect(page.locator("#reservationDetails")).to_contain_text("2024-05-21")
            send(COMPARISON)
            expect(log).to_contain_text("退改分析已排队")
            sent, = (body for path, body in writes if path == START)
            run_id = sent["turn_key"]
            self.record("traveler_enqueues_read_only_analysis",
                        self.value(run_id)["state"] == "queued"
                        and all(sent[key] == value for key, value in TARGET.items())
                        and self.pg_counts()["aftersales_dispatches"] == 0)
            self.record("separate_fixture_worker_completes_analysis", self.once("journey-worker")["status"] == "processed")
            self.assert_result(self.value(run_id), source="journey")
            expect(log).to_contain_text("643.00")
            expect(log).to_contain_text("900.00")
            self.record("completed_comparison_preserves_booking_and_consultation",
                        self.protected() == before_protected and self.conversation(conversation_id) == conversation)

            self.stage = "choose_and_confirm"
            log.get_by_role("button", name="选择取消退款方案").click()
            expect(page.locator("#quoteDetails")).to_contain_text("900.00")
            quote_id = page.locator("#lookupQuoteId").input_value()
            require(re.fullmatch(r"[a-f0-9]{32}", quote_id), "cancellation_quote_id_invalid")
            quote = self.http("GET", f"/quotes/{quote_id}", actor=self.actor)
            subtype = quote["proposal"]
            self.record("selected_cancellation_binds_original_payment_and_amount",
                        subtype["operation"] == "cancel_refund" and subtype["payment_id"] == PAYMENT
                        and subtype["reservation_id"] == ORDER and subtype["delta_cents"] == -90000
                        and self.booking_state(owner) == before)

            submit_path = f"/quotes/{quote_id}/submit"
            attempt = {"digest": quote["digest"], "idempotency_key": "before-owner-confirmation"}
            denied = self.http("POST", submit_path, attempt, actor="operator", expected=409)
            self.record("operator_cannot_submit_before_owner_confirmation",
                        denied["detail"] == "confirmation_required" and self.booking_state(owner) == before)
            page.locator("#ownerConsent").check()
            page.locator("#confirmQuote").click()
            expect(page.locator("#quoteState")).to_have_text("旅客已确认")
            denied = self.http("POST", submit_path, attempt, actor=self.actor, expected=403)
            self.record("owner_confirmation_preserves_booking_and_grants_no_submit_role",
                        denied["detail"] == "access_denied" and self.booking_state(owner) == before
                        and self.http("GET", f"/quotes/{quote_id}/receipt", actor=self.actor)["receipt"] is None)

            self.stage = "missing_receipt_review"
            login("operator", "办理人员")
            page.locator("#lookupQuoteId").fill(quote_id)
            page.locator("#loadQuote").click()
            expect(page.locator("#quoteState")).to_have_text("旅客已确认")
            page.locator("#operatorConsent").check()
            delayed_submit = {"path": submit_path, "body": None}
            page.locator("#submitQuote").click()
            expect(page.locator("#notice")).to_contain_text("操作结果尚未确认")
            page.locator("#checkReceipt").click()
            review_button = page.get_by_role("button", name="提交办理结果核验")
            expect(review_button).to_be_visible()
            self.record("missing_receipt_read_does_not_submit_or_create_manual_task",
                        self.http("GET", f"/quotes/{quote_id}/receipt", actor="operator")["receipt"] is None
                        and self.pg_counts()["reviews"] == 0 and self.booking_state(owner) == before)
            review_path = f"/quotes/{quote_id}/receipt-review"
            with page.expect_response(lambda response: response.url == origin + review_path) as reviewed:
                review_button.click()
            require(reviewed.value.ok, "receipt_review_request_failed")
            review_result = reviewed.value.json()
            task = review_result["task"]
            task_id = task["task_id"]
            self.record("operator_opens_review_for_missing_receipt_on_specific_quote",
                        review_result["status"] == "pending_review" and review_result["receipt"] is None
                        and task["status"] == "open" and task["source"] == "receipt_review"
                        and task["quote_id"] == quote_id and task["reservation_id"] == ORDER
                        and self.booking_state(owner) == before and self.pg_counts()["reviews"] == 1
                        and delayed_submit["body"] is not None)
            expect(page.locator("#submitQuote")).to_be_disabled()
            login(self.actor, "旅客")
            send(f"查看办理结果 {quote_id}")
            traveler_review = log.get_by_role("button", name="提交办理结果核验")
            expect(traveler_review).to_be_visible()
            with page.expect_response(lambda response: response.url == origin + review_path) as traveler_recheck:
                traveler_review.click()
            require(traveler_recheck.value.ok, "traveler_receipt_review_request_failed")
            self.record("traveler_and_operator_share_one_pending_review",
                        traveler_recheck.value.json() == review_result
                        and self.http("GET", f"/review-tasks/{task_id}", actor=self.actor) == task
                        and self.pg_counts()["reviews"] == 1 and self.booking_state(owner) == before)
            self.http("GET", f"/review-tasks/{task_id}", actor="traveler-charge", expected=403)

            self.stage = "late_original_submission"
            send(f"查看办理结果 {quote_id}")
            late_check = log.get_by_role("button", name="提交办理结果核验")
            expect(late_check).to_be_visible()
            # Deliver the original request once. The browser never gets its response.
            successful_body = delayed_submit["body"]
            receipt = self.http("POST", submit_path, successful_body, actor="operator")
            receipt_id = receipt["receipt_id"]
            with page.expect_response(lambda response: response.url == origin + review_path) as late_recheck:
                late_check.click()
            require(late_recheck.value.ok, "late_receipt_review_request_failed")
            expect(log).to_contain_text(receipt_id)
            self.record("traveler_review_rechecks_authoritative_receipt_after_late_delivery",
                        receipt["quote_id"] == quote_id and receipt["reservation_id"] == ORDER
                        and receipt["operation"] == "cancel_refund" and receipt["payment_id"] == PAYMENT
                        and receipt["signed_delta_cents"] == -90000 and receipt["replayed"] is False
                        and late_recheck.value.json() == {"status": "committed", "receipt": receipt, "task": None}
                        and self.http("GET", f"/quotes/{quote_id}/receipt", actor="operator")["receipt"] == receipt)

            self.stage = "booking_invariants"
            after = self.booking_state(owner)
            protected = self.protected()
            audits = self.audit_rows()
            new_bookings = [json.loads(row[2]) for key, row in audits.items()
                            if key not in before_audit and row[1] == "booking_committed"]
            order_version, order = after["reservation"]
            initial_order = before["reservation"][1]
            self.record("unique_refund_ledger_and_exact_order_and_inventory_effects",
                        order_version == before["reservation"][0] + 1
                        and order["status"] == "cancelled" and order["flights"] == initial_order["flights"]
                        and order["payment_history"] == initial_order["payment_history"]
                        + [{"payment_id": PAYMENT, "amount": -900}]
                        and after["profile"][0] == before["profile"][0] + 1
                        and after["profile"][1]["payment_methods"][PAYMENT]["amount"] == 1199
                        and after["original_flight"][0] == before["original_flight"][0] + 1
                        and after["original_flight"][1]["available_seats"]["business"] == 8
                        and after["target_flight"] == before["target_flight"]
                        and after["receipts"] == {receipt_id: receipt}
                        and set(after["ledger"]) == {receipt_id}
                        and after["ledger"][receipt_id]["signed_amount_cents"] == -90000
                        and after["ledger"][receipt_id]["external_payment_executed"] is False
                        and len(new_bookings) == 1 and new_bookings[0]["receipt_id"] == receipt_id
                        and new_bookings[0]["signed_delta_cents"] == -90000
                        and protected["airline_operations"]["rows"] == 1
                        and protected["confirmation"]["rows"] == 1
                        and protected["policy"] == before_protected["policy"])

            self.stage = "restart_idempotency_and_owner_readback"
            self.api.stop()
            self.cluster.restart()
            self.start_api()
            page.reload(wait_until="networkidle")
            login(self.actor, "旅客")
            send(f"查看办理结果 {quote_id}")
            expect(log).to_contain_text(receipt_id)
            expect(log).to_contain_text("已模拟原路退款 900.00")
            self.record("owner_recovers_receipt_after_api_and_database_restart",
                        self.http("GET", f"/receipts/{receipt_id}", actor=self.actor) == receipt
                        and self.conversation(conversation_id) == conversation
                        and self.original_pdf(doc_path) == original)
            self.http("GET", f"/receipts/{receipt_id}", actor="traveler-charge", expected=403)
            replayed = self.http("POST", submit_path, successful_body, actor="operator")
            self.record("same_key_retry_after_restart_does_not_duplicate_refund",
                        replayed == {**receipt, "replayed": True} and self.protected() == protected
                        and self.booking_state(owner) == after and self.audit_rows() == audits)
            recheck = self.http("POST", review_path, {}, actor="operator")
            self.record("late_receipt_takes_precedence_without_opening_another_review",
                        recheck == {"status": "committed", "receipt": receipt, "task": None}
                        and self.pg_counts()["reviews"] == 1
                        and self.http("GET", f"/review-tasks/{task_id}", actor=self.actor) == task
                        and self.booking_state(owner) == after and self.audit_rows() == audits)
            self.record("faults_deliver_one_browser_submission_without_page_errors_or_external_requests",
                        sum(path == submit_path for path, _ in writes) == 1
                        and sum(path == START for path, _ in writes) == 1 and not page_errors and not outside)
            self.report["booking"] = {
                "order": ORDER, "quote_id": quote_id, "run_id": run_id, "receipt_id": receipt_id,
                "operation": receipt["operation"], "refund_cents": 90000,
                "wallet_balance_before": 299, "wallet_balance_after": 1199,
                "original_business_seats_before": 7, "original_business_seats_after": 8,
                "target_business_seats": 18, "browser_submissions_delivered": 1, "receipts": 1, "ledger_entries": 1,
            }
            self.report["receipt_review"] = {"task_id": task_id, "created": 1, "outcome_after_late_submit": "committed"}
            self.report["consultation"] = {"turns": 2, "source": source["source_id"],
                                           "version": source["version"], "pages": [6, 7]}
            self.report["browser_executed"] = True


def journey_source_hashes():
    replay_helpers = {
        "airline_postgres_full_journey_replay.py", "airline_postgres_pdf_replay.py",
        "airline_postgres_aftersales_replay.py", "airline_postgres_replay.py",
        "airline_queue_replay.py", "airline_refund_comparison_replay.py", "airline_chinese_chat_replay.py",
    }
    sources = {path: digest for path, digest in source_hashes().items()
               if not path.endswith("_replay.py") or Path(path).name in replay_helpers}
    paths = [ROOT / "migrations/airline_001.sql", ROOT / "requirements/airline-agent.lock"]
    paths += [ROOT / "scripts" / name for name in replay_helpers]
    return {**sources, **{str(path.relative_to(ROOT)): local.digest(path.read_bytes()) for path in sorted(paths)}}


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, default=CORPUS)
    args = parser.parse_args(argv)
    output = (ROOT / args.output).absolute()
    corpus = (ROOT / args.corpus).absolute()
    if (output.parent != ROOT / "evidence" or output.exists() or output.is_symlink()
            or not output.name.startswith("airline-postgres-full-journey-") or not corpus.is_dir()):
        parser.error("new_full_journey_evidence_and_existing_corpus_required")
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", API_PORT))
    output.mkdir(mode=0o700)
    runner = Replay(output, corpus)
    hashes = journey_source_hashes()
    began = time.monotonic()
    try:
        runner.execute()
        runner.report["status"] = "passed"
    except (Exception, KeyboardInterrupt) as error:
        runner.report.update(status="failed", failed_stage=runner.stage, error_type=type(error).__name__)
        if isinstance(error, local.ReplayError):
            runner.report["safe_error_code"] = str(error)
    finally:
        try:
            runner.cleanup(runner.report["status"] == "passed")
        except Exception:
            runner.report.update(status="failed", cleanup_error="owned_resource_cleanup_failed")
        runner.report["source_sha256"] = hashes
        runner.report["sources_unchanged_during_execution"] = hashes == journey_source_hashes()
        if not runner.report["sources_unchanged_during_execution"]:
            runner.report["status"] = "failed"
        runner.report["seconds"] = round(time.monotonic() - began, 3)
        with (output / "report.json").open("x", encoding="utf-8") as stream:
            json.dump(runner.report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    print(json.dumps({"status": runner.report["status"], "checks": len(runner.checks),
                      "provider_calls": 0, "report": str(output / "report.json"),
                      "failed_stage": runner.report.get("failed_stage")}))
    return int(runner.report["status"] != "passed")


if __name__ == "__main__":
    probe.configure_driver()
    raise SystemExit(main())
