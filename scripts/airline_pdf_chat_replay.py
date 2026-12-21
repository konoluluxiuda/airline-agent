#!/usr/bin/env python3
"""Verify the PDF consultation page and its booking boundary in a fresh browser replay."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil

from airline_chinese_chat_replay import DATE, INITIAL, ORDER, Replay, ReplayError, child_environment, read_api, require


class PdfReplay(Replay):
    def __init__(self, library):
        super().__init__()
        self.library = library
        self.pdf_paths = []

    def cmd(self, *args):
        command = super().cmd("--pdf-consultation", *args)
        if "--port" in args:
            target = self.state / "pdf-consultation"
            shutil.copytree(self.library, target, dirs_exist_ok=True)
        return command

    def browser_checks(self):
        from playwright.sync_api import expect, sync_playwright

        page_errors = []
        dropped = False

        def allow_local(route):
            nonlocal dropped
            url = route.request.url
            if url.startswith("blob:") or url == "about:blank":
                route.continue_()
                return
            if not url.startswith(self.origin + "/"):
                self.external_requests += 1
                route.abort()
                return
            path = url[len(self.origin):]
            if dropped and path == "/consultations" and route.request.method == "POST":
                dropped = False
                require(route.fetch(max_redirects=0).ok, "consultation_must_commit_before_response_loss")
                route.abort()
            else:
                route.continue_()

        self.stage = "feature_and_owner"
        capabilities = self.read("/agent-capabilities")
        require(capabilities.get("pdf_consultation") is True, "pdf_capability_missing")
        with sync_playwright() as pw, pw.chromium.launch(headless=True, env=child_environment()) as browser:
            context = browser.new_context(accept_downloads=True)
            context.route("**/*", allow_local)
            page = context.new_page()
            page.on("pageerror", lambda _error: page_errors.append(True))
            page.on("request", lambda req: self.writes.append(req.url[len(self.origin):])
                    if req.url.startswith(self.origin + "/") and req.method != "GET" else None)
            page.on("response", lambda response: self.pdf_paths.append(response.url)
                    if "/documents/" in response.url and response.ok else None)
            page.set_default_timeout(7500)
            log = page.get_by_role("log")
            textbox = page.get_by_role("textbox", name="改签消息")
            send = page.get_by_role("button", name="发送", exact=True)
            history = page.get_by_label("已保存会话", exact=True)
            answer = log.locator(".chat-bubble:not(.traveler-message)").last

            def login(token):
                page.locator("#token").fill(token)
                page.locator("#loginForm button[type=submit]").click()
                expect(textbox).to_be_enabled()

            def post(text):
                textbox.fill(text)
                send.click()

            def post_consultation(text):
                questions = log.locator(".consultation-message.traveler-message")
                previous = questions.count()
                post(text)
                expect(questions).to_have_count(previous + 1)

            page.goto(self.origin, wait_until="networkidle")
            login(self.token)
            expect(page.locator("#reservationSelect")).to_have_value("")
            expect(page.locator("#chatTitle")).to_have_text("航空售后对话")
            self.checks.append(self.stage)

            self.stage = "greeting_and_mixed_order_lookup"
            post("你好")
            expect(answer).to_contain_text("你好！")
            post("你好，帮我查一下我的订单")
            expect(answer).to_contain_text("本人订单")
            require(self.writes == ["/consultations"], "greeting_or_order_read_created_business_state")
            self.checks.append(self.stage)

            self.stage = "policy_with_authenticated_pdf"
            question = "自愿改签和非自愿改签有什么区别？"
            post(question)
            expect(answer).to_contain_text("第二十三条")
            expect(answer).to_contain_text("第二十四条")
            expect(answer).to_contain_text("第 6 页")
            expect(answer).to_contain_text("第 7 页")
            citations = answer.locator(".consultation-citation")
            citation = citations.first
            button = citation.get_by_role("button")
            label = button.inner_text()
            match = re.search(r"第 (\d+) 页", label)
            require(match is not None, "citation_page_number_absent")
            with page.expect_popup() as opened:
                button.click()
            popup = opened.value
            download_link = citation.get_by_role("link", name=re.compile(r"下载 PDF"))
            expect(download_link).to_be_visible()
            with page.expect_download() as downloaded:
                download_link.click()
            body = downloaded.value.path().read_bytes()
            require(body.startswith(b"%PDF-") and len(self.pdf_paths) == 1, "authenticated_pdf_not_read")
            require(any(hashlib.sha256(pdf.read_bytes()).digest() == hashlib.sha256(body).digest()
                        for pdf in self.library.rglob("original.pdf")), "downloaded_pdf_differs_from_registered_original")
            popup.close()
            require(self.writes == ["/consultations", "/consultations"], "pdf_consultation_created_business_state")
            self.checks.append(self.stage)

            self.stage = "flight_disruption_reference"
            # The second document is optional for developers who only registered the first source.
            catalog = json.loads((self.library / "catalog.json").read_bytes())
            if "mot-flight-regularity" in catalog["active"]:
                food_question = "天气延误，航空公司要提供食宿吗？"
                post(food_question)
                expect(answer).to_contain_text("第二十九条")
                expect(answer).to_contain_text("费用由旅客自理")
                expect(answer.locator(".consultation-citation").first.get_by_role("button")).to_contain_text("航班正常管理规定")
                require(self.writes == ["/consultations"] * 3, "flight_disruption_question_mutated_booking")
                texts = ["你好", question, food_question]
                self.checks.append(self.stage)
            else:
                texts = ["你好", question]

            self.stage = "refund_processing_vs_arrival"
            deadline_question = "退款多久到账？"
            post(deadline_question)
            expect(answer).to_contain_text("第二十六条")
            expect(answer).to_contain_text("办理退款手续")
            expect(answer).to_contain_text("到账还需看金融机构")
            texts.append(deadline_question)
            self.checks.append(self.stage)

            self.stage = "lost_response_same_turn_reuse"
            dropped = True
            post("谢谢")
            expect(page.locator("#notice")).to_contain_text("可以重发原句")
            post("谢谢")
            expect(answer).to_contain_text("不客气")
            conversation = history.input_value()
            require(bool(re.fullmatch(r"[a-f0-9]{32}", conversation)), "consultation_id_invalid")
            conversation_path = f"/consultations/{conversation}"
            turns = self.read(conversation_path)["turns"]
            require([turn["text"] for turn in turns] == [*texts, "谢谢"],
                    "lost_response_created_duplicate_turn")
            self.checks.append(self.stage)

            self.stage = "reload_history_without_post"
            page.reload(wait_until="networkidle")
            login(self.token)
            writes = self.writes[:]
            page.get_by_text("票规咨询会话", exact=True).click()
            expect(history.locator("option", has_text="你好")).to_have_count(1)
            history.select_option(conversation)
            expect(log).to_contain_text(question)
            expect(log.get_by_role("button", name=label, exact=True).first).to_be_visible()
            require(self.writes == writes, "history_read_made_a_write")
            self.checks.append(self.stage)

            self.stage = "booking_clarification_survives_consultation"
            page.locator("#reservationSelect").select_option(ORDER)
            expect(log).to_contain_text(question)
            post(INITIAL)
            expect(answer).to_contain_text("请告诉我目标出发日期", timeout=12000)
            request_id = page.locator("#lookupRequestId").input_value()
            pending = self.snapshot(request_id)
            writes = len(self.writes)
            post("谢谢")
            expect(answer).to_contain_text("不客气")
            require(self.snapshot(request_id) == pending and self.writes[writes:] == ["/consultations"],
                    "consultation_affected_booking_clarification")
            post(DATE)
            expect(page.locator("#quoteDetails")).to_contain_text("需补差 42.00", timeout=12000)
            require(self.snapshot(request_id)[4]["total_models"] == 7, "consultation_used_agent_budget")
            self.checks.append(self.stage)

            if capabilities.get("pdf_fare_consultation") is True:
                self.stage = "demo_fare_clarification_survives_refresh"
                business_before = self.snapshot(request_id)
                writes = len(self.writes)
                post_consultation("查模拟费率：自愿改签")
                expect(answer).to_contain_text("舱位")
                expect(answer).to_contain_text("小时")
                first_pending = self.read(conversation_path)["pending"]
                require(first_pending["kind"] == "demo_fare"
                        and set(first_pending["missing"]) == {"cabin", "hours"}, "fare_initial_fields")
                post_consultation("谢谢")
                expect(answer).to_contain_text("不客气")
                require(self.read(conversation_path)["pending"] == first_pending, "greeting_cleared_pending_fare")
                post_consultation("经济舱")
                expect(answer).to_contain_text("小时")
                require(self.read(conversation_path)["pending"]["missing"] == ["hours"], "fare_cabin_not_saved")
                require(self.snapshot(request_id) == business_before and self.writes[writes:] == ["/consultations"] * 3,
                        "fare_clarification_wrote_booking")

                page.reload(wait_until="networkidle")
                login(self.token)
                page.get_by_text("票规咨询会话", exact=True).click()
                history.select_option(conversation)
                expect(log).to_contain_text("查模拟费率：自愿改签")
                writes = len(self.writes)
                post_consultation("离起飞还有正好 48 小时。")
                fare_reply = answer.locator(":scope > p")
                expect(fare_reply).to_contain_text("10%")
                expect(fare_reply).to_contain_text("模拟")
                for pdf_page in (1, 2, 3):
                    expect(answer.get_by_role("button", name=re.compile(rf"第 {pdf_page} 页$")).first).to_be_visible()
                resolved = self.read(conversation_path)
                require(resolved["pending"] is None, "fare_clarification_not_completed")
                references = resolved["turns"][-1]["citations"]
                require({(citation["source_id"], citation["page"]) for citation in references}
                        == {("demo-fare-table", 1), ("demo-fare-table", 2), ("demo-fare-table", 3)},
                        "fare_source_pages")
                continuation = answer.locator(".consultation-citation").filter(
                    has=page.get_by_role("button", name=re.compile(r"第 2 页$"))
                ).first
                with page.expect_popup() as opened:
                    continuation.get_by_role("button").click()
                fare_download = continuation.get_by_role("link", name=re.compile(r"下载 PDF"))
                with page.expect_download() as downloaded:
                    fare_download.click()
                original = self.library / "demo-fare-table" / references[0]["version"] / "original.pdf"
                require(downloaded.value.path().read_bytes() == original.read_bytes(), "fare_pdf_bytes_changed")
                opened.value.close()
                require(self.snapshot(request_id) == business_before and self.writes[writes:] == ["/consultations"],
                        "fare_after_reload_wrote_booking")
                self.checks.append(self.stage)

                self.stage = "demo_fare_threshold_and_real_carrier_scope"
                post_consultation("查模拟费率：经济舱自愿改签，起飞前47小时")
                expect(fare_reply).to_contain_text("30%")
                post_consultation("查模拟费率：商务舱起飞前55小时非自愿退票，扣多少比例？")
                expect(fare_reply).to_contain_text("不适用")
                expect(fare_reply).not_to_contain_text("%")
                excluded = self.read(conversation_path)["turns"][-1]["citations"]
                require([(item["source_id"], item["page"], item["block_id"]) for item in excluded]
                        == [("demo-fare-table", 3, "p0003-b0005")], "fare_scope_footnote_missing")
                post_consultation("查票规：东航自愿改签费率是多少？")
                expect(fare_reply).to_contain_text("未列出各航司")
                expect(fare_reply).not_to_contain_text("%")
                require(all(citation["source_id"] != "demo-fare-table"
                            for citation in self.read(conversation_path)["turns"][-1]["citations"]),
                        "real_carrier_received_a_demo_rate")
                require(self.snapshot(request_id) == business_before, "fare_consultation_changed_committed_quote")
                self.checks.append(self.stage)

            self.stage = "history_clears_on_traveler_change"
            other = json.loads((self.state / "credentials.json").read_bytes())["accounts"]["traveler-refund"]["token"]
            page.reload(wait_until="networkidle")
            login(other)
            page.get_by_text("票规咨询会话", exact=True).click()
            expect(history.locator(f"option[value='{conversation}']")).to_have_count(0)
            expect(log).not_to_contain_text(question)
            require(read_api(self.port, "/consultations", other)["items"] == [], "cross_owner_history_disclosed")
            require(not page_errors and self.external_requests == 0, "unexpected_browser_errors_or_external_traffic")
            self.checks.append(self.stage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", required=True, type=Path)
    args = parser.parse_args()
    replay = PdfReplay(args.corpus.resolve())
    # Playwright discovers Chromium before it starts the browser process.
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = child_environment()["PLAYWRIGHT_BROWSERS_PATH"]
    status = "failed"
    try:
        require(replay.library.is_dir(), "consultation_corpus_missing")
        replay.start()
        replay.browser_checks()
        status = "passed"
    except ReplayError as error:
        print(str(error), flush=True)
    except Exception as error:
        print(type(error).__name__, flush=True)
    finally:
        replay.stop()
    print(json.dumps({"status": status, "failed_stage": replay.stage if status == "failed" else None,
                      "checks": replay.checks, "external_browser_requests": replay.external_requests},
                     ensure_ascii=False))
    return int(status != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
