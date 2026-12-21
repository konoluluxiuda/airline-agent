#!/usr/bin/env python3
"""Bounded, read-only live browser acceptance for one spoken flight discovery journey."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit

from run_aftersales_raw_live import LiveReplay, ROOT, browser_environment, key_from_input, probe, require, source_hashes
from airline_chinese_chat_replay import ephemeral_port
from airline_postgres_raw_input_replay import send_message
from playwright.sync_api import expect, sync_playwright


ORDER = "0BMOWC"
TURNS = (
    "我和同事两个人从迈阿密到洛杉矶，2024年5月16日最晚15:00起飞，想找便宜的经济舱，预算300元。",
    "预算指两个人整单的新票总价，最多300元。",
    "整单新票总价改为360元，按最早起飞排序。",
)
EXPECTED = ([], ["HAT019"], ["HAT008", "HAT232", "HAT019"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--provider-key-stdin", action="store_true")
    parser.add_argument("--schedule", action="store_true", help="check an unbooked route and total fares")
    parser.add_argument("--one-stop", action="store_true", help="check the cross-midnight connection in schedule mode")
    parser.add_argument("--negotiate", action="store_true", help="replay the MORNING conflict and its hard-time follow-up")
    args = parser.parse_args()
    if args.negotiate and (args.one_stop or args.schedule):
        parser.error("the MORNING case uses the bound traveler order")
    if args.one_stop:
        args.schedule = True
    out = (ROOT / args.output).absolute()
    if out.parent != ROOT / "evidence" or out.resolve() != out or not out.name.startswith("airline-flight-discovery-live-"):
        parser.error("use a new evidence/airline-flight-discovery-live-* directory")
    out.mkdir(mode=0o700)
    probe.configure_driver()
    replay = LiveReplay()
    replay.port = ephemeral_port()
    origin = f"http://127.0.0.1:{replay.port}"
    start_path = "/flight-search-runs" if args.schedule else f"/reservations/{ORDER}/aftersales-runs"
    turns = ("我还没有订单，5月16日从费城到拉瓜迪亚，两个人总预算250元，想找便宜的经济舱。",) if args.schedule else TURNS
    expected_flights = (["HAT135", "HAT001"],) if args.schedule else EXPECTED
    if args.one_stop:
        turns = ("我想查新票，5月16日从迈阿密到芝加哥，两人经济舱，整单最多450元，查一次中转。",)
        expected_flights = (["HAT200 → HAT090"],)
    attempts = 2 if args.schedule else 5
    case_hashes = {}
    if args.negotiate:
        data = Path(__file__).with_name("negotiation_cases")
        for filename in ("inputs.json", "expected.json"):
            case_hashes[filename] = sha256((data / filename).read_bytes()).hexdigest()
        case = next(c for c in json.loads((data/"inputs.json").read_text()) if c["id"] == "MORNING")
        labels = json.loads((data/"expected.json").read_text())["MORNING"]
        require(case["order"] == ORDER and len(case["turns"]) == len(labels) == 2, "unexpected_case")
        turns, expected_flights, attempts = case["turns"], [label["exact"] for label in labels], 7
    report = {"mode": "PostgreSQL + Chromium + real DeepSeek", "max_instance_attempts": 10,
              "expected_model_attempts": attempts, "order": None if args.schedule else ORDER, "turns": [], "blocked_browser_requests": 0,
              "real_airline_transactions": 0, "source_sha256_at_start": source_hashes()}
    if case_hashes:
        report.update(case_id="MORNING", case_source_sha256=case_hashes)
    before = None
    try:
        key = key_from_input(pipe=args.provider_key_stdin)
        replay.prepare_instance()
        before = replay.protected(), replay.audit_rows(), replay.pg_counts()["reviews"]
        replay.start_live_worker(key)
        del key
        with browser_environment() as env, sync_playwright() as pw, pw.chromium.launch(headless=True, env=env) as browser:
            with browser.new_context(viewport={"width": 1440, "height": 1000}) as ctx:
                def guard(route):
                    req = route.request
                    path = urlsplit(req.url).path
                    if req.url.startswith(origin + "/") and (req.method == "GET" or
                            req.method == "POST" and path in ("/demo-session", "/flight-search-orders", start_path)):
                        route.continue_()
                    else:
                        report["blocked_browser_requests"] += 1
                        route.abort()
                ctx.route("**/*", guard)
                page = ctx.new_page()
                page.goto(origin, wait_until="networkidle")
                expect(page.get_by_role("region", name="我的售后")).to_be_visible()
                expect(page.locator("#reservationSelect")).to_have_value("")
                previous = None
                for i, (text, expected) in enumerate(zip(turns, expected_flights), 1):
                    entry = {"message": text}
                    report["turns"].append(entry)
                    started = time.monotonic()
                    with page.expect_response(lambda r: r.request.method == "POST" and r.url == origin + start_path,
                                              timeout=10000) as enqueued:
                        send_message(page, text)
                    response = enqueued.value
                    entry["request"] = response.request.post_data_json
                    require(response.ok and entry["request"].get("previous_turn_key") == previous, "enqueue_failed")
                    previous = entry["request"]["turn_key"]
                    record = None
                    def terminal():
                        nonlocal record
                        record = replay.value(previous)
                        return record["state"] not in ("queued", "running")
                    replay.wait_for(terminal, seconds=68, code="discovery_timeout")
                    entry["elapsed_ms"] = round(1000*(time.monotonic()-started))
                    entry["result"] = {k:record.get(k) for k in (
                        "run_id", "state", "stop_reason", "provider_mode", "protocol", "flight_options", "counters", "action", "trace", "rejected_tool")}
                    result = record.get("flight_options")
                    require(result is not None and [r["flight_number"] for r in result["items"]] == expected,
                            "unexpected_flight_discovery_result")
                    if args.schedule:
                        require(result["mode"] == "schedule" and record["trace"][0]["tool"] == "search_flight_options"
                                and [row["total_fare_cents"] for row in result["items"]] == ([44800] if args.one_stop else [21400, 24400])
                                and all(row.get("delta_cents") is None for row in result["items"]), "unexpected_schedule_fares")
                        if args.one_stop:
                            connection = result["items"][0]
                            require(connection["transfer_airport"] == "LAX" and connection["layover_minutes"] == 180
                                    and connection["segments"][1]["date"] == "2024-05-17",
                                    "incorrect_connection")
                    elif args.negotiate:
                        require(result.get("delivery_mode") not in {"fixed_fallback","fixed_rules"},
                                "business_result_delivered_by_rules")
                        label = labels[i-1]
                        actual = {t["dimension"]: [t["item"]["flight_number"], t["item"]["delta_cents"]]
                                  for t in result.get("tradeoffs", []) if t.get("item")}
                        require(record["state"] == "needs_info" and result["status"] == label["state"]
                                and result["matched_count"] == 0 and actual == label["tradeoffs"], "wrong_tradeoffs")
                        require(result["criteria"]["max_extra_cents"] == 3000
                                and result["criteria"]["latest_departure"] == "11:59"
                                and result["criteria"]["earliest_departure"] == "06:00", "original_terms_changed")
                        required = 3 if i == 1 else 2
                        require(record["counters"] == {"tool_calls": required, "model_calls": required + 1}
                                and record["trace"][0]["tool"] == "search_flight_options", "unexpected_decision_count")
                    elif i == 1:
                        require("budget" in result["missing"] and record["counters"]["tool_calls"] == 0,
                                "did_not_clarify_budget")
                    else:
                        require(result["items"][0]["delta_cents"] == (-2400 if i == 2 else 4200)
                                and record["trace"][0]["tool"] == "search_flight_options", "unexpected_grounded_fares")
                    bubble = page.locator(f'[data-aftersales-run="{previous}"]')
                    visible = "HAT090" if args.one_stop else expected[0] if expected else "预算"
                    if args.negotiate:
                        visible = "HAT008"
                    expect(bubble).to_contain_text(visible, timeout=12000)
                    if args.negotiate:
                        expect(bubble.locator("[data-flight-offer]")).to_have_count(0)
                        if i == 1:
                            expect(bubble).to_contain_text("HAT232")
                        else:
                            expect(bubble).not_to_contain_text("HAT232")
                    entry["visible_reply"] = bubble.inner_text()
                    page.screenshot(path=out/f"turn-{i}.png", full_page=True)
                    if i == 2 or args.schedule or args.negotiate:
                        reserved = replay.budget()["attempts_reserved"]
                        page.reload(wait_until="networkidle")
                        expect(page.locator("#reservationSelect")).to_have_value("" if args.schedule else ORDER)
                        expect(bubble).to_contain_text(visible, timeout=12000)
                        require(replay.budget()["attempts_reserved"] == reserved, "refresh_dispatched_again")
                        entry["restored_without_new_attempt"] = True
                    entry["passed"] = True
    except Exception as error:
        report["error_type"] = type(error).__name__
        if type(error).__name__ == "ReplayError":
            report["error_code"] = str(error)
    finally:
        try:
            if before is not None:
                report["provider"] = replay.account()
                report["protected_unchanged"] = before == (replay.protected(), replay.audit_rows(), replay.pg_counts()["reviews"])
        finally:
            replay.cleanup(False)
            report["cleanup"] = replay.report["cleanup"]
            report["source_files_changed_during_run"] = [name for name, digest in source_hashes().items()
                                                        if report["source_sha256_at_start"].get(name) != digest]
            provider = report.get("provider", {})
            passed = (len(report["turns"]) == len(turns) and all(t.get("passed") for t in report["turns"])
                      and report.get("protected_unchanged") and provider.get("ledger_consistent")
                      and provider.get("received") == attempts and provider.get("unknown_or_pending") == 0
                      and not report["source_files_changed_during_run"] and report["blocked_browser_requests"] == 0 and all(report["cleanup"].values()))
            report["status"] = "passed" if passed else "measured_with_failures"
            (out/"report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf8")
            print(json.dumps({"status": report["status"], "received": provider.get("received"), "file": str(out/"report.json")}))
    return int(report["status"] != "passed")


if __name__ == "__main__":
    sys.exit(main())
