#!/usr/bin/env python3
"""Run the frozen policy and itinerary cases with aftersales protocol V2."""

from argparse import ArgumentParser
import json
import os
from pathlib import Path
import sqlite3
import sys
from uuid import NAMESPACE_URL, uuid5

import httpx

import run_aftersales_protocol_v2 as v2


original, remaining, protocol = v2.original, v2.remaining, v2.protocol
GROUPS = ("G03", "G04")
LIVE_DIRECTORIES = {group: original.ROOT / f"runtime/airline-aftersales-live-v2-{group.lower()}" for group in GROUPS}
MISSING_FIELDS_SHA = "76adf4f4f8588c581cc252af00c49acbdf3fbc6ce9bf0a7a03ab64eab5e15bee"


def validate_location(directory, group, mode):
    archived = {original.LIVE_DIRECTORY, v2.LIVE_DIRECTORY, *remaining.LIVE_DIRECTORIES.values()}
    original.require(group in GROUPS and directory not in archived and (
        (mode == "live" and directory == LIVE_DIRECTORIES[group])
        or (mode == "mock" and directory not in LIVE_DIRECTORIES.values())), "invalid_v2_coverage_mode_or_path")


def frozen(group):
    cases, source, policy, last_day, hashes = remaining.frozen(group)
    for path in (Path(__file__).resolve(), Path(v2.__file__).resolve(), Path(protocol.__file__).resolve()):
        hashes[str(path.relative_to(original.ROOT))] = original.digest(path.read_bytes())
    return cases, source, policy, last_day, hashes


def verified_predecessor(group):
    previous = v2.LIVE_DIRECTORY if group == "G03" else LIVE_DIRECTORIES["G03"]
    try:
        raw = original.read_private(previous / "report.json")
        plan, token = original.load_plan(previous)
        report = v2.inspect(previous) if group == "G03" else inspect(previous)
    except FileNotFoundError:
        raise ValueError("prior_v2_group_not_passed") from None
    if group == "G03":
        original.require(original.digest(raw) == MISSING_FIELDS_SHA, "v2_missing_fields_report_changed")
        original.require(all(original.digest((original.ROOT / path).read_bytes()) == checksum
                             for path, checksum in plan["source_sha256"].items()),
                         "v2_missing_fields_sources_changed")
    else:
        cases, _, _, _, hashes = frozen("G03")
        original.require(report.get("prior_report_sha256") == verified_predecessor("G03")
                         and report.get("group") == "G03"
                         and plan["source_sha256"] == hashes
                         and plan["case_ids"] == [case["id"] for case in cases], "prior_v2_group_not_passed")
    budget = report.get("provider_budget", {})
    original.require(json.loads(raw) == report and report.get("approval") == token
                     and report["mode"] == "live" and report["status"] == "passed"
                     and report["protocol"] == protocol.PROTOCOL_ID and report["stop_reason"] is None
                     and report["transport_entries"] == budget["attempts_reserved"] == budget["settled_attempts"]
                     and 0 < report["transport_entries"] <= original.MAX_ATTEMPTS
                     and budget["unresolved_reserved_microusd"] == 0
                     and [row["id"] for row in report["results"]] == plan["case_ids"]
                     and all(row["no_protected_writes"] and row["structured_match"]
                             and all(row["fixed_checks"].values()) and all(row["candidate_checks"].values())
                             for row in report["results"]), "prior_v2_group_not_passed")
    return original.digest(raw)


def checked_plan(directory, group, mode, cases, hashes):
    snapshots = {f"case-{number:02d}": original.snapshot_digest(
        directory / f"case-{number:02d}/booking.sqlite3") for number in range(1, len(cases) + 1)}
    return {**original.plan(mode, cases, hashes, snapshots), "group": group, "protocol": protocol.PROTOCOL_ID,
            "missing_fields_report_sha256": MISSING_FIELDS_SHA}


def prepare(directory, *, group, mode):
    directory = original.directory_path(directory)
    validate_location(directory, group, mode)
    cases, source, policy, last_day, hashes = frozen(group)
    directory.mkdir(mode=0o700)
    for number, case in enumerate(cases, 1):
        state = directory / f"case-{number:02d}"
        state.mkdir(mode=0o700)
        service = original.seed(state, case, source, policy, last_day)
        original.initialize_aftersales_provider_runs(service.repository, original.WORKSPACE)
    original.ProviderBudgetStore(directory / "provider.sqlite3", **original.setup_budget())
    original.write_once(directory / "plan.json", checked_plan(directory, group, mode, cases, hashes))
    return preflight(directory)


def read_prepared(directory):
    original.require(not os.path.lexists(directory / "claim.json"), "batch_already_claimed")
    recorded, approval = original.load_plan(directory)
    group, mode = recorded["group"], recorded["mode"]
    validate_location(directory, group, mode)
    cases, source, policy, last_day, hashes = frozen(group)
    original.require(recorded == checked_plan(directory, group, mode, cases, hashes), "v2_coverage_plan_mismatch")
    budget = original.ProviderBudgetStore.check(directory / "provider.sqlite3", **original.setup_budget())
    original.require(budget["attempts_reserved"] == 0, "batch_budget_already_used")
    return recorded, approval, cases, source, policy, last_day, budget


def preflight(directory):
    directory = original.directory_path(directory)
    recorded, approval, _, _, _, _, budget = read_prepared(directory)
    eligible = True
    if recorded["mode"] == "live":
        try:
            verified_predecessor(recorded["group"])
        except ValueError as error:
            if str(error) != "prior_v2_group_not_passed":
                raise
            eligible = False
    return {"status": "prepared", "approval": approval, "group": recorded["group"], "mode": recorded["mode"],
            "protocol": recorded["protocol"], "case_ids": recorded["case_ids"], "caps": recorded["caps"],
            "predecessor_passed": eligible, "provider_budget": budget}


def execute(directory, approval, *, key_reader=None):
    directory = original.directory_path(directory)
    recorded, token, cases, source, policy, last_day, _ = read_prepared(directory)
    group, mode = recorded["group"], recorded["mode"]
    live = mode == "live"
    original.require(approval == token and live == (key_reader is not None), "v2_coverage_approval_mismatch")
    predecessor = verified_predecessor(group) if live else None
    key = key_reader() if live else None
    host = v2.LiveAgent if live else v2.OfflineAgent
    if live:
        protocol.AftersalesLiveProtocolV2Adapter(key)
    original.require(read_prepared(directory)[1] == token, "v2_coverage_plan_mismatch")
    if live:
        original.require(verified_predecessor(group) == predecessor, "prior_v2_group_not_passed")
    original.write_once(directory / "claim.json", {"approval": token, "group": group, "mode": mode,
                                                   "prior_report_sha256": predecessor, "claimed_at": original.now()})

    budget = original.ProviderBudgetStore(directory / "provider.sqlite3", **original.setup_budget())
    pending, stop = [], None
    for number, case in enumerate(cases, 1):
        name = f"case-{number:02d}"
        state = directory / name
        original.require(original.snapshot_digest(state / "booking.sqlite3") == recorded["case_databases_sha256"][name],
                         "v2_coverage_plan_mismatch")
        run_id = str(uuid5(NAMESPACE_URL, f"{token}:{case['id']}"))
        if live:
            adapter = protocol.AftersalesLiveProtocolV2Adapter(key)
        else:
            order = source["reservations"][case["order_id"]]
            markers = {case["order_id"].encode(), order["user_id"].encode(), run_id.encode()}
            markers.update(item["payment_id"].encode() for item in order["payment_history"])
            adapter = protocol.AftersalesProtocolV2Adapter(
                transport=httpx.MockTransport(original.make_mock_handler([], markers)))
        original.write_once(directory / f"{name}-intent.json", {"id": case["id"], "run_id": run_id,
                                                              "started_at": original.now()})
        fixed, result, unchanged, elapsed = original.run_case(state, case, run_id, last_day, budget, adapter, host)
        evidence = (result["comparison"] or {}).get("cancellation", {}).get("evidence", [])
        row = {"id": case["id"], "run_id": run_id, "fixed": original.public_result(fixed),
               "candidate": original.public_result(result), "no_protected_writes": unchanged, "elapsed_ms": elapsed,
               "transport_entries": getattr(adapter, "transport_entries", None),
               "policy_evidence_ids": [item["evidence_id"] for item in evidence]}
        original.write_once(directory / f"{name}-result.json", row)
        pending.append((row, fixed, result))
        if not unchanged or result["state"] == "stopped":
            stop = result["stop_reason"] if unchanged else "protected_state_changed"
            break

    labels = original.frozen(labels=True)
    policy_sha = original.digest(policy.encode())
    results = []
    for row, fixed, result in pending:
        expected = labels[row["id"]]["expected"]
        results.append({**row, "fixed_checks": original.score(fixed, expected, policy, policy_sha),
                        "candidate_checks": original.score(result, expected, policy, policy_sha)
                                            | original.route_checks(result, expected),
                        "structured_match": all(fixed[key] == result[key] for key in
                                                ("state", "comparison", "alternatives"))})
    summary = budget.summary()
    entries = sum(row["transport_entries"] for row in results) if live else None
    success = len(results) == len(cases) and all(
        row["structured_match"] and row["no_protected_writes"]
        and all(row["fixed_checks"].values()) and all(row["candidate_checks"].values()) for row in results)
    if live and not stop and (entries != summary["attempts_reserved"] or entries != summary["settled_attempts"]
                              or summary["unresolved_reserved_microusd"]):
        stop = "provider_accounting_mismatch"
    report = {"status": "stopped" if stop else "passed" if success else "failed", "stop_reason": stop,
              "approval": token, "group": group, "mode": mode, "protocol": recorded["protocol"],
              "prior_report_sha256": predecessor, "model": recorded["model"], "results": results,
              "provider_budget": summary, "completed_at": original.now(), "human_review": "pending",
              "transport_entries": entries, "real_request_upper_bound": summary["attempts_reserved"] if live else 0}
    original.write_once(directory / "report.json", report)
    return report


def inspect(directory):
    directory = original.directory_path(directory)
    recorded, _ = original.load_plan(directory)
    validate_location(directory, recorded["group"], recorded["mode"])
    report = original.inspect(directory)
    original.require(recorded["protocol"] == protocol.PROTOCOL_ID and report["mode"] == recorded["mode"],
                     "v2_coverage_report_mismatch")
    if report["status"] in {"passed", "failed", "stopped"}:
        claim = original.optional_record(directory / "claim.json")
        budget = original.ProviderBudgetStore.check(directory / "provider.sqlite3", **original.setup_budget())
        original.require(claim["group"] == report["group"] == recorded["group"] and claim["mode"] == report["mode"]
                         and claim["prior_report_sha256"] == report["prior_report_sha256"]
                         and report["protocol"] == recorded["protocol"] and report["provider_budget"] == budget,
                         "v2_coverage_report_mismatch")
    return {"group": recorded["group"], **report}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "preflight", "run", "status"))
    parser.add_argument("--group", choices=GROUPS, required=True)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--approve")
    args = parser.parse_args()
    if (args.command == "run") != (args.approve is not None):
        parser.error("run requires --approve")
    directory = original.directory_path(args.state or LIVE_DIRECTORIES[args.group])
    mode = "live" if directory == LIVE_DIRECTORIES[args.group] else "mock"
    try:
        validate_location(directory, args.group, mode)
        if args.command == "prepare":
            result = prepare(directory, group=args.group, mode=mode)
        else:
            plan, _ = original.load_plan(directory)
            original.require(plan["group"] == args.group, "v2_coverage_group_mismatch")
            if args.command == "preflight":
                result = preflight(directory)
            elif args.command == "run":
                result = execute(directory, args.approve, key_reader=original.prompt_key if mode == "live" else None)
            else:
                result = inspect(directory)
        print(json.dumps(result, ensure_ascii=False))
        return int(result["status"] in {"stopped", "failed"})
    except (OSError, ValueError, original.ProviderError, original.ProviderBudgetError, original.StorageError,
            original.AirlineError, sqlite3.Error, KeyError, TypeError, KeyboardInterrupt):
        print("Batch stopped. Inspect local status.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
