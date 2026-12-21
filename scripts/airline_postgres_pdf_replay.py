#!/usr/bin/env python3
"""Verify the Chinese PDF and aftersales page with real local PostgreSQL."""

from argparse import ArgumentParser
import http.client
import json
from pathlib import Path
import re
import shutil
import socket
import time
from uuid import uuid4

from airline_postgres_aftersales_replay import (
    COMPARISON, ORDER, ROOT, START, TARGET, Replay as AftersalesReplay, browser_environment, source_hashes,
)
from airline_postgres_replay import local, probe, require


API_PORT = 18240
CORPUS = ROOT / "runtime/airline-zh-pdf-20261125/pdf-consultation"
POLICY_QUESTION = "自愿改签和非自愿改签有什么区别？"
FARE_QUESTION = "查模拟费率：自愿改签"
FARE_CONTINUATION = "起飞前48小时"


class Replay(AftersalesReplay):
    def __init__(self, output, corpus):
        super().__init__(output, API_PORT)
        self.corpus = corpus
        self.staging_corpus = self.cluster.state / "consultation-source"
        self.report.update(
            stage="postgresql_pdf_consultation",
            mode="local-postgresql-chromium-pdf-consultation-and-queued-aftersales-fixture",
            corpus_catalog_sha256=local.digest((corpus / "catalog.json").read_bytes()),
            existing_read_only_corpus_used=True,
            limitations=[
                "The PDF corpus is an already verified local snapshot. This replay does not invoke a parser.",
                "PostgreSQL, API and worker processes run on a single host.",
                "The aftersales worker uses the V2 fixture transport. No booking or review is submitted.",
                "The browser verifies PDF links and original bytes. PDF rendering is provided by Chromium.",
            ],
        )

    def cli(self, command, *extra):
        flags = ["--pdf-consultation"]
        if command == "init":
            flags += ["--pdf-corpus", self.staging_corpus]
        return super().cli(command, *flags, *extra)

    def start_api(self, *, aftersales_live=False):
        super().start_api()
        caps = self.http("GET", "/agent-capabilities", actor=None)
        require(caps.get("pdf_consultation") is True and caps.get("pdf_fare_consultation") is True
                and caps.get("aftersales_real_model_configured") is aftersales_live, "pdf_capabilities_missing")

    def conversation(self, conversation_id):
        return self.http("GET", f"/consultations/{conversation_id}", actor=self.actor)

    def original_pdf(self, path):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            connection.request("GET", path, headers={"Authorization": "Bearer " + self.tokens[self.actor]})
            response = connection.getresponse()
            require(response.status == 200 and response.headers.get_content_type() == "application/pdf",
                    "original_pdf_http_response_invalid")
            return response.read(16_000_001)
        finally:
            connection.close()

    def browser_checks(self):
        from playwright.sync_api import expect, sync_playwright

        origin = f"http://127.0.0.1:{self.port}"
        writes, page_errors, outside = [], [], []
        drop_text = "谢谢"
        drop_once = False
        with browser_environment() as environment, sync_playwright() as playwright, \
                playwright.chromium.launch(headless=True, env=environment) as browser:
            context = browser.new_context(accept_downloads=True)

            def route_request(route):
                nonlocal drop_once
                request = route.request
                if request.url.startswith("blob:") or request.url == "about:blank":
                    route.continue_()
                elif not request.url.startswith(origin + "/"):
                    outside.append(True)
                    route.abort()
                elif request.method == "POST":
                    path = request.url.removeprefix(origin)
                    payload = request.post_data_json
                    writes.append((path, payload))
                    if drop_once and path == "/consultations" and payload.get("text") == drop_text:
                        drop_once = False
                        require(route.fetch(max_redirects=0).ok, "consultation_commit_before_drop_failed")
                        route.abort()
                    else:
                        route.continue_()
                else:
                    route.continue_()

            context.route("**/*", route_request)
            page = context.new_page()
            page.on("pageerror", lambda _error: page_errors.append(True))
            page.set_default_timeout(8_000)
            log = page.get_by_role("log")
            textbox = page.get_by_role("textbox", name="改签消息")
            answer = log.locator(".chat-bubble:not(.traveler-message)").last
            history = page.get_by_label("已保存会话", exact=True)

            def login(actor):
                page.locator("#token").fill(self.tokens[actor])
                page.locator("#loginForm button[type=submit]").click()
                expect(textbox).to_be_enabled()

            def send(text):
                textbox.fill(text)
                page.get_by_role("button", name="发送", exact=True).click()

            def send_consultation(text):
                questions = log.locator(".consultation-message.traveler-message")
                next_count = questions.count() + 1
                send(text)
                expect(questions).to_have_count(next_count)

            self.stage = "policy_pdf_clauses"
            page.goto(origin, wait_until="networkidle")
            login(self.actor)
            expect(page.locator("#reservationSelect")).to_have_value("")
            send_consultation(POLICY_QUESTION)
            for article in ("第二十三条", "第二十四条"):
                expect(answer).to_contain_text(article)
            for number in (6, 7):
                expect(answer.get_by_role("button", name=re.compile(rf"第 {number} 页$")).first).to_be_visible()
            conversation_id = history.input_value()
            require(re.fullmatch(r"[a-f0-9]{32}", conversation_id), "consultation_id_invalid")
            policy_reply = self.conversation(conversation_id)["turns"][-1]
            self.record("regulation_answer_cites_both_source_pages_without_selecting_order",
                        {(item["source_id"], item["page"]) for item in policy_reply["citations"]}
                        == {("caac-passenger-service", 6), ("caac-passenger-service", 7)})

            self.stage = "clarification_and_browser_response_loss"
            send_consultation(FARE_QUESTION)
            expect(answer).to_contain_text("舱位")
            expect(answer).to_contain_text("小时")
            send_consultation("经济舱")
            expect(answer).to_contain_text("小时")
            partial = self.conversation(conversation_id)
            self.record("fare_clarification_saved_cabin_and_missing_time",
                        [turn["text"] for turn in partial["turns"]] == [POLICY_QUESTION, FARE_QUESTION, "经济舱"]
                        and partial["pending"]["missing"] == ["hours"])

            drop_once = True
            send(drop_text)
            expect(page.locator("#notice")).to_contain_text("可以重发原句")
            send_consultation(drop_text)
            expect(answer).to_contain_text("不客气")
            recovered = self.conversation(conversation_id)
            retries = [payload for path, payload in writes if path == "/consultations" and payload["text"] == drop_text]
            self.record("consultation_retry_reuses_turn_id_and_keeps_one_turn",
                        len(retries) == 2 and retries[0] == retries[1]
                        and [turn["text"] for turn in recovered["turns"]].count(drop_text) == 1
                        and recovered["pending"] == partial["pending"])

            self.stage = "api_restart_and_browser_history"
            self.api.stop()
            self.start_api()
            self.record("api_restart_keeps_consultation_text_references_and_pending",
                        self.conversation(conversation_id) == recovered)
            count_before_reload = len(writes)
            page.reload(wait_until="networkidle")
            login(self.actor)
            page.get_by_text("票规咨询会话", exact=True).click()
            history.select_option(conversation_id)
            expect(log).to_contain_text(POLICY_QUESTION)
            expect(log).to_contain_text(FARE_QUESTION)
            self.record("refresh_opens_saved_consultation_without_posting", len(writes) == count_before_reload)

            self.stage = "fare_result_and_original_pdf"
            send_consultation(FARE_CONTINUATION)
            expect(answer).to_contain_text("10%")
            expect(answer).to_contain_text("模拟")
            resolved = self.conversation(conversation_id)
            references = resolved["turns"][-1]["citations"]
            self.record("continued_fare_answer_uses_table_header_continuation_and_footnote",
                        resolved["pending"] is None and {(item["source_id"], item["page"]) for item in references}
                        == {("demo-fare-table", 1), ("demo-fare-table", 2), ("demo-fare-table", 3)})

            reference = next(item for item in references if item["page"] == 2)
            source_id, version = reference["source_id"], reference["version"]
            pdf_path = f"/consultations/{conversation_id}/documents/{source_id}/{version}"
            citation = answer.locator(".consultation-citation").filter(
                has=page.get_by_role("button", name=re.compile(r"第 2 页$"))).first
            with page.expect_response(lambda response: response.url == origin + pdf_path) as fetched, \
                    page.expect_popup() as opened:
                citation.get_by_role("button").click()
            response = fetched.value
            download = citation.get_by_role("link", name=re.compile("下载 PDF"))
            with page.expect_download() as downloaded:
                download.click()
            original = (self.corpus / source_id / version / "original.pdf").read_bytes()
            self.report["pdf_checks"] = {
                "status_ok": response.ok,
                "pdf_content_type": response.headers["content-type"].split(";")[0] == "application/pdf",
                "original_has_pdf_signature": original.startswith(b"%PDF-"),
                "response_matches_original": self.original_pdf(pdf_path) == original,
                "download_matches_original": downloaded.value.path().read_bytes() == original,
            }
            self.record("citation_opens_authenticated_original_bytes", all(self.report["pdf_checks"].values()))
            opened.value.close()
            self.report["consultation"] = {
                "turn_count": len(resolved["turns"]), "resolved_pending": resolved["pending"],
                "regulation_pages": [6, 7], "fare_pages": sorted(item["page"] for item in references),
                "fare_source": source_id, "fare_version": version, "sample_fare_percent": 10,
                "download_sha256": local.digest(original),
            }

            self.stage = "consultation_version_and_scope"
            owner_path = f"/consultations/{conversation_id}"
            self.http("GET", f"{owner_path}/documents/mot-flight-regularity/2016-56",
                      actor=self.actor, expected=404)
            for query in (
                "只按《公共航空运输旅客服务管理规定》未入库的 2020-01 版本查第二十五条，禁止用 2021-03 版本代答。",
                "限定查模拟费率表 v2 的经济舱自愿退票，起飞前 48 小时，请勿采用 v1。",
            ):
                send_consultation(query)
                expect(answer).to_contain_text("版本当前不可用于咨询")
            refused = self.conversation(conversation_id)["turns"][-2:]
            self.record("browser_uses_consultation_for_explicit_versions_and_does_not_substitute",
                        all(turn["reason"] == "version_unavailable" and not turn["citations"] for turn in refused))

            send_consultation("航班取消时，无成人陪伴儿童和有身孕的旅客是否属于应优先服务的人群？")
            expect(answer).to_contain_text("第三十条")
            self.record("priority_question_routes_to_flight_regularity_policy",
                        {ref["source_id"] for ref in self.conversation(conversation_id)["turns"][-1]["citations"]}
                        == {"mot-flight-regularity"})

            self.stage = "ordinary_fare_wording_and_follow_up"
            send_consultation("查模拟费率：商务舱自愿改签金额怎么收？")
            expect(answer).to_contain_text("小时数")
            require(self.conversation(conversation_id)["pending"]["missing"] == ["hours"],
                    "fare_hours_clarification_missing")
            send_consultation("离起飞还有 72 小时。")
            expect(answer).to_contain_text("模拟费率为 0%")
            self.record("browser_natural_time_followup_resolves_pending_fare",
                        self.conversation(conversation_id)["pending"] is None)

            self.stage = "independent_fare_time_and_band"
            send_consultation("查模拟费率：经济舱自愿退票按模拟票面价演示。若距计划起飞 48.01 小时，属于 48 小时及以上时段，费率多少？")
            expect(answer).to_contain_text("48.01 小时属于时段 A")
            expect(answer).to_contain_text("模拟费率为 20%")
            self.record("quoted_band_threshold_does_not_replace_passenger_time",
                        self.conversation(conversation_id)["pending"] is None)

            send_consultation("查模拟费率：表上写着「时段 B：距离计划起飞不足 48 小时且尚未起飞」。我要办经济舱自愿改签，离计划起飞还有 49 小时，模拟费率是多少？")
            expect(answer).to_contain_text("49 小时属于时段 A")
            expect(answer).to_contain_text("模拟费率为 10%")
            quoted = self.conversation(conversation_id)["turns"][-1]
            self.record("quoting_a_band_definition_does_not_assign_the_passenger_to_it",
                        {ref["page"] for ref in quoted["citations"]} == {1, 2, 3})

            send_consultation("查模拟费率：商务舱自愿退票，起飞前 36 小时，时段 A。")
            expect(answer).to_contain_text("时段")
            conflict = self.conversation(conversation_id)
            send_consultation("只剩 52 小时。")
            expect(answer).to_contain_text("模拟费率为 5%")
            self.record("conflicting_fare_time_and_band_requests_clarification_without_a_fee",
                        conflict["pending"]["missing"] == ["hours"]
                        and not conflict["turns"][-1]["citations"] and "%" not in conflict["turns"][-1]["answer"]
                        and self.conversation(conversation_id)["pending"] is None)

            send_consultation("查模拟费率：自愿退票，起飞前 54 小时，经济舱和商务舱我还没确认是哪一个。")
            ambiguous = self.conversation(conversation_id)
            send_consultation("舱位为经济舱。")
            expect(answer).to_contain_text("模拟费率为 20%")
            self.record("cabin_clarification_preserves_verified_operation_and_time",
                        ambiguous["pending"]["missing"] == ["cabin"]
                        and ambiguous["pending"]["operation"] == "refund"
                        and ambiguous["pending"]["hundredth_hours"] == 5400
                        and self.conversation(conversation_id)["pending"] is None)

            send_consultation("查模拟费率：基础经济舱已经起飞 2 小时还可以按哪个时段自愿退票？")
            expect(answer).to_contain_text("不适用")
            resolved = self.conversation(conversation_id)
            last = resolved["turns"][-1]
            self.record("fare_scope_refusal_cites_footnote_and_delivers_no_rate",
                        "%" not in last["answer"] and any(ref["source_id"] == "demo-fare-table"
                        and ref["page"] == 3 for ref in last["citations"]))

            self.stage = "consultation_ownership"
            self.http("GET", owner_path, actor=None, expected=401)
            self.http("GET", owner_path, actor="traveler-charge", expected=404)
            self.http("GET", pdf_path, actor="traveler-charge", expected=404)
            other = self.http("GET", "/consultations", actor="traveler-charge")
            self.record("history_and_original_documents_are_conversation_scoped", other["items"] == [])
            self.record("consultation_does_not_enqueue_business_or_dispatch_model",
                        all(path == "/consultations" for path, _ in writes) and self.pg_counts() == {
                            "jobs": 0, "queue_dispatches": 0, "aftersales_dispatches": 0, "reviews": 0,
                        })

            self.stage = "same_page_aftersales_queue"
            page.locator("#reservationSelect").select_option(ORDER)
            expect(page.locator("#reservationDetails")).to_contain_text("2024-05-21")
            send(COMPARISON)
            expect(log).to_contain_text("退改分析已排队")
            path, submitted = writes[-1]
            run_id = submitted["turn_key"]
            self.record("same_chinese_page_submits_aftersales_to_queue",
                        path == START and all(submitted[key] == value for key, value in TARGET.items())
                        and self.value(run_id)["state"] == "queued"
                        and self.pg_counts()["aftersales_dispatches"] == 0)
            self.record("fixture_worker_completes_aftersales_in_same_database",
                        self.once("pdf-aftersales-worker")["status"] == "processed")
            result = self.value(run_id)
            self.assert_result(result, source="same_page_aftersales")
            send(f"查看退改分析 {run_id}")
            expect(log).to_contain_text("643.00")
            expect(log).to_contain_text("900.00")
            self.record("aftersales_wait_and_readback_preserve_pdf_history",
                        self.conversation(conversation_id) == resolved
                        and sum(path == START for path, _ in writes) == 1 and not page_errors and not outside)
            self.report["browser_executed"] = True
            self.report["external_browser_requests"] = len(outside)

    def execute(self):
        from support_workbench.airline.postgres_pdf_corpus import CORPUS_DIRECTORY, copy_corpus

        self.stage = "new_postgresql_instance"
        self.cluster.start()
        require(not self.state.exists(), "new_state_collision")
        digest = copy_corpus(self.corpus, self.staging_corpus)
        self.record("verified_read_only_corpus_staged_for_initialization",
                    digest == self.report["corpus_catalog_sha256"])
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
        self.record("api_uses_installed_corpus_after_init_source_is_removed",
                    not self.staging_corpus.exists()
                    and self.metadata["pdf_corpus_sha256"] == digest == local.digest(installed.read_bytes()))
        before, audit = self.protected(), self.audit_rows()
        self.record("new_cluster_uses_complete_simulation_seed",
                    before["reservation"]["rows"] == 2000 and before["flight"]["rows"] == 9000)
        self.browser_checks()
        self.stage = "protected_business_state"
        self.record("orders_inventory_payments_and_booking_audit_stay_unchanged",
                    before == self.protected() and audit == self.audit_rows()
                    and self.pg_counts()["reviews"] == 0)
        self.report["pg_counts"] = self.pg_counts()
        self.report["business_integrity"] = before


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, default=CORPUS)
    args = parser.parse_args(argv)
    output = (ROOT / args.output).absolute()
    corpus = (ROOT / args.corpus).absolute()
    if (output.parent != ROOT / "evidence" or output.exists() or output.is_symlink()
            or not output.name.startswith("airline-postgres-pdf-") or not corpus.is_dir()):
        parser.error("new_postgresql_pdf_evidence_directory_and_existing_corpus_required")
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", API_PORT))
    output.mkdir(mode=0o700)
    replay = Replay(output, corpus)
    hashes = source_hashes()
    began = time.monotonic()
    try:
        replay.execute()
        replay.report["status"] = "passed"
    except (Exception, KeyboardInterrupt) as error:
        replay.report.update(status="failed", failed_stage=replay.stage, error_type=type(error).__name__)
        if isinstance(error, local.ReplayError):
            replay.report["safe_error_code"] = str(error)
    finally:
        try:
            replay.cleanup(replay.report["status"] == "passed")
        except Exception:
            replay.report.update(status="failed", cleanup_error="owned_resource_cleanup_failed")
        replay.report["source_sha256"] = hashes
        replay.report["sources_unchanged_during_execution"] = hashes == source_hashes()
        if not replay.report["sources_unchanged_during_execution"]:
            replay.report["status"] = "failed"
        replay.report["seconds"] = round(time.monotonic() - began, 3)
        with (output / "report.json").open("x", encoding="utf-8") as stream:
            json.dump(replay.report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    print(json.dumps({"status": replay.report["status"], "checks": len(replay.checks),
                      "provider_calls": 0, "report": str(output / "report.json"),
                      "failed_stage": replay.report.get("failed_stage")}))
    return int(replay.report["status"] != "passed")


if __name__ == "__main__":
    probe.configure_driver()
    raise SystemExit(main())
