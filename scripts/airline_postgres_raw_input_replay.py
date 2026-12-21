#!/usr/bin/env python3
"""Exercise the live-mode raw chat entry through an isolated mocked HTTPS transport."""

from argparse import ArgumentParser
import json
from pathlib import Path
import time
import unicodedata
from unittest.mock import patch
from uuid import uuid4

import airline_postgres_aftersales_live_replay as transport
from airline_postgres_aftersales_replay import ORDER, START, TARGET, browser_environment, source_hashes
from airline_postgres_interview_demo import InterviewDemo
from airline_postgres_pdf_replay import CORPUS
from airline_postgres_replay import ROOT, probe, require


API_PORT = 18252
IMPLICIT = "这趟出差行程有变。不去的话原卡能回来多少？如果坐16号的HAT204商务舱，价格又差多少？先算钱，我没同意动订单。"
SUPPLEMENT = "我说的是2024年5月16日。"
CORRECTION = (
    "行程有变，请对比改到2024年5月16日的HAT999商务舱和退票。"
    "更正一下，HAT999先别看，目标是同日同舱的HAT204，先算钱别提交。"
)
SAMPLE_EMAIL = "raw-replay@example.test"
SAMPLE_CARD = "gift_card_987654321"
SAMPLE_PHONE = "13800138000"
PRIVATE_CORRECTION = CORRECTION + f"联系方式{SAMPLE_EMAIL}，电话{SAMPLE_PHONE}，登记卡{SAMPLE_CARD}。"
MISSING_DATE = {**TARGET, "target_date": None}


def mocked_worker_source():
    """Accept only these authored utterances and the existing structured tool loop."""
    masked = PRIVATE_CORRECTION
    for private in (SAMPLE_EMAIL, SAMPLE_CARD, SAMPLE_PHONE):
        masked = masked.replace(private, "[已隐藏]")
    preparation = f"""
intent_fixtures = {{
    {unicodedata.normalize("NFKC", IMPLICIT)!r}: ({{}}, {MISSING_DATE!r}),
    {unicodedata.normalize("NFKC", SUPPLEMENT)!r}: ({MISSING_DATE!r}, {TARGET!r}),
    {unicodedata.normalize("NFKC", masked)!r}: ({{}}, {TARGET!r}),
}}

def choose_action(messages):
    payload = json.loads(messages[0]["content"])
    if "text" not in payload:
        return fixture(messages, tool_definitions())
    context = payload.get("context", {{}})
    text = payload["text"]
    expected, fields = intent_fixtures[text]
    inherited = {{key: value for key, value in context.get("fields", {{}}).items()
                 if value is not None}}
    if inherited != {{key: value for key, value in expected.items() if value is not None}}:
        raise httpx.LocalProtocolError("mock_followup_context")
    if expected and "target_date" not in context.get("missing", []):
        raise httpx.LocalProtocolError("mock_followup_missing_field")
    return {{"type": "answer", "message": json.dumps({{"intent": "compare", "fields": fields}})}}
"""
    source = transport._MOCK_WORKER
    marker = "    action = fixture(messages, tool_definitions())"
    require(source.count(marker) == 1 and source.count("def mock_send(request):") == 1,
            "offline_transport_contract_changed")
    return source.replace(marker, "    action = choose_action(messages)").replace(
        "def mock_send(request):", preparation + "\ndef mock_send(request):"
    )


class Replay(InterviewDemo):
    actor = "traveler"

    def __init__(self):
        super().__init__(CORPUS, live=True)
        self.port = API_PORT

    def start_worker(self):
        command = self.cli("worker", "--loop", "--worker-id", "raw-input-replay", "--provider-key-stdin")
        with patch.object(transport, "_MOCK_WORKER", mocked_worker_source()):
            worker = transport.ProviderChild(command, transport.OFFLINE_KEY, live=False)
        self.children.append(worker)
        self.wait_for(
            lambda: any(record["status"] == "worker-ready" for record in worker.messages()),
            seconds=20, code="mock_worker_not_ready",
        )

    def budget(self):
        from support_workbench.airline.provider_store import ProviderBudgetStore
        from support_workbench.airline_postgres_state import AFTERSALES_BUDGET_FILE, AFTERSALES_LIVE_BUDGET_CONFIG

        return ProviderBudgetStore.check(
            self.state / AFTERSALES_BUDGET_FILE, workspace=self.metadata["workspace"],
            **AFTERSALES_LIVE_BUDGET_CONFIG,
        )

    def assert_bad_inputs_rejected(self, payload, original):
        attempts = self.budget()["attempts_reserved"]
        turn = payload["turn_key"]
        self.http("POST", START, {**payload, "text": payload["text"] + "另加一条。"},
                  actor=self.actor, expected=409)
        self.http("POST", START, {"turn_key": str(uuid4()), "text": IMPLICIT,
                                  "flight_number": "HAT205"}, actor=self.actor, expected=422)
        self.http("POST", START, {"turn_key": str(uuid4()), "previous_turn_key": turn, **TARGET},
                  actor=self.actor, expected=422)
        self.http("POST", "/reservations/0BMOWC/aftersales-runs",
                  {"turn_key": str(uuid4()), "text": SUPPLEMENT, "previous_turn_key": turn},
                  actor=self.actor, expected=409)
        self.record("invalid_or_cross_order_input_cannot_enqueue_or_charge",
                    self.pg_counts()["jobs"] == 1 and self.value(turn) == original
                    and self.budget()["attempts_reserved"] == attempts)

    def assert_queue_text_masked(self, messages):
        from psycopg import sql

        statement = sql.SQL("SELECT data_json FROM {}.airline_agent_events "
                            "WHERE workspace=%s AND event='aftersales_input'").format(
            sql.Identifier(self.cluster.queue_schema))
        records = [json.loads(row[0]) for row in self.sql(statement, (self.metadata["workspace"] + "-aftersales",))]
        self.record("queue_masks_common_private_fields_before_provider_request",
                    len(records) == 1 and records[0]["text"].count("[已隐藏]") == 3
                    and all(private not in records[0]["text"] for private in messages))

    def send(self, page, text, previous=None):
        with page.expect_response(lambda response: response.request.method == "POST"
                                  and response.url.endswith(START)) as submitted:
            send_message(page, text)
        response = submitted.value
        payload = response.request.post_data_json
        turn = payload["turn_key"]
        expected = {"turn_key": turn, "text": text}
        if previous is not None:
            expected["previous_turn_key"] = previous
        require(response.ok and payload == expected, "browser_raw_input_not_preserved")
        return turn, payload

    def read_completed(self, page, turn, expected):
        run = None

        def served_result():
            nonlocal run
            run = self.value(turn)
            return run["state"] not in {"queued", "running"}

        self.wait_for(served_result, seconds=25, code="raw_analysis_not_completed")
        self.cases.append({"run_id": turn, "expected": expected, "state": run["state"],
                           "stop_reason": run.get("stop_reason"), "counters": run.get("counters")})
        require(run["state"] == expected and run["counters"]["tool_calls"] == 2,
                "unexpected_raw_analysis_result")
        require(run["raw_intent"] == "compare"
                and run["counters"]["model_calls"] == 4 and run["counters"]["routing_calls"] == 1,
                "raw_intent_not_in_shared_model_counter")
        require([step["tool"] for step in run["trace"]] == ["check_cancellation", "preview_change"],
                "raw_intent_must_not_execute_tools")
        require(text_not_exposed(run), "raw_text_exposed_in_analysis_projection")
        from playwright.sync_api import expect

        entry = page.locator("details").filter(has_text=turn)
        expect(entry.locator("summary")).to_have_text("查看退改分析依据", timeout=12000)
        if not entry.evaluate("el => el.open"):
            entry.locator("summary").click()
        expect(entry).to_contain_text(turn)
        return run

    def execute(self, browser, *, correction):
        from playwright.sync_api import expect

        self.prepare_instance()
        caps = self.http("GET", "/agent-capabilities", actor=None)
        require(caps.get("aftersales_raw_input") is True, "raw_input_capability_disabled")
        if correction:
            self.start_worker()
        before = self.protected(), self.audit_rows(), self.pg_counts()["reviews"]
        require(self.budget()["attempts_reserved"] == 0, "unexpected_provider_attempts")
        origin = f"http://127.0.0.1:{self.port}"
        errors, external, booking_writes, enqueued = [], [], [], []
        with browser.new_context() as context:
            def route_request(route):
                request = route.request
                if not request.url.startswith(origin + "/"):
                    external.append(True)
                    route.abort()
                    return
                if request.method == "POST" and request.url == origin + START:
                    enqueued.append(request.post_data_json["turn_key"])
                if request.method != "GET" and request.url not in {origin + "/demo-session", origin + START}:
                    booking_writes.append(True)
                    route.abort()
                    return
                route.continue_()

            context.route("**/*", route_request)
            page = context.new_page()
            page.set_default_timeout(8000)
            page.on("pageerror", lambda _error: errors.append(True))
            page.goto(origin, wait_until="networkidle")
            page.locator("#reservationSelect").select_option(ORDER)
            expect(page.locator("#reservationDetails")).to_contain_text("2024-05-21")
            expect(page.locator("#runtimeFooter")).to_contain_text("退改比较使用 DeepSeek")
            log = page.get_by_role("log")
            send_message(page, "当前有哪些可以使用的卡，余额多少")
            expect(log).to_contain_text("本人已登记的付款方式")
            self.record("payment_lookup_uses_no_provider_budget",
                        self.pg_counts()["jobs"] == 0 and self.budget()["attempts_reserved"] == 0)
            if correction:
                turn, _ = self.send(page, PRIVATE_CORRECTION)
                result = self.read_completed(page, turn, "answer")
                expect(log).to_contain_text("643.00")
                self.record("same_message_correction_selects_only_final_hat204",
                            result["fields"] == TARGET and result["comparison"]["change"]["delta_cents"] == -64300)
                self.assert_queue_text_masked((SAMPLE_EMAIL, SAMPLE_CARD, SAMPLE_PHONE))
                stored = page.evaluate("JSON.stringify(sessionStorage)")
                self.record("tab_recovery_does_not_persist_private_message_fields",
                            all(private not in stored for private in (SAMPLE_EMAIL, SAMPLE_PHONE, SAMPLE_CARD)))
                # A failed background read must pause. The manual retry reads the same turn.
                read_url = origin + f"/aftersales-runs/{turn}"
                failed_reads = []
                def unavailable(route):
                    failed_reads.append(True)
                    route.fulfill(status=503, content_type="application/json", body='{"detail":"unavailable"}')
                page.route(read_url, unavailable)
                page.reload(wait_until="networkidle")
                expect(log).to_contain_text("待核对")
                page.wait_for_timeout(3100)
                page.unroute(read_url, unavailable)
                page.get_by_role("button", name="查询本轮退改分析").click()
                expect(log).to_contain_text("643.00")
                self.record("interrupted_read_pauses_and_manual_retry_is_read_only",
                            len(failed_reads) == 1 and enqueued == [turn] and self.budget()["attempts_reserved"] == 4)
                page.get_by_role("combobox", name="演示身份").select_option("operator")
                expect(page.get_by_role("region", name="待办理方案")).to_be_visible()
                page.reload(wait_until="networkidle")
                expect(page.get_by_role("region", name="待办理方案")).to_be_visible()
                expect(log.locator("[data-aftersales-run]")).to_have_count(0)
                self.record("manager_refresh_does_not_render_traveler_analysis", enqueued == [turn])
                expected_attempts = 4
            else:
                turn, payload = self.send(page, IMPLICIT)
                expect(log).to_contain_text("退改分析已排队")
                page.reload(wait_until="domcontentloaded")
                expect(page.locator("#reservationSelect")).to_have_value(ORDER)
                self.record("queued_turn_restores_order_on_same_tab_refresh",
                            self.value(turn)["state"] == "queued" and enqueued == [turn])
                draft = page.get_by_role("textbox", name="改签消息")
                draft.fill("正在输入的下一条问题")
                self.start_worker()
                result = self.read_completed(page, turn, "needs_info")
                expect(draft).to_have_value("正在输入的下一条问题")
                self.record("background_result_preserves_composer_draft")
                expect(log).to_contain_text("目标出发日期")
                expect(log.locator(".traveler-message").filter(has_text="查询本轮退改分析")).to_have_count(0)
                expect(log).to_contain_text("900.00")
                self.record("implicit_comparison_reaches_worker_with_missing_date",
                            result["fields"] == MISSING_DATE
                            and result["comparison"]["change"]["missing"] == ["target_date"]
                            and result["comparison"]["cancellation"]["refund_cents"] == 90000)
                self.assert_bad_inputs_rejected(payload, result)
                page.reload(wait_until="networkidle")
                self.read_completed(page, turn, "needs_info")
                duplicate = self.http("POST", START, payload, actor=self.actor)
                self.record("refresh_and_same_key_read_do_not_repeat_provider_attempt",
                            result == duplicate and self.budget()["attempts_reserved"] == 4 and enqueued == [turn])
                next_turn, _ = self.send(page, SUPPLEMENT, previous=turn)
                result = self.read_completed(page, next_turn, "answer")
                expect(log).to_contain_text("643.00")
                self.record("followup_reuses_server_bound_fields_after_refresh",
                            result["fields"] == TARGET and result["comparison"]["change"]["delta_cents"] == -64300)
                self.record("automatic_result_delivery_uses_only_two_user_submissions", enqueued == [turn, next_turn])
                page.locator("#reservationSelect").select_option("0BMOWC")
                expect(page.locator("#reservationDetails")).to_contain_text("0BMOWC")
                page.reload(wait_until="networkidle")
                expect(page.get_by_role("button", name="选择取消退款方案")).to_have_count(0)
                self.record("switched_order_does_not_resurrect_old_comparison",
                            page.locator("#reservationSelect").input_value() != ORDER and enqueued == [turn, next_turn])
                expected_attempts = 8
        budget = self.budget()
        self.record("provider_router_and_tools_share_settled_budget",
                    budget["attempts_reserved"] == budget["settled_attempts"] == expected_attempts
                    and budget["pending_attempts"] == budget["unknown_attempts"] == 0)
        self.record("protected_records_audit_and_review_tasks_are_unchanged",
                    before == (self.protected(), self.audit_rows(), self.pg_counts()["reviews"])
                    and not errors and not external and not booking_writes)
        return expected_attempts


def send_message(page, text):
    page.get_by_role("textbox", name="改签消息").fill(text)
    page.get_by_role("button", name="发送", exact=True).click()


def text_not_exposed(record):
    projection = json.dumps(record, ensure_ascii=False)
    return all(text not in projection for text in (
        IMPLICIT, SUPPLEMENT, CORRECTION, SAMPLE_EMAIL, SAMPLE_CARD, SAMPLE_PHONE,
    ))


def main():
    from playwright.sync_api import sync_playwright

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    output = (ROOT / args.output).absolute()
    if (output.parent != ROOT / "evidence" or output.resolve() != output
            or not output.name.startswith("airline-postgres-raw-input-")):
        parser.error("use a new evidence/airline-postgres-raw-input-* directory")
    output.mkdir(mode=0o700)
    hashes = source_hashes()
    began = time.monotonic()
    report = {"status": "failed", "provider_calls": 0, "simulated_provider_attempts": 0,
              "real_airline_transactions": 0, "checks": [], "cases": [], "source_sha256": hashes,
              "mode": "local-postgresql-chromium-with-mocked-https-transport"}
    try:
        with browser_environment() as env, sync_playwright() as playwright, \
                playwright.chromium.launch(headless=True, env=env) as browser:
            for correction in (False, True):
                replay = Replay()
                try:
                    report["simulated_provider_attempts"] += replay.execute(browser, correction=correction)
                finally:
                    report["checks"].extend(replay.checks)
                    report["cases"].extend(replay.cases)
                    replay.cleanup(False)
        report.update(status="passed", cleanup_confirmed=True)
    except Exception as error:
        report["error_type"] = type(error).__name__
        print(type(error).__name__, str(error))
    finally:
        report["sources_unchanged_during_execution"] = hashes == source_hashes()
        if not report["sources_unchanged_during_execution"]:
            report["status"] = "failed"
        report["seconds"] = round(time.monotonic() - began, 3)
        (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({key: report[key] for key in ("status", "checks", "simulated_provider_attempts")}))
    return int(report["status"] != "passed")


if __name__ == "__main__":
    probe.configure_driver()
    raise SystemExit(main())
