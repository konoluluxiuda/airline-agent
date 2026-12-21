"""Verify read-only flight tradeoffs and explicit constraint changes in Chromium."""
import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

import airline_postgres_case_replay as demo
from airline_chinese_chat_replay import ephemeral_port
from airline_postgres_raw_input_replay import send_message


FIRST = (
    "我和同事两个人从迈阿密到洛杉矶，2024年5月16日想上午出发，经济舱，整单最多补30元。"
    "两个条件不能同时满足，先告诉我差在哪，别动订单。"
)


def journey(page, url, out, report):
    page.set_default_timeout(12000)
    errors, posts, search_runs = [], [], []
    page.on("pageerror", lambda exc: errors.append(type(exc).__name__))

    def observe(response):
        path = urlsplit(response.url).path
        if response.request.method == "POST":
            posts.append(path)
        if response.request.method == "GET" and path.startswith("/aftersales-runs/") and response.ok:
            data = response.json()
            if data.get("flight_options") and data["state"] in ("answer", "needs_info") and data["run_id"] not in search_runs:
                search_runs.append(data["run_id"])
                report["turns"].append({key: data.get(key) for key in ("run_id", "trace", "counters", "flight_options")})

    page.on("response", observe)
    demo.CaseReplay.traveler(page, url)
    reply = page.locator(".chat-bubble:not(.traveler-message)").last
    diagnostic = reply.locator("[data-flight-tradeoff]")
    send_message(page, FIRST)
    expect(diagnostic).to_have_count(2, timeout=22000)
    for label in ("HAT008", "多 12.00 模拟元", "HAT232", "晚 61 分钟"):
        expect(reply).to_contain_text(label)
    expect(reply.locator("[data-flight-offer]")).to_have_count(0)
    exact = report["turns"][-1]
    assert exact["flight_options"]["delivery_mode"] == "fixed_rules"
    assert exact["counters"] == {"model_calls": 0, "tool_calls": 3}
    assert all(s.get("decision_source") == "fixed_rules" and s["model_step"] is None for s in exact["trace"])
    details = reply.locator("details").filter(has_text=exact["run_id"])
    details.locator("summary").click()
    expect(details).to_contain_text("固定规则")
    expect(details).not_to_contain_text("本地模型替身")
    report["checks"].append("two_grounded_fixed_rule_probes_no_model_decisions_or_selectable_flights")
    page.screenshot(path=out / "tradeoffs.png", full_page=True)

    initial_posts = len(posts)
    page.reload(wait_until="networkidle")
    expect(diagnostic).to_have_count(2)
    assert posts[initial_posts:] == ["/demo-session"], posts[initial_posts:]
    restored = reply.locator("details").filter(has_text=exact["run_id"])
    expect(restored.locator("summary")).to_have_count(1)
    assert len(search_runs) == 1
    report["checks"].append("refresh_recovers_same_fixed_plan_and_does_not_dispatch")
    send_message(page, "选第一班")
    expect(reply).to_contain_text("请先明确要调整的上限")
    send_message(page, "用礼品卡gift_card_1617909支付")
    expect(reply).to_contain_text("请先明确要调整的上限")
    expect(page.locator("#quoteState")).to_have_text("尚无方案")
    report["checks"].append("refresh_and_attempted_selection_or_payment_never_adopt_a_what_if")

    send_message(page, "下午绝对不行，钱可以再商量。")
    expect(diagnostic).to_have_count(1, timeout=20000)
    expect(reply).to_contain_text("HAT008")
    expect(reply).not_to_contain_text("HAT232")
    expect(reply.locator("[data-flight-offer]")).to_have_count(0)
    assert report["turns"][-1]["flight_options"]["criteria"]["latest_departure"] == "11:59"
    report["checks"].append("revised_hard_time_excludes_later_probe_and_preserves_cap")
    page.screenshot(path=out / "keep-morning.png", full_page=True)
    diagnostic.click()
    expect(reply.locator("[data-flight-offer]")).to_have_count(1, timeout=20000)
    expect(reply).to_contain_text("HAT008")
    expect(reply).to_contain_text("整单最多补 42.00 模拟元")
    expect(page.locator("#quoteState")).to_have_text("尚无方案")
    expect(page.locator("#reservationDetails")).to_contain_text("HAT250")
    assert report["turns"][-1]["flight_options"]["criteria"]["latest_departure"] == "11:59"
    report["checks"].append("explicit_cap_change_triggers_fresh_exact_search_without_selection_or_quote")

    send_message(page, "当前有哪些可以使用的卡，余额多少")
    expect(reply).to_contain_text("272.00")
    report["checks"].append("wallet_and_order_unchanged")
    assert not errors, errors
    assert set(posts) <= {"/demo-session", "/flight-search-orders", "/reservations/0BMOWC/aftersales-runs"}, posts
    assert len(search_runs) == 3, search_runs
    report["post_paths"] = posts
    report["errors"] = errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    out = parser.parse_args().output.resolve()
    if out.parent != demo.ROOT / "evidence" or not out.name.startswith("airline-flight-negotiation-"):
        parser.error("use a new evidence/airline-flight-negotiation-* directory")
    out.mkdir(mode=0o700)
    report = {"mode":"PostgreSQL + Chromium + local fixture", "real_provider_calls":0,
              "status":"failed", "checks":[], "turns":[]}
    demo.API_PORT = ephemeral_port()
    replay = demo.CaseReplay()
    try:
        with replay.workbench(resumed=False) as url, demo.browser_environment() as env, sync_playwright() as pw, \
                pw.chromium.launch(headless=True, env=env) as browser:
            journey(browser.new_page(viewport={"width":1440,"height":1000}), url, out, report)
        report["status"] = "passed"
    finally:
        report["cleanup_confirmed"] = replay.cleanup()
        (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return int(report["status"] != "passed" or not report["cleanup_confirmed"])


if __name__ == "__main__":
    raise SystemExit(main())
