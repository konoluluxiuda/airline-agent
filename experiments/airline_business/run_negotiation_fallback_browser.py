"""Exercise the PostgreSQL discovery worker's settled invalid-model-action handoff in Chromium."""
import argparse
import json
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from run_aftersales_raw_live import LiveReplay, ROOT, browser_environment, probe, require
import airline_postgres_aftersales_live_replay as transport
from airline_chinese_chat_replay import ephemeral_port
from airline_flight_negotiation_replay import FIRST
from airline_postgres_raw_input_replay import send_message
from playwright.sync_api import expect, sync_playwright


def start_fault_worker(replay):
    # Only replace the provider's HTTP response, retaining the real adapter, queue,
    # tool calls, worker, per-attempt ledger and the PostgreSQL transactions.
    marker = '    action = fixture(messages, tool_definitions())'
    choose = '''    data = json.loads(messages[0]["content"])
    if count == 0 and data.get("original_status") == "not_searched":
        action = {"type": "tool", "name": "search_flight_options", "arguments": {}}
    elif count == 1 and data.get("original_status") == "empty":
        action = {"type": "invalid_tool", "message": "INVALID_FIXTURE_OUTPUT"}
    else:
        raise httpx.LocalProtocolError("unexpected_dispatch_or_tool_feedback")'''
    require(transport._MOCK_WORKER.count(marker) == 1, "unexpected_mock_protocol")
    source = transport._MOCK_WORKER.replace(marker, choose)
    command = replay.cli("worker", "--loop", "--worker-id", "negotiation-fault", "--provider-key-stdin")
    with patch.object(transport, "_MOCK_WORKER", source):
        child = transport.ProviderChild(command, transport.OFFLINE_KEY, live=False, label="offline-fault-worker")
    replay.children.append(child)
    replay.wait_for(lambda: any(x["status"] == "worker-ready" for x in child.messages()),
                    seconds=20, code="fault_worker_not_ready")


def verify(page, origin, replay, output, report):
    submitted = []
    unexpected_posts = []
    browser_errors = []
    endpoint = "/reservations/0BMOWC/aftersales-runs"
    def watch(request):
        if request.method != "POST":
            return
        path = urlsplit(request.url).path
        if path == endpoint:
            submitted.append(request.post_data_json["turn_key"])
        elif path not in ("/demo-session", "/flight-search-orders"):
            unexpected_posts.append(path)
    page.on("request", watch)
    page.on("pageerror", lambda exception: browser_errors.append(type(exception).__name__))
    page.goto(origin, wait_until="networkidle")
    expect(page.get_by_role("region", name="我的售后")).to_be_visible()
    with page.expect_response(lambda r: r.request.method == "POST" and urlsplit(r.url).path == endpoint) as sent:
        send_message(page, FIRST)
    require(sent.value.ok and len(submitted) == 1, "browser_enqueue_failed")
    run_id = submitted[0]
    bubble = page.locator(f'[data-aftersales-run="{run_id}"]')
    expect(bubble).to_contain_text("固定规则", timeout=18000)
    expect(bubble).not_to_contain_text("INVALID_FIXTURE_OUTPUT")
    expect(bubble.locator("[data-flight-offer]")).to_have_count(0)
    for text in ("HAT008", "多 12.00 模拟元", "HAT232", "晚 61 分钟"):
        expect(bubble).to_contain_text(text)
    bubble.get_by_text("查看退改分析依据", exact=True).click()
    expect(bubble).to_contain_text("模型中断后由固定规则接续")
    report["visible_reply"] = bubble.inner_text()
    result = replay.value(run_id)
    projected = result["flight_options"]
    require(projected["status"] == "empty" and not projected["items"] and projected["delivery_mode"] == "fixed_fallback"
            and projected["fallback_reason"] == "settled_invalid_action", "unexpected_fallback_decision")
    require([row["tool"] for row in result["trace"]] == ["search_flight_options", "probe_flight_budget", "probe_later_departure"]
            and [row.get("decision_source") for row in result["trace"]][1:] == ["fixed_fallback"] * 2,
            "wrong_attribution_or_repeated_tool")
    require(result["counters"] == {"model_calls": 2, "tool_calls": 3}, "wrong_counters")
    observed = {row["dimension"]:row for row in projected["tradeoffs"]}
    require(observed["budget"]["item"]["delta_cents"] == 4200 and observed["budget"]["over_budget_cents"] == 1200
            and observed["time"]["item"]["delta_cents"] == 2800 and observed["time"]["minutes_later"] == 61,
            "unverified_tradeoffs")
    report["checks"].extend(["visible_fallback_disclosure_and_host_grounded_tradeoffs",
                              "one_exact_read_two_fallback_probes_no_repeated_model_dispatch"])
    report["run"] = {key:result[key] for key in ("run_id","state","stop_reason","trace","counters","action","flight_options")}
    page.screenshot(path=output/"settled-fallback.png", full_page=True)
    before = replay.account()
    require(before["attempts_reserved"] == 2 and before["unknown_or_pending"] == 0 and before["ledger_consistent"]
            and [a["state"] for a in before["attempts"]] == ["settled","settled"]
            and before["attempts"][1]["dispatch_state"] == "rejected", "inconsistent_model_ledger")
    report["provider"] = before
    page.reload(wait_until="networkidle")
    expect(bubble).to_contain_text("固定规则")
    expect(bubble).to_contain_text("HAT008")
    require(replay.account() == before and submitted == [run_id] and not unexpected_posts and not browser_errors,
            "refresh_posted_replay_or_browser_error")
    report["checks"].append("same_tab_refresh_without_new_model_or_business_writes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    out = (ROOT / parser.parse_args().output).absolute()
    if out.parent != ROOT / "evidence" or out.resolve() != out or not out.name.startswith("airline-negotiation-fallback-"):
        parser.error("use a new evidence/airline-negotiation-fallback-* directory")
    out.mkdir(mode=0o700)
    probe.configure_driver()
    replay = LiveReplay()
    replay.port = ephemeral_port()
    report = {"status":"failed","mode":"Chromium + PostgreSQL + live worker using mocked HTTP transport",
              "real_provider_calls":0,"checks":[]}
    try:
        replay.prepare_instance()
        protected = lambda: (replay.protected(), replay.audit_rows(), replay.pg_counts()["reviews"])
        before = protected()
        start_fault_worker(replay)
        with browser_environment() as env, sync_playwright() as pw, pw.chromium.launch(headless=True, env=env) as browser:
            verify(browser.new_page(viewport={"width":1440,"height":1000}), f"http://127.0.0.1:{replay.port}", replay, out, report)
        require(protected() == before, "protected_records_changed")
        report["checks"].append("protected_booking_wallet_inventory_receipts_audit_and_review_tasks_unchanged")
        report["status"] = "passed"
    finally:
        replay.cleanup(False)
        report["cleanup"] = replay.report["cleanup"]
        (out/"report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(json.dumps({"status":report["status"],"checks":len(report["checks"]),"real_provider_calls":0}))


if __name__ == "__main__":
    main()
