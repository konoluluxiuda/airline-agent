"""Offline development scenarios via the real PostgreSQL HTTP/worker path."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
CASES = Path(__file__).with_name("offline_scenarios.json")
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

from run_aftersales_pair import put, score as score_comparison
from airline_chinese_chat_replay import ephemeral_port
from airline_postgres_aftersales_replay import source_hashes
from airline_postgres_interview_demo import CORPUS, InterviewDemo
from airline_postgres_replay import require
from support_workbench.airline.bootstrap import validate_sources


def grade(row, order, expected, policy, policy_sha):
    tools = [step["tool"] for step in row["trace"]]
    checks = {"not_stopped": row.get("stop_reason") is None}
    if "change" in expected:
        checks.update(score_comparison(row, expected, policy, policy_sha))
        checks["order"] = (row.get("comparison") or {}).get("reservation_id") == order
        required = ["preview_change", "check_cancellation"]
        if expected["requires_review_evidence"]:
            required.append("read_cancellation_policy")
    else:
        options = row.get("flight_options") or {}
        filters = options.get("criteria", {})
        status = expected["status"]
        required = [] if status == "needs_info" else ["search_flight_options"]
        checks["order"] = options.get("reservation_id") == order
        checks["terminal_state"] = (row["state"] == ("answer" if status == "available" else "needs_info")
                                    and options.get("status") == status
                                    and options.get("missing") == expected.get("missing", []))
        checks["filters"] = all(filters.get(key) == expected.get(label) for key, label in (
            ("target_date", "date"), ("latest_departure", "latest"),
            ("max_total_cents", "total"), ("max_extra_cents", "extra")))
        items = options.get("items")
        checks["offers"] = (isinstance(items, list) and options.get("matched_count") == len(expected["offers"])
                            and all(item["date"] == expected["date"] for item in items)
                            and [[item["flight_number"], item["total_fare_cents"], item["delta_cents"]]
                                 for item in items] == expected["offers"])
    checks["tools"] = Counter(tools) == Counter(required) and row["counters"]["tool_calls"] == len(tools)
    return checks


def run_turn(app, order, payload, previous):
    key = str(uuid4())
    body = {"turn_key": key, **payload}
    if "text" in payload:
        body["search_flights"] = True
        if previous:
            body["previous_turn_key"] = previous
    app.http("POST", f"/reservations/{order}/aftersales-runs", body, actor="traveler")
    result = {}

    def finished():
        row = app.http("GET", f"/aftersales-runs/{key}", actor="traveler")
        if row["state"] in ("queued", "running"):
            return False
        result.update(row)
        return True

    app.wait_for(finished, seconds=30, code="scenario_timeout")
    require(result["run_id"] == key and result["provider_mode"] == "postgres-worker-v2-mock",
            "wrong_turn_or_provider")
    return key, result


def observe(row):
    options = row.get("flight_options") or {}
    comparison = row.get("comparison") or {}
    return {
        "state": row["state"], "stop_reason": row.get("stop_reason"),
        "tools": [step["tool"] for step in row.get("trace", [])], "counters": row.get("counters"),
        "status": options.get("status"), "missing": options.get("missing"), "filters": options.get("criteria"),
        "offers": [[i["flight_number"], i["total_fare_cents"], i["delta_cents"]] for i in options.get("items") or []],
        "change": comparison.get("change"),
        "cancellation": {k: v for k, v in comparison.get("cancellation", {}).items()
                         if k in ("status", "code", "missing", "refund_cents")},
    }


def snapshot(app):
    return app.protected(), app.audit_rows(), app.pg_counts()["reviews"]


def execute(app, cases, report):
    _, policy, _, provenance = validate_sources()
    report["snapshot_sha256"] = provenance["db"]["sha256"]
    app.prepare_instance()
    capabilities = app.http("GET", "/agent-capabilities", actor=None)
    require(capabilities["aftersales_real_model_configured"] is False, "offline_only")
    worker = app.start_worker(None)
    app.wait_for(lambda: any(e.get("status") == "worker-ready" for e in worker.messages()),
                 seconds=20, code="worker_not_ready")
    before = snapshot(app)
    for case in cases:
        previous = None
        result = {"id": case["id"], "group": case["group"], "turns": [], "passed": False}
        report["cases"].append(result)
        for step in case["turns"]:
            previous, row = run_turn(app, case["order"], step["input"], previous)
            checks = grade(row, case["order"], step["expected"], policy, provenance["policy"]["sha256"])
            result["turns"].append({"checks": checks, "actual": observe(row)})
        result["passed"] = all(all(t["checks"].values()) for t in result["turns"])
    report["protected_unchanged"] = before == snapshot(app)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    out = (ROOT / parser.parse_args().output).absolute()
    if out.parent != ROOT / "evidence" or out != out.resolve() or not out.name.startswith("airline-scenarios-"):
        parser.error("use a fresh evidence/airline-scenarios-* directory")
    out.mkdir(mode=0o700)
    cases = json.loads(CASES.read_bytes())
    require(cases and len({c["id"] for c in cases}) == len(cases) and all(c["turns"] for c in cases),
            "empty_or_duplicate_case")
    put(out / "frozen-cases.json", cases)
    inputs = source_hashes()
    for path in (CASES, Path(__file__).resolve(), CASES.with_name("run_aftersales_pair.py")):
        inputs[str(path.relative_to(ROOT))] = sha256(path.read_bytes()).hexdigest()
    report = {"mode": "offline_postgres_fixture", "status": "failed", "cases": [], "sources": inputs}
    app = InterviewDemo(CORPUS, live=False)
    app.port = ephemeral_port()
    try:
        execute(app, cases, report)
        report["sources_unchanged"] = all(sha256((ROOT / p).read_bytes()).hexdigest() == h for p, h in inputs.items())
        if report["protected_unchanged"] and report["sources_unchanged"] and all(c["passed"] for c in report["cases"]):
            report["status"] = "passed"
    except Exception as exc:
        report["error_type"] = type(exc).__name__
    finally:
        try:
            app.cleanup(report["status"] == "passed")
        except Exception as exc:
            report.update(status="failed", cleanup_error=type(exc).__name__)
        report["cleanup"] = app.report.get("cleanup", {})
        report["passed_cases"] = sum(c["passed"] for c in report["cases"])
        report["total_cases"] = len(cases)
        turns = [turn for case in report["cases"] for turn in case["turns"]]
        report["passed_turns"] = sum(all(t["checks"].values()) for t in turns)
        report["total_turns"] = sum(len(c["turns"]) for c in cases)
        report["tool_calls"] = sum(len(t["actual"]["tools"]) for t in turns)
        report["fixture_decisions"] = sum((t["actual"]["counters"] or {}).get("model_calls", 0) for t in turns)
        put(out / "report.json", report)
    print(json.dumps({k: report.get(k) for k in (
        "status", "passed_cases", "total_cases", "passed_turns", "total_turns",
        "tool_calls", "fixture_decisions", "error_type", "cleanup")}))
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
