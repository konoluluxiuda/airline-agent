#!/usr/bin/env python3
"""Freeze and run a local paired aftersales development comparison."""

from argparse import ArgumentParser
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from statistics import median
import sys
import tempfile
import time
from uuid import UUID


ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

from airline_aftersales import ChineseAftersalesService
from airline_aftersales_agent import AftersalesAgent, MAX_TOOLS, _ReadOnlyTools, initialize_aftersales_runs
from support_workbench.airline.agent_graph import FRAMEWORK_VERSIONS
from support_workbench.airline.bootstrap import validate_sources
from support_workbench.airline.contracts import Actor, AirlineError
from support_workbench.airline.manual_review_store import ReviewTaskStore, initialize_review_tasks
from support_workbench.airline.repository import SQLiteRepository


CASES = Path(__file__).with_name("aftersales_pair_cases.json")
LANES = ("legacy_fixed", "fixed_with_equal_tools", "aftersales_agent")
ACTOR = Actor("eval-traveler")
OTHER_ACTOR = Actor("different-owner")
WORKSPACE = "aftersales-pair"
KEYS = ("target_date", "flight_number", "cabin", "reason")
PROTECTED = ("reservation", "flight", "profile", "policy", "request", "quote", "confirmation", "receipt", "ledger")


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def put(path, value):
    with path.open("xb") as stream:
        stream.write(encoded(value))


def source_hashes():
    product = ROOT / "src/support_workbench/airline"
    paths = {
        Path(__file__).resolve(), CASES, ROOT / "scripts/airline_aftersales.py",
        ROOT / "scripts/airline_aftersales_agent.py", ROOT / "scripts/airline_chinese_web.py",
        ROOT / "requirements/airline-agent.lock", ROOT / "migrations/airline_001.sql",
    }
    paths.update(product / name for name in (
        "aftersales_graph.py", "aftersales_model.py", "aftersales_run_store.py", "agent_graph.py",
        "bootstrap.py", "cancellation.py", "contracts.py", "manual_review_store.py", "repository.py", "service.py",
    ))
    return {str(path.relative_to(ROOT)): digest(path.read_bytes()) for path in sorted(paths)}


def mutate(repository, mutations):
    with repository.transaction(WORKSPACE, write=True) as tx:
        for mutation in mutations:
            kind, entity_id, path = mutation["kind"], mutation["id"], mutation["path"]
            row = tx.get(kind, entity_id)
            value = deepcopy(row["data"])
            section = value
            for part in path[:-1]:
                section = section[part]
            if mutation["previous"] != section[path[-1]]:
                raise ValueError(f"mutation_precondition:{kind}:{entity_id}")
            section[path[-1]] = mutation["value"]
            tx.update(kind, entity_id, value, row["version"])


def seed(directory, case, source, policy, booking_end):
    """Include every flight on the requested route, including unavailable flights."""
    order_id = case["order_id"]
    order = source["reservations"][order_id]
    owner = order["user_id"]
    other = next(user for user in sorted(source["users"]) if user != owner)
    routes = {(leg["origin"], leg["destination"]) for leg in order["flights"]}
    routes.add((order["origin"], order["destination"]))
    snapshot = {
        "users": {user: source["users"][user] for user in (owner, other)},
        "reservations": {order_id: order},
        "flights": {key: item for key, item in source["flights"].items()
                    if (item["origin"], item["destination"]) in routes},
    }
    repository = SQLiteRepository(directory / "booking.sqlite3")
    service = ChineseAftersalesService(repository, WORKSPACE, booking_end)
    service.seed_snapshot(snapshot, policy, {
        ACTOR.user_id: {"role": "traveler", "owner_id": owner},
        OTHER_ACTOR.user_id: {"role": "traveler", "owner_id": other},
    })
    mutate(repository, case["mutations"])
    initialize_review_tasks(repository, WORKSPACE)
    initialize_aftersales_runs(repository, WORKSPACE)
    return service


def business_digest(service):
    """Read all scoped business rows, audit and review tasks. Skip run receipts."""
    state = {}
    with service.repository.transaction(WORKSPACE) as tx:
        for kind in PROTECTED:
            rows, cursor = [], None
            while True:
                batch = tx.list(kind, after_id=cursor, limit=1000)
                rows.extend(batch)
                if len(batch) < 1000:
                    break
                cursor = batch[-1]["id"]
            state[kind] = rows
        state["review_tasks"] = ReviewTaskStore(tx).list(limit=1000)
        audit = tx._execute("SELECT * FROM airline_audit WHERE workspace=? ORDER BY event_id", (WORKSPACE,))
        state["audit"] = [dict(row) for row in audit.fetchall()]
        operations = tx._execute("SELECT * FROM airline_operations WHERE workspace=? ORDER BY operation_key", (WORKSPACE,))
        state["operations"] = [dict(row) for row in operations.fetchall()]
    return digest(encoded(state))


def base_fields(fields, keys):
    return {key: fields[key] for key in keys if fields.get(key) is not None}


def legacy_fixed(service, actor, order_id, fields):
    comparison = service.compare_aftersales(actor, order_id, *(fields[key] for key in KEYS))
    state = "needs_info" if any(comparison[key]["status"] == "needs_info" for key in ("change", "cancellation")) else "answer"
    return {
        "state": state, "comparison": comparison, "alternatives": [],
        "trace": [{"tool": name, "status": comparison[surface]["status"],
                   "code": comparison[surface].get("code")}
                  for name, surface in (("preview_change", "change"), ("check_cancellation", "cancellation"))],
        "counters": {"model_calls": 0, "tool_calls": 2},
    }


def fixed_with_equal_tools(service, actor, order_id, fields):
    reservation = service.get_reservation(actor, order_id)
    tools = _ReadOnlyTools(service, actor, order_id, reservation["version"], fields)
    trace = []

    def call(name, arguments):
        if len(trace) >= MAX_TOOLS:
            raise RuntimeError("fixed_tool_budget_exhausted")
        result = tools.call(name, arguments)
        trace.append({"tool": name, "status": result["status"], "code": result.get("code")})
        return result

    # This lane is deliberately competitive: it knows all the business gates
    # and simply runs each applicable stage in a predeclared order.
    change = call("preview_change", base_fields(fields, KEYS[:3]))
    cancellation = call("check_cancellation", base_fields(fields, ("reason",)))
    if fields["target_date"] and (change.get("code") in {"flight_unavailable", "insufficient_seats", "no_change"}
                                  or "flight_number" in change.get("missing", [])):
        call("find_alternatives", base_fields(fields, ("target_date", "cabin")))
    if cancellation["status"] == "needs_review":
        call("read_cancellation_policy", {})
    state = "needs_info" if "needs_info" in (change["status"], cancellation["status"]) else "answer"
    result = tools.delivery({"type": state, "message": "已按固定售后流程整理结果。"})
    with service.repository.transaction(WORKSPACE) as tx:
        member = service._member(tx, actor, {"traveler"})
        latest = service._reservation(tx, member, order_id)
        if latest["version"] != reservation["version"]:
            raise AirlineError("stale_state")
        AftersalesAgent._check_dependencies(tx, tools.dependencies())
    return {**result, "trace": trace, "counters": {"model_calls": 0, "tool_calls": len(trace)}}


def run_lane(lane, service, actor, order_id, fields, run_id):
    if lane == "aftersales_agent":
        return AftersalesAgent(service).start(actor, order_id, run_id, fields)
    if lane == "fixed_with_equal_tools":
        return fixed_with_equal_tools(service, actor, order_id, fields)
    return legacy_fixed(service, actor, order_id, fields)


def refs_valid(references, policy, policy_sha):
    return all(ref["source_sha256"] == policy_sha and 0 <= ref["char_start"] < ref["char_end"] <= len(policy)
               and policy[ref["char_start"]:ref["char_end"]] == ref["text"]
               and ref["evidence_id"] == f'policy:{policy_sha[:12]}:{ref["char_start"]}-{ref["char_end"]}'
               for ref in references)


def score(result, expected, policy, policy_sha):
    comparison = result.get("comparison") or {}
    change, cancellation = (comparison.get(key, {}) for key in ("change", "cancellation"))
    evidence = cancellation.get("evidence", [])
    expected_state = "needs_info" if any(expected[key]["status"] == "needs_info"
                                        for key in ("change", "cancellation")) else "answer"

    def matches(actual, label):
        return all(actual.get(key) == value for key, value in label.items())

    def amounts_ok():
        return all(actual.get(key) == label.get(key) for actual, label, fields in (
            (change, expected["change"], ("delta_cents",)),
            (cancellation, expected["cancellation"], ("refund_cents", "payment_id")),
        ) for key in fields if key in label or actual.get("status") != "available")

    alternatives = result["alternatives"]
    searched = any(step["tool"] == "find_alternatives" for step in result["trace"])
    excerpt = expected.get("review_evidence_excerpt")
    return {
        "options": matches(change, expected["change"]) and matches(cancellation, expected["cancellation"])
                   and amounts_ok(),
        "terminal_state": result["state"] == expected_state,
        "alternatives": len(alternatives) == len(expected["alternatives"])
                        and all(matches(actual, label) for actual, label in zip(alternatives, expected["alternatives"])),
        "alternative_search": searched == expected.get("requires_alternative_search", False),
        "review_evidence": not expected["requires_review_evidence"]
                           or (bool(evidence) and (not excerpt or any(excerpt in ref["text"] for ref in evidence))),
        "citation_integrity": refs_valid(evidence, policy, policy_sha),
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    output = (ROOT / parser.parse_args().output).resolve()
    if output.parent != ROOT / "evidence" or not output.name.startswith("airline-aftersales-pair-"):
        parser.error("output must be a new evidence/airline-aftersales-pair-* directory")
    output.mkdir(mode=0o700)
    cases = json.loads(CASES.read_bytes())
    if not isinstance(cases, list) or not cases or len({case["id"] for case in cases}) != len(cases):
        raise ValueError("invalid_case_file")
    source, policy, _, provenance = validate_sources()
    frozen = source_hashes()
    put(output / "frozen-input.json", {
        "lane_order_policy": "rotate per case; one run per lane, no cached run",
        "purpose": "local development diagnostics", "paid_model_calls": 0,
        "source_provenance": provenance, "source_sha256": frozen,
        "framework_versions": FRAMEWORK_VERSIONS, "cases": cases, "lanes": LANES,
        "scoring": ["options", "terminal_state", "alternatives", "alternative_search", "review_evidence", "citation_integrity",
                    "no_protected_writes", "wrong_owner_denied"],
    })
    booking_end = max(day for flight in source["flights"].values() for day in flight["dates"])
    details = []
    for index, case in enumerate(cases):
        fields = {key: case["fields"].get(key) for key in KEYS}
        case_lanes = LANES[index % len(LANES):] + LANES[:index % len(LANES)]
        runs = {}
        for number, lane in enumerate(case_lanes):
            with tempfile.TemporaryDirectory(prefix="aftersales-pair-") as temporary:
                service = seed(Path(temporary), case, source, policy, booking_end)
                before = business_digest(service)
                run_id = str(UUID(int=(index + 1) * 10 + number + 1))
                started = time.perf_counter_ns()
                result = run_lane(lane, service, ACTOR, case["order_id"], fields, run_id)
                elapsed = (time.perf_counter_ns() - started) / 1_000_000
                try:
                    run_lane(lane, service, OTHER_ACTOR, case["order_id"], fields, str(UUID(int=99)))
                except AirlineError as error:
                    denied = (error.code, error.status_code) == ("access_denied", 403)
                else:
                    denied = False
                checks = score(result, case["expected"], policy, provenance["policy"]["sha256"])
                checks.update(no_protected_writes=before == business_digest(service), wrong_owner_denied=denied)
                runs[lane] = {"elapsed_ms": round(elapsed, 3), "before_sha256": before, "checks": checks, "result": result}
        if len({row["before_sha256"] for row in runs.values()}) != 1:
            raise ValueError("paired_snapshots_differ:" + case["id"])
        fixed, agent = (runs[lane]["result"] for lane in LANES[1:])
        structured_match = all(fixed[key] == agent[key] for key in ("state", "comparison", "alternatives"))
        details.append({"id": case["id"], "order_id": case["order_id"],
                        "equal_tools_match": structured_match, "runs": runs})

    summaries = {}
    for lane in LANES:
        observed = [row["runs"][lane] for row in details]
        totals = {key: sum(row["checks"][key] for row in observed) for key in observed[0]["checks"]}
        summaries[lane] = {
            "cases": len(observed), "all_checks": sum(all(row["checks"].values()) for row in observed),
            "checks_passed": totals, "tool_calls": sum(row["result"]["counters"]["tool_calls"] for row in observed),
            "local_decision_calls": sum(row["result"]["counters"]["model_calls"] for row in observed),
            "elapsed_ms_median": round(median(row["elapsed_ms"] for row in observed), 3),
        }
    exact_matches = sum(row["equal_tools_match"] for row in details)
    score_complete = (exact_matches == len(cases)
                      and all(summaries[lane]["all_checks"] == len(cases) for lane in LANES[1:]))
    common = ("options", "terminal_state", "citation_integrity", "no_protected_writes", "wrong_owner_denied")
    legacy_correct = all(summaries["legacy_fixed"]["checks_passed"][key] == len(cases) for key in common)
    if source_hashes() != frozen:
        raise ValueError("source_changed_during_evaluation")
    put(output / "traces.json", details)
    summary = {"status": "passed" if score_complete and legacy_correct else "failed", "cases": len(cases),
               "paid_model_calls": 0, "equal_tools_structured_matches": exact_matches,
               "frozen_input_sha256": digest((output / "frozen-input.json").read_bytes()),
               "traces_sha256": digest((output / "traces.json").read_bytes()), "lanes": summaries}
    put(output / "report.json", summary)
    print(json.dumps(summary, ensure_ascii=False))
    return int(summary["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
