"""Run the Chinese preference-to-booking journey against an isolated offline workbench."""
import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

import airline_postgres_case_replay as demo
from airline_chinese_chat_replay import ephemeral_port
from airline_postgres_raw_input_replay import send_message


def journey(browser, url, output, report):
    page = browser.new_page(viewport={"width":1440, "height":1000})
    demo.CaseReplay.traveler(page, url)
    reply = page.locator(".chat-bubble:not(.traveler-message)").last
    writes = []
    errors = []
    page.on("pageerror", lambda error: errors.append(type(error).__name__))
    page.on("request", lambda r: writes.append(urlsplit(r.url).path) if r.method == "POST" else None)

    def ask(text, expected):
        send_message(page, text)
        expect(reply).to_contain_text(expected, timeout=20000)
        report["conversation"].append({"text":text, "answer":reply.inner_text()})

    ask("目的地是洛杉矶，出发地是迈阿密，5月16日两人，先不要下午的班，帮我找经济舱。", "可接受的起飞范围")
    expect(page.locator("#reservationSelect")).to_have_value("0BMOWC")
    ask("我改主意了，只要最晚15:00起飞，预算30元。", "补")
    expect(reply).to_contain_text("新票总价")
    expect(reply.get_by_role("button", name="选择 HAT019")).to_have_count(0)
    expect(page.locator("#reservationSelect")).to_have_value("0BMOWC")
    ask("我说的是整单最多补30元。", "HAT232")
    numbers = reply.locator("[data-flight-offer]")
    assert numbers.evaluate_all("(els) => els.map(el => el.dataset.flightOffer)") == ["HAT019","HAT232"]
    expect(reply).to_contain_text("294.00")
    expect(reply).to_contain_text("346.00")
    page.screenshot(path=output / "offers.png", full_page=True)
    page.reload(wait_until="networkidle")
    expect(reply).to_contain_text("HAT232")
    ask("第二班为什么贵？", "52.00")
    expect(reply).to_contain_text("120 分钟")
    ask("那班能退吗？", "HAT232")
    expect(reply.get_by_role("button", name="查原订单退款")).to_be_visible()
    ask("改成整单总票价不超过200元", "没有符合")
    ask("把整单总票价调到300元", "HAT019")
    expect(reply.locator("[data-flight-offer]")).to_have_count(1)
    ask("选第二班", "请说明")
    ask("选第一班", "HAT019")
    ask("不要这班了", "已取消候选选择")
    ask("用礼品卡gift_card_1617909支付", "请先选择")
    expect(page.locator("#quoteState")).to_have_text("尚无方案")
    ask("选第一班", "HAT019")
    ask("当前有哪些可以使用的卡，余额多少", "272.00")
    report["consultation_posts"] = list(writes)
    assert set(writes) <= {"/demo-session", "/flight-search-orders", "/reservations/0BMOWC/aftersales-runs"}
    ask("用礼品卡gift_card_1617909支付", "方案")
    expect(page.locator("#quoteDetails")).to_contain_text("24.00", timeout=20000)
    expect(page.locator("#quoteDetails")).to_contain_text("HAT019")
    ask("表里写10%，为什么我这次退差24元，是怎么算出来的？", "147.00")
    expect(reply).to_contain_text("159.00")
    expect(reply).to_contain_text("2 人")
    expect(reply.get_by_text("查看本单核价的政策依据")).to_be_visible()

    page.locator("#ownerConsent").check()
    page.get_by_role("button", name="旅客明确确认方案").click()
    expect(page.locator("#quoteState")).to_have_text("旅客已确认")
    manager = browser.new_page()
    queue = demo.CaseReplay.manager(manager, url)
    queue.get_by_role("listitem").filter(has_text="0BMOWC").get_by_role("button",name="查看方案").click()
    manager.locator("#operatorConsent").check()
    manager.get_by_role("button", name="办理人员提交").click()
    expect(manager.locator("#quoteState")).to_have_text("已办理")
    receipt = manager.locator("#receiptDetails").get_by_text("凭据：",exact=True).locator("..").locator("span").last.inner_text()
    page.reload(wait_until="networkidle")
    page.get_by_role("region", name="我的售后").get_by_role("listitem").filter(has_text="0BMOWC").get_by_role("button", name="打开售后").click()
    expect(page.locator("#receiptDetails")).to_contain_text(receipt)
    expect(page.locator("#reservationDetails")).to_contain_text("HAT019")
    ask("当前有哪些可以使用的卡，余额多少", "296.00")
    assert not errors
    report.update(receipt=receipt, balance_before="272.00", balance_after="296.00")
    page.screenshot(path=output / "receipt.png", full_page=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    output = parser.parse_args().output.resolve()
    if output.parent != demo.ROOT / "evidence" or not output.name.startswith("airline-flight-discovery-"):
        parser.error("use a new evidence/airline-flight-discovery-* directory")
    output.mkdir(mode=0o700)
    report = {"mode":"local_fixture", "real_provider_calls":0, "conversation":[], "status":"failed"}
    demo.API_PORT = ephemeral_port()
    replay = demo.CaseReplay()
    try:
        with replay.workbench(resumed=False) as url, demo.browser_environment() as env, sync_playwright() as pw, \
                pw.chromium.launch(headless=True, env=env) as browser:
            journey(browser, url, output, report)
        report["status"] = "passed"
    finally:
        report["cleanup_confirmed"] = replay.cleanup()
        (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return int(report["status"] != "passed" or not report["cleanup_confirmed"])


if __name__ == "__main__":
    raise SystemExit(main())
