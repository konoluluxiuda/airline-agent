#!/usr/bin/env python3
"""Evaluate the revised aftersales instructions on two independent order snapshots."""

from argparse import ArgumentParser
import json
import os
from pathlib import Path
import sqlite3
import sys
from uuid import NAMESPACE_URL, uuid5

import httpx

import run_aftersales_holdout as holdout
import run_aftersales_live_batch as original
import run_aftersales_live_remaining as remaining
from support_workbench.airline import aftersales_protocol_v2 as protocol


CASES = Path(__file__).with_name("aftersales_protocol_v2_holdout.json").resolve()
LIVE_DIRECTORY = original.ROOT / "runtime/airline-aftersales-live-protocol-v2"
MOCK_DIRECTORY = original.ROOT / "evidence/airline-aftersales-protocol-v2-preflight-20261126"
G02_REPORT = remaining.LIVE_DIRECTORIES["G02"] / "report.json"
G02_REPORT_SHA = "ec5ebd1060478c65ed75a8763461da62814480fe5bc97ebe3c3ac764cbe262bb"


class OfflineAgent(original.AftersalesProviderAgent):
    adapter_type = protocol.AftersalesProtocolV2Adapter


class LiveAgent(original.LiveAgent):
    adapter_type = protocol.AftersalesLiveProtocolV2Adapter


def bound_sources():
    remaining.verified_g01()
    prior = original.read_private(G02_REPORT)
    original.require(original.digest(prior) == G02_REPORT_SHA, "g02_report_changed")
    _, source, policy, last_day, hashes = original.frozen()
    for path in (Path(__file__).resolve(), Path(protocol.__file__).resolve(),
                 Path(remaining.__file__).resolve(), CASES, holdout.DEVELOPMENT_CASES, *holdout.PRIOR_CONTEXTS):
        hashes[str(path.relative_to(original.ROOT))] = original.digest(path.read_bytes())
    return source, policy, last_day, hashes


def split_cases(raw, source):
    combined = json.loads(raw)
    holdout.validate_labels(combined)
    cases, labels = [], {}
    for label in combined:
        original.require(set(label) == holdout.CASE_FIELDS
                         and label["order_id"] in source["reservations"] and label["mutations"] == [],
                         "invalid_v2_case")
        case = {key: value for key, value in label.items() if key not in {"expected", "rationale"}}
        cases.append(case)
        labels[case["id"]] = {"expected": label["expected"], "rationale": label["rationale"]}
    original.require(len(cases) == len(labels) == 2 and cases[0]["order_id"] == cases[1]["order_id"],
                     "invalid_v2_case_pair")
    original.require({frozenset(original.KEYS).difference(case["fields"]) for case in cases}
                     == {frozenset({"target_date"}), frozenset({"reason"})}, "invalid_v2_missing_fields")
    prior = set(holdout.DEMO_ORDERS.values())
    for path in (holdout.DEVELOPMENT_CASES, original.FROZEN / "inputs.json"):
        prior.update(case["order_id"] for case in json.loads(path.read_bytes()))
    for path in holdout.PRIOR_CONTEXTS:
        prior.update(json.loads(row)["requested_reservation_id"] for row in path.read_text().splitlines() if row)
    orders = source["reservations"]
    order = orders[cases[0]["order_id"]]
    for prior_id in prior:
        other = orders[prior_id]
        original.require(order["user_id"] != other["user_id"]
                         and (order["origin"], order["destination"]) != (other["origin"], other["destination"]),
                         "v2_case_not_independent")
    return cases, labels


def validate_location(directory, mode):
    reserved = {original.LIVE_DIRECTORY, *remaining.LIVE_DIRECTORIES.values()}
    original.require(directory not in reserved and mode in {"live", "mock"}
                     and (directory == LIVE_DIRECTORY) == (mode == "live"), "invalid_v2_mode_or_path")


def plan(directory, mode, cases, labels_sha, hashes):
    snapshots = {f"case-{number:02d}": original.snapshot_digest(
        directory / f"case-{number:02d}/booking.sqlite3") for number in range(1, len(cases) + 1)}
    return {**original.plan(mode, cases, hashes, snapshots),
            "group": "protocol-v2", "protocol": protocol.PROTOCOL_ID, "g02_report_sha256": G02_REPORT_SHA,
            "inputs_sha256": original.digest(original.encoded(cases)),
            "labels_sha256": labels_sha}


def prepare(directory, mode):
    directory = original.directory_path(directory)
    validate_location(directory, mode)
    source, policy, last_day, hashes = bound_sources()
    raw = CASES.read_bytes()
    original.require(original.digest(raw) == hashes[str(CASES.relative_to(original.ROOT))], "v2_cases_changed")
    cases, labels = split_cases(raw, source)
    directory.mkdir(mode=0o700)
    for number, case in enumerate(cases, 1):
        state = directory / f"case-{number:02d}"
        state.mkdir(mode=0o700)
        service = original.seed(state, case, source, policy, last_day)
        original.initialize_aftersales_provider_runs(service.repository, original.WORKSPACE)
    original.ProviderBudgetStore(directory / "provider.sqlite3", **original.setup_budget())
    original.write_once(directory / "inputs.json", cases)
    original.write_once(directory / "labels.json", labels)
    original.write_once(directory / "plan.json", plan(directory, mode, cases,
                                                      original.digest(original.encoded(labels)), hashes))
    return preflight(directory)


def read_prepared(directory):
    original.require(not os.path.lexists(directory / "claim.json"), "batch_already_claimed")
    recorded, token = original.load_plan(directory)
    validate_location(directory, recorded["mode"])
    source, policy, last_day, hashes = bound_sources()
    raw = original.read_private(directory / "inputs.json")
    labels_sha = original.digest(original.read_private(directory / "labels.json"))
    original.require(original.digest(raw) == recorded["inputs_sha256"]
                     and labels_sha == recorded["labels_sha256"], "v2_plan_mismatch")
    cases = json.loads(raw)
    original.require(recorded == plan(directory, recorded["mode"], cases, labels_sha, hashes),
                     "v2_plan_mismatch")
    budget = original.ProviderBudgetStore.check(directory / "provider.sqlite3", **original.setup_budget())
    original.require(budget["attempts_reserved"] == 0, "batch_budget_already_used")
    return recorded, token, cases, source, policy, last_day, budget


def preflight(directory):
    recorded, token, _, _, _, _, budget = read_prepared(original.directory_path(directory))
    return {"status": "prepared", "approval": token, "mode": recorded["mode"],
            "protocol": recorded["protocol"], "caps": recorded["caps"], "case_ids": recorded["case_ids"],
            "provider_budget": budget}


def execute(directory, approval, *, key_reader=None):
    directory = original.directory_path(directory)
    recorded, token, cases, source, policy, last_day, _ = read_prepared(directory)
    live = recorded["mode"] == "live"
    original.require(approval == token and live == (key_reader is not None), "v2_approval_mismatch")
    key = key_reader() if live else None
    host = LiveAgent if live else OfflineAgent
    if live:
        protocol.AftersalesLiveProtocolV2Adapter(key)
    original.require(read_prepared(directory)[1] == token, "v2_plan_mismatch")
    original.write_once(directory / "claim.json", {"approval": token, "mode": recorded["mode"],
                                                   "claimed_at": original.now()})
    budget = original.ProviderBudgetStore(directory / "provider.sqlite3", **original.setup_budget())

    pending, stop = [], None
    for number, case in enumerate(cases, 1):
        name = f"case-{number:02d}"
        state = directory / name
        original.require(original.snapshot_digest(state / "booking.sqlite3") == recorded["case_databases_sha256"][name],
                         "v2_plan_mismatch")
        run_id = str(uuid5(NAMESPACE_URL, f"{token}:{case['id']}"))
        if live:
            adapter = protocol.AftersalesLiveProtocolV2Adapter(key)
        else:
            order = source["reservations"][case["order_id"]]
            markers = {case["order_id"].encode(), order["user_id"].encode(), run_id.encode()}
            markers.update(item["payment_id"].encode() for item in order["payment_history"])
            handler = original.make_mock_handler([], markers)
            adapter = protocol.AftersalesProtocolV2Adapter(transport=httpx.MockTransport(handler))
        original.write_once(directory / f"{name}-intent.json", {"id": case["id"], "run_id": run_id,
                                                              "started_at": original.now()})
        fixed, result, unchanged, elapsed = original.run_case(state, case, run_id, last_day, budget, adapter, host)
        row = {"id": case["id"], "run_id": run_id, "fixed": original.public_result(fixed),
               "candidate": original.public_result(result), "no_protected_writes": unchanged, "elapsed_ms": elapsed,
               "transport_entries": getattr(adapter, "transport_entries", None)}
        original.write_once(directory / f"{name}-result.json", row)
        pending.append((row, fixed, result))
        if not unchanged or result["state"] == "stopped":
            stop = result["stop_reason"] if unchanged else "protected_state_changed"
            break

    raw = original.read_private(directory / "labels.json")
    original.require(original.digest(raw) == recorded["labels_sha256"], "v2_labels_changed")
    labels = json.loads(raw)
    policy_sha = original.digest(policy.encode())
    results = []
    for row, fixed, result in pending:
        expected = labels[row["id"]]["expected"]
        results.append({**row, "fixed_checks": original.score(fixed, expected, policy, policy_sha),
                        "candidate_checks": original.score(result, expected, policy, policy_sha)
                                            | original.route_checks(result, expected),
                        "structured_match": all(fixed[field] == result[field] for field in
                                                ("state", "comparison", "alternatives"))})
    summary = budget.summary()
    entries = sum(row["transport_entries"] for row in results) if live else None
    success = len(results) == len(cases) and all(
        row["structured_match"] and row["no_protected_writes"]
        and all(row["fixed_checks"].values()) and all(row["candidate_checks"].values())
        for row in results)
    if live and not stop and (entries != summary["attempts_reserved"] or entries != summary["settled_attempts"]
                              or summary["unresolved_reserved_microusd"]):
        stop = "provider_accounting_mismatch"
    report = {"status": "stopped" if stop else "passed" if success else "failed", "stop_reason": stop,
              "approval": token, "mode": recorded["mode"], "protocol": recorded["protocol"],
              "model": recorded["model"], "results": results, "provider_budget": summary,
              "completed_at": original.now(), "human_review": "pending", "transport_entries": entries,
              "real_request_upper_bound": summary["attempts_reserved"] if live else 0}
    original.write_once(directory / "report.json", report)
    return report


def inspect(directory):
    directory = original.directory_path(directory)
    recorded, _ = original.load_plan(directory)
    validate_location(directory, recorded["mode"])
    original.require(recorded["protocol"] == protocol.PROTOCOL_ID, "v2_plan_mismatch")
    report = original.inspect(directory)
    original.require(report["mode"] == recorded["mode"], "v2_report_mismatch")
    if report["status"] in {"passed", "failed", "stopped"}:
        budget = original.ProviderBudgetStore.check(directory / "provider.sqlite3", **original.setup_budget())
        original.require(report["protocol"] == recorded["protocol"]
                         and report["provider_budget"] == budget, "v2_report_mismatch")
    return report


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "preflight", "run", "status"))
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--approve")
    args = parser.parse_args()
    if (args.command == "run") != (args.approve is not None):
        parser.error("run requires --approve")
    directory = original.directory_path(args.state or (LIVE_DIRECTORY if args.live else MOCK_DIRECTORY))
    mode = "live" if args.live else "mock"
    try:
        validate_location(directory, mode)
        if args.command == "prepare":
            result = prepare(directory, mode)
        elif args.command == "preflight":
            result = preflight(directory)
        elif args.command == "run":
            result = execute(directory, args.approve, key_reader=original.prompt_key if args.live else None)
        else:
            result = inspect(directory)
        print(json.dumps(result, ensure_ascii=False))
        return int(result["status"] in {"stopped", "failed"})
    except (OSError, ValueError, original.ProviderError, original.ProviderBudgetError, original.StorageError,
            original.AirlineError, sqlite3.Error, KeyError, TypeError, KeyboardInterrupt) as error:
        code = str(error) if type(error) is ValueError else type(error).__name__
        if not code.replace("_", "").isalnum() or len(code) > 96:
            code = type(error).__name__
        print(f"Batch stopped ({code}). Inspect local status.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
