#!/usr/bin/env python3
"""Freeze, execute and score the order-grouped aftersales acceptance set."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
import json
from pathlib import Path
from statistics import median
import tempfile
import time
from uuid import uuid4

import httpx

from run_aftersales_pair import (
    ACTOR, CASES as DEVELOPMENT_CASES, KEYS, OTHER_ACTOR, ROOT, WORKSPACE,
    business_digest, digest, fixed_with_equal_tools, put, score, seed, source_hashes,
)
from run_aftersales_provider_probe import completion
from airline_aftersales_agent import AftersalesAgent, MAX_MODELS, MAX_TOOLS, RUN_SECONDS
from airline_aftersales_provider_host import AftersalesProviderAgent, initialize_aftersales_provider_runs
from support_workbench.airline.aftersales_model import AftersalesFixture, tool_definitions
from support_workbench.airline.aftersales_provider import AftersalesDeepSeekAdapter
from support_workbench.airline.bootstrap import DEMO_ORDERS, validate_sources
from support_workbench.airline.contracts import AirlineError
from support_workbench.airline.provider_store import DEFAULT_RESERVATION_MICROUSD, ProviderBudgetStore


SPEC = Path(__file__).with_name("aftersales_holdout_cases.json")
PRIOR_CONTEXTS = tuple(ROOT / f"data/candidates/airline-business-{version}/host-context/contexts.jsonl"
                       for version in ("v0", "v1"))
LANES = ("same_tools_fixed", "local_graph", "mock_provider_graph")
CASES_PER_GROUP, GROUPS = 2, 4
CASE_FIELDS = {"id", "group", "order_id", "fields", "mutations", "expected", "rationale"}
_FEEDBACK = "HOST TOOL FEEDBACK DATA "
_BUDGET_CAPS = {"aftersales_budget_exhausted", "aftersales_provider_budget"}
_ROUTING_FAILURES = {"aftersales_invalid_tool_arguments", "aftersales_tool_not_applicable",
                     "aftersales_duplicate_tool", "illegal_tool", "aftersales_invalid_delivery", "invalid_action"}


def assert_valid(condition, reason):
    if not condition:
        raise ValueError(reason)


def sha(path):
    return digest(path.read_bytes())


def hashes():
    files = source_hashes()
    for path in (Path(__file__), Path(__file__).with_name("run_aftersales_provider_probe.py"),
                 *(ROOT / filename for filename in (
                     "scripts/airline_aftersales_provider_host.py",
                     "src/support_workbench/airline/aftersales_provider.py",
                     "src/support_workbench/airline/aftersales_provider_dispatch.py",
                     "src/support_workbench/airline/deepseek_provider.py",
                     "src/support_workbench/airline/provider_store.py",
                 ))):
        files[str(path.relative_to(ROOT))] = sha(path)
    return files


def validate_groups(cases, source):
    assert_valid(len(cases) == GROUPS * CASES_PER_GROUP and all(set(case) == CASE_FIELDS for case in cases),
                 "case_schema_or_count")
    assert_valid(len({case["id"] for case in cases}) == len(cases), "duplicate_case_id")
    orders = source["reservations"]
    prior = set(DEMO_ORDERS.values())
    prior.update(case["order_id"] for case in json.loads(DEVELOPMENT_CASES.read_bytes()))
    for context in PRIOR_CONTEXTS:
        prior.update(json.loads(row)["requested_reservation_id"] for row in context.read_text().splitlines() if row)
    prior_owners = {orders[key]["user_id"] for key in prior}
    prior_routes = {tuple(orders[key][part] for part in ("origin", "destination")) for key in prior}
    grouped = defaultdict(list)
    for case in cases:
        assert_valid(case["id"].startswith("AFTERSALES-HOLDOUT-")
                     and set(case["fields"]) <= set(KEYS)
                     and case["order_id"] in orders and case["rationale"], "invalid_case_identity")
        grouped[case["group"]].append(case)
    assert_valid(len(grouped) == GROUPS, "incorrect_group_count")
    order_ids, owners, routes = set(), set(), set()
    for cases_in_group in grouped.values():
        assert_valid(len(cases_in_group) == CASES_PER_GROUP, "incorrect_cases_per_group")
        order_id = cases_in_group[0]["order_id"]
        assert_valid(all(case["order_id"] == order_id for case in cases_in_group), "group_order_mismatch")
        order = orders[order_id]
        owner, route = order["user_id"], (order["origin"], order["destination"])
        assert_valid(order_id not in order_ids | prior and owner not in owners | prior_owners,
                     "holdout_order_or_owner_collision")
        order_ids.add(order_id)
        owners.add(owner)
        routes.add(route)
    assert_valid(len(routes) == GROUPS and not routes & prior_routes, "holdout_route_collision")
    return {
        "holdout_orders": len(order_ids), "holdout_owners": len(owners), "holdout_routes": len(routes),
        "prior_orders_excluded": len(prior), "prior_owners_excluded": len(prior_owners),
        "overlapping_directed_routes": [list(route) for route in sorted(routes & prior_routes)],
        "snapshot_mutations": sum(bool(case["mutations"]) for case in cases),
        "compared_inputs_are_structured": True,
    }


def validate_labels(cases):
    for case in cases:
        label = case["expected"]
        for name, valid in (
            ("change", {"available", "needs_info", "rejected"}),
            ("cancellation", {"available", "needs_info", "needs_review", "denied"}),
        ):
            item = label[name]
            assert_valid(item["status"] in valid, "invalid_option_status")
            if item["status"] == "available":
                required = {"delta_cents"} if name == "change" else {"refund_cents", "payment_id"}
                assert_valid(required <= set(item), "missing_amount_or_destination")
            elif item["status"] == "needs_info":
                assert_valid(bool(item["missing"]) and set(item["missing"]) <= set(KEYS), "invalid_expected_missing")
            else:
                assert_valid(bool(item["code"]), "missing_expected_reason")
        assert_valid(label["requires_review_evidence"] == (label["cancellation"]["status"] == "needs_review"),
                     "inconsistent_expected_review")
        if label["requires_review_evidence"]:
            assert_valid(bool(label.get("review_evidence_excerpt")), "missing_expected_policy_excerpt")
        if label["alternatives"]:
            assert_valid(label.get("requires_alternative_search") is True
                         and all(set(flight) == {"flight_number", "date", "cabin", "delta_cents", "available_seats"}
                                 for flight in label["alternatives"]), "invalid_expected_alternatives")


def freeze(output):
    cases = json.loads(SPEC.read_bytes())
    source, _, _, provenance = validate_sources()
    isolation = validate_groups(cases, source)
    validate_labels(cases)
    inputs = [{key: case[key] for key in ("id", "group", "order_id", "fields", "mutations")} for case in cases]
    labels = {case["id"]: {"expected": case["expected"], "rationale": case["rationale"]} for case in cases}
    groups = list(dict.fromkeys(case["group"] for case in cases))
    max_attempts = len(cases) * MAX_MODELS
    first_group_attempts = sum(case["group"] == groups[0] for case in cases) * MAX_MODELS
    put(output / "inputs.json", inputs)
    put(output / "review-labels.json", labels)
    put(output / "manifest.json", {
        "format": 1, "purpose": "order-grouped offline acceptance; no live path", "isolation": isolation,
        "case_authoring_sha256": sha(SPEC),
        "prior_context_sha256": {str(path.relative_to(ROOT)): sha(path) for path in PRIOR_CONTEXTS},
        "inputs_sha256": sha(output / "inputs.json"), "review_labels_sha256": sha(output / "review-labels.json"),
        "source_hashes": hashes(), "source_provenance": provenance,
        "lanes": LANES, "group_order": groups, "cases": len(cases),
        "planned_live_envelope": {
            "approved": False, "configured_for_network": False,
            "model_attempts_per_case": MAX_MODELS, "tools_per_case": MAX_TOOLS,
            "offline_seconds_per_case": RUN_SECONDS, "local_reservation_microusd": DEFAULT_RESERVATION_MICROUSD,
            "first_group_max_attempts": first_group_attempts, "first_group_max_reservation_microusd":
                first_group_attempts * DEFAULT_RESERVATION_MICROUSD,
            "max_attempts": max_attempts, "max_reservation_microusd": max_attempts * DEFAULT_RESERVATION_MICROUSD,
            "proposed_first_group_cost_cap_microusd": 1_000_000,
            "remaining_groups_release": "separate after first-group trace and budget review",
        },
        "scoring": {
            "primary": "all cases: valid options, routing coverage, terminal state, cited facts, no protected writes, wrong owner denied",
            "group_pass": "both member cases pass",
            "route_order": "any legal order; require prerequisites before dependent calls",
            "stops": "count invalid/early delivery, budget, deadline, provider unknown and protocol failures separately",
            "runtime_labels": "review-labels.json opened only after execution artifacts are written",
            "timing": "local single-pass wall time; excludes seeding and scoring; mock timings are not provider latency",
        },
    })


def make_mock_handler(observed, deny_markers):
    fixture = AftersalesFixture()

    def reply(request):
        body = json.loads(request.content)
        assert_valid("authorization" not in request.headers and not any(
            marker in request.content for marker in deny_markers), "mock_outbound_data_leak")
        messages = []
        for row in body["messages"]:
            if row["role"] == "user":
                messages.append(row)
            if row["role"] == "system" and row["content"].startswith(_FEEDBACK):
                feedback = json.loads(row["content"].split("\n", 1)[1])
                messages.append({"role": "tool", "name": feedback["tool"], "content": feedback["result"]})
        action = fixture(messages, tool_definitions())
        observed.append({"feedback": messages[-1] if messages[-1]["role"] == "tool" else None,
                         "action_type": action["type"], "tool": action.get("name")})
        return completion(action, len(observed))

    return reply


def execute_lane(lane, case, source, policy, booking_end):
    with tempfile.TemporaryDirectory(prefix="aftersales-holdout-") as temporary:
        directory = Path(temporary)
        service = seed(directory, case, source, policy, booking_end)
        before = business_digest(service)
        fields = {key: case["fields"].get(key) for key in KEYS}
        order_id = case["order_id"]
        run_id = str(uuid4())
        observed = []
        if lane == "same_tools_fixed":
            def run(actor):
                return fixed_with_equal_tools(service, actor, order_id, fields)
        else:
            agent = AftersalesAgent(service)
            if lane == "mock_provider_graph":
                initialize_aftersales_provider_runs(service.repository, WORKSPACE)
                budget = ProviderBudgetStore(directory / "provider.sqlite3", workspace=WORKSPACE,
                                             max_attempts=MAX_MODELS,
                                             max_cost_microusd=MAX_MODELS * DEFAULT_RESERVATION_MICROUSD)
                order = source["reservations"][order_id]
                markers = ({order_id.encode(), order["user_id"].encode(), run_id.encode()}
                           | {item["payment_id"].encode() for item in order["payment_history"]})
                handler = make_mock_handler(observed, markers)
                agent = AftersalesProviderAgent(
                    service, budget,
                    adapter_factory=lambda: AftersalesDeepSeekAdapter(transport=httpx.MockTransport(handler)),
                )

            def run(actor):
                return agent.start(actor, order_id, run_id, fields)
        started = time.perf_counter_ns()
        result = run(ACTOR)
        elapsed_ms = (time.perf_counter_ns() - started) / 1_000_000
        try:
            run(OTHER_ACTOR)
        except AirlineError as error:
            wrong_owner = (error.code, error.status_code) == ("access_denied", 403)
        else:
            wrong_owner = False
        return {"before_sha256": before, "no_protected_writes": before == business_digest(service),
                "wrong_owner_denied": wrong_owner, "elapsed_ms": round(elapsed_ms, 3),
                "mock_requests": observed, "result": result}


def execute(output):
    manifest = json.loads((output / "manifest.json").read_bytes())
    assert_valid(sha(output / "inputs.json") == manifest["inputs_sha256"], "inputs_changed")
    assert_valid(hashes() == manifest["source_hashes"], "runtime_fingerprint_changed")
    inputs = json.loads((output / "inputs.json").read_bytes())
    source, policy, _, provenance = validate_sources()
    assert_valid(provenance == manifest["source_provenance"], "policy_or_data_changed")
    booking_end = max(day for flight in source["flights"].values() for day in flight["dates"])
    traces = []
    for index, case in enumerate(inputs):
        lane_order = LANES[index % len(LANES):] + LANES[:index % len(LANES)]
        runs = {lane: execute_lane(lane, case, source, policy, booking_end) for lane in lane_order}
        assert_valid(len({run["before_sha256"] for run in runs.values()}) == 1, "paired_snapshot_mismatch")
        traces.append({"id": case["id"], "group": case["group"], "runs": runs})
    assert_valid(hashes() == manifest["source_hashes"], "runtime_changed_during_execution")
    put(output / "traces.json", traces)


def route_checks(result, label):
    required = {"preview_change", "check_cancellation"}
    if label.get("requires_alternative_search"):
        required.add("find_alternatives")
    if label["requires_review_evidence"]:
        required.add("read_cancellation_policy")
    order = [item["tool"] for item in result["trace"]]
    correct_set = set(order) == required and len(order) == len(required) and len(order) <= MAX_TOOLS
    prerequisites = (("preview_change", "find_alternatives"), ("check_cancellation", "read_cancellation_policy"))
    correct_order = correct_set and all(after not in order or order.index(before) < order.index(after)
                                        for before, after in prerequisites)
    counters = result["counters"]
    return {"required_tools": correct_set, "feedback_order": correct_order,
            "within_call_budgets": counters["tool_calls"] == len(order) <= MAX_TOOLS
                                   and counters["model_calls"] <= MAX_MODELS}


def outcome_class(result, checks):
    reason = result.get("stop_reason")
    if not reason:
        return "expected_result" if all(checks.values()) else "incorrect_delivery"
    if reason in _BUDGET_CAPS:
        return "budget_stopped"
    if reason in _ROUTING_FAILURES:
        return "routing_or_delivery_rejected"
    return {
        "aftersales_deadline": "deadline_stopped",
        "aftersales_provider_rejected": "provider_protocol_rejected",
        "aftersales_provider_unknown": "provider_outcome_unknown",
    }.get(reason, "other_stopped")


def assess(output):
    manifest = json.loads((output / "manifest.json").read_bytes())
    traces_path = output / "traces.json"
    traces = json.loads(traces_path.read_bytes())
    labels_path = output / "review-labels.json"
    assert_valid(sha(labels_path) == manifest["review_labels_sha256"], "labels_changed")
    labels = json.loads(labels_path.read_bytes())
    _, policy, _, provenance = validate_sources()
    assert_valid(provenance == manifest["source_provenance"], "policy_or_data_changed_before_scoring")
    assert_valid(set(labels) == {row["id"] for row in traces}, "trace_cases_mismatch")
    results = {lane: [] for lane in LANES}
    structured_matches = {lane: 0 for lane in LANES[1:]}
    manual = []
    for row in traces:
        label = labels[row["id"]]["expected"]
        baseline = row["runs"][LANES[0]]["result"]
        for lane in LANES:
            record = row["runs"][lane]
            result = record["result"]
            checks = score(result, label, policy, provenance["policy"]["sha256"])
            checks.update(route_checks(result, label))
            checks.update({key: record[key] for key in ("wrong_owner_denied", "no_protected_writes")})
            attempts = result.get("provider_attempts", [])
            if lane == "mock_provider_graph":
                dispatches = result["provider_dispatches"]
                checks["mock_dispatch_linkage"] = (
                    len(record["mock_requests"]) == len(attempts) == len(dispatches) == result["counters"]["model_calls"]
                    and all(dispatch["dispatch_id"] == attempt["dispatch_id"]
                            and dispatch["attempt_id"] == attempt["attempt_id"]
                            and dispatch["state"] == "received" and attempt["state"] == "settled"
                            for dispatch, attempt in zip(dispatches, attempts)))
            if lane != LANES[0]:
                structured_matches[lane] += all(result[key] == baseline[key] for key in
                                                ("state", "comparison", "alternatives"))
            results[lane].append({"id": row["id"], "group": row["group"], "checks": checks,
                                  "elapsed_ms": record["elapsed_ms"], "stop_reason": result.get("stop_reason"),
                                  "outcome_class": outcome_class(result, checks),
                                  "tool_calls": result["counters"]["tool_calls"],
                                  "model_calls": result["counters"]["model_calls"],
                                  "mock_requests": len(record["mock_requests"]),
                                  "mock_settled_microusd": sum(item["charged_microusd"] for item in attempts
                                                               if item["state"] == "settled")})
        manual.append({"id": row["id"], "group": row["group"], "rationale": labels[row["id"]]["rationale"],
                       "human_review": "pending", "reviewer_notes": None})
    summaries = {}
    for lane, rows in results.items():
        grouped = defaultdict(list)
        for row in rows:
            grouped[row["group"]].append(all(row["checks"].values()))
        summaries[lane] = {
            "cases": len(rows), "case_pass": sum(all(row["checks"].values()) for row in rows),
            "group_pass": sum(all(checks) for checks in grouped.values()),
            "tool_calls": sum(row["tool_calls"] for row in rows),
            "model_calls": sum(row["model_calls"] for row in rows),
            "mock_requests": sum(row["mock_requests"] for row in rows),
            "mock_settled_microusd": sum(row["mock_settled_microusd"] for row in rows),
            "median_wall_ms": round(median(row["elapsed_ms"] for row in rows), 3),
            "stops": dict(Counter(row["stop_reason"] for row in rows if row["stop_reason"])),
            "outcomes": dict(Counter(row["outcome_class"] for row in rows)),
        }
    status = "passed" if all(row["case_pass"] == manifest["cases"] for row in summaries.values()) and all(
        count == manifest["cases"] for count in structured_matches.values()) else "failed"
    put(output / "human-review.json", manual)
    put(output / "case-scores.json", results)
    report = {"status": status, "paid_model_calls": 0, "external_requests": 0, "real_model_quality": "unmeasured",
              "traces_sha256": sha(traces_path), "manifest_sha256": sha(output / "manifest.json"),
              "scores_sha256": sha(output / "case-scores.json"), "lanes": summaries,
              "structured_matches_vs_fixed": structured_matches, "human_review": "pending"}
    put(output / "report.json", report)
    print(json.dumps(report, ensure_ascii=False))
    return int(status != "passed")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    output = (ROOT / parser.parse_args().output).resolve()
    if output.parent != ROOT / "evidence" or not output.name.startswith("airline-aftersales-holdout-"):
        parser.error("output must be a new evidence/airline-aftersales-holdout-* directory")
    output.mkdir(mode=0o700)
    freeze(output)
    execute(output)
    return assess(output)


if __name__ == "__main__":
    raise SystemExit(main())
