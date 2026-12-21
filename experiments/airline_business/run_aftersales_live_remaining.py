#!/usr/bin/env python3
"""Prepare the remaining aftersales groups and run each at most once."""

from argparse import ArgumentParser
import json
import os
from pathlib import Path
import sqlite3
import sys
from uuid import NAMESPACE_URL, uuid5

import httpx

import run_aftersales_live_batch as g01


GROUPS = ("G02", "G03", "G04")
LIVE_DIRECTORIES = {group: g01.ROOT / f"runtime/airline-aftersales-live-{group.lower()}" for group in GROUPS}
G01_REPORT_SHA = "b6d19b5b1cffd18624dcd537b31d28355c7619d891a44f1f2ce6bbe330b3c1e0"
G01_PLAN_SHA = "80cdf1b47393ad54565f8b6bec30abfb6bd55e272c9ffe911c32ef7b5440ce02"


def frozen(group):
    _, source, policy, last_day, hashes = g01.frozen()
    manifest = json.loads((g01.FROZEN / "manifest.json").read_bytes())
    payload = (g01.FROZEN / "inputs.json").read_bytes()
    g01.require(g01.digest(payload) == manifest["inputs_sha256"], "frozen_payload_changed")
    cases = [case for case in json.loads(payload) if case["group"] == f"AFTERSALES-HOLDOUT-{group}"]
    first = 3 + 2 * GROUPS.index(group)
    expected = [f"AFTERSALES-HOLDOUT-{number:02d}" for number in (first, first + 1)]
    g01.require([case["id"] for case in cases] == expected
                and cases[0]["order_id"] == cases[1]["order_id"], "unexpected_group_cases")
    path = Path(__file__).resolve()
    hashes[str(path.relative_to(g01.ROOT))] = g01.digest(path.read_bytes())
    return cases, source, policy, last_day, hashes


def verified_g01():
    raw = g01.read_private(g01.LIVE_DIRECTORY / "report.json")
    g01.require(g01.digest(raw) == G01_REPORT_SHA, "g01_report_changed")
    report = g01.inspect(g01.LIVE_DIRECTORY)
    plan, approval = g01.load_plan(g01.LIVE_DIRECTORY)
    g01.require(report["mode"] == "live" and report["status"] == "passed" and approval == G01_PLAN_SHA,
                "prior_live_group_not_passed")
    g01.require(all(g01.digest((g01.ROOT / name).read_bytes()) == checksum
                    for name, checksum in plan["source_sha256"].items()), "g01_source_changed")


def verified_predecessor(group):
    verified_g01()
    index = GROUPS.index(group)
    if index == 0:
        return G01_REPORT_SHA
    previous = GROUPS[index - 1]
    directory = LIVE_DIRECTORIES[previous]
    try:
        recorded, approval = g01.load_plan(directory)
        raw = g01.read_private(directory / "report.json")
        report = json.loads(raw)
        claim = g01.optional_record(directory / "claim.json")
    except FileNotFoundError:
        raise ValueError("prior_live_group_not_passed") from None
    expected = [case["id"] for case in frozen(previous)[0]]
    budget = g01.ProviderBudgetStore.check(directory / "provider.sqlite3", **g01.setup_budget())
    g01.require(recorded["mode"] == report["mode"] == "live"
                and recorded["group"] == report["group"] == previous
                and report["status"] == "passed" and report["stop_reason"] is None
                and claim is not None and claim["approval"] == report["approval"] == approval
                and claim["mode"] == "live" and claim["prior_report_sha256"] == report["prior_report_sha256"]
                and report["prior_report_sha256"] == verified_predecessor(previous)
                and recorded["case_ids"] == expected
                and budget == report["provider_budget"]
                and budget["attempts_reserved"] == budget["settled_attempts"] == report["transport_entries"]
                and budget["unresolved_reserved_microusd"] == 0
                and [row["id"] for row in report["results"]] == expected
                and all(row["no_protected_writes"] and row["structured_match"]
                        and all(row["fixed_checks"].values()) and all(row["candidate_checks"].values())
                        for row in report["results"]), "prior_live_group_not_passed")
    return g01.digest(raw)


def mode_allowed(directory, group, mode):
    is_live_path = directory in {g01.LIVE_DIRECTORY, *LIVE_DIRECTORIES.values()}
    return (group in GROUPS and mode in {"live", "mock"}
            and (directory == LIVE_DIRECTORIES[group] if mode == "live" else not is_live_path))


def bound_plan(group, mode, cases, hashes, snapshots):
    return {**g01.plan(mode, cases, hashes, snapshots), "group": group, "g01_report_sha256": G01_REPORT_SHA}


def prepare(directory, *, group="G02", mode="mock"):
    directory = g01.directory_path(directory)
    g01.require(mode_allowed(directory, group, mode), "invalid_batch_mode_or_path")
    verified_g01()
    cases, source, policy, last_day, hashes = frozen(group)
    directory.mkdir(mode=0o700)
    snapshots = {}
    for number, case in enumerate(cases, 1):
        name = f"case-{number:02d}"
        state = directory / name
        state.mkdir(mode=0o700)
        service = g01.seed(state, case, source, policy, last_day)
        g01.initialize_aftersales_provider_runs(service.repository, g01.WORKSPACE)
        snapshots[name] = g01.snapshot_digest(service.repository.path)
    g01.ProviderBudgetStore(directory / "provider.sqlite3", **g01.setup_budget())
    g01.write_once(directory / "plan.json", bound_plan(group, mode, cases, hashes, snapshots))
    return preflight(directory)


def checked_plan(directory):
    g01.require(not os.path.lexists(directory / "claim.json"), "batch_already_claimed")
    recorded, approval = g01.load_plan(directory)
    group, mode = recorded.get("group"), recorded.get("mode")
    g01.require(mode_allowed(directory, group, mode), "invalid_batch_mode_or_path")
    verified_g01()
    cases, source, policy, last_day, hashes = frozen(group)
    snapshots = {f"case-{number:02d}": g01.snapshot_digest(directory / f"case-{number:02d}" / "booking.sqlite3")
                 for number in range(1, len(cases) + 1)}
    g01.require(recorded == bound_plan(group, mode, cases, hashes, snapshots), "batch_plan_mismatch")
    budget = g01.ProviderBudgetStore.check(directory / "provider.sqlite3", **g01.setup_budget())
    g01.require(budget["attempts_reserved"] == 0, "batch_budget_already_used")
    return recorded, approval, cases, source, policy, last_day, budget


def preflight(directory):
    directory = g01.directory_path(directory)
    recorded, approval, _, _, _, _, budget = checked_plan(directory)
    eligible = True
    if recorded["mode"] == "live":
        try:
            verified_predecessor(recorded["group"])
        except ValueError as error:
            if str(error) != "prior_live_group_not_passed":
                raise
            eligible = False
    return {"status": "prepared", "group": recorded["group"], "mode": recorded["mode"],
            "approval": approval, "case_ids": recorded["case_ids"], "caps": recorded["caps"],
            "predecessor_passed": eligible, "provider_budget": budget}


def execute(directory, *, approval, adapter_factory=None, key_reader=None):
    directory = g01.directory_path(directory)
    recorded, token, cases, source, policy, last_day, _ = checked_plan(directory)
    g01.require(approval == token, "batch_approval_mismatch")
    group, mode = recorded["group"], recorded["mode"]
    live = mode == "live"
    g01.require((live and key_reader is not None and adapter_factory is None)
                or (not live and key_reader is None), "invalid_batch_provider_configuration")
    predecessor = verified_predecessor(group) if live else None
    if live:
        key = key_reader()
        g01.AftersalesLiveDeepSeekAdapter(key)
        factory = lambda _case: g01.AftersalesLiveDeepSeekAdapter(key)
        host = g01.LiveAgent
    else:
        def mock_adapter(case):
            order = source["reservations"][case["order_id"]]
            markers = {case["order_id"].encode(), order["user_id"].encode()}
            markers.update(item["payment_id"].encode() for item in order["payment_history"])
            handler = g01.make_mock_handler([], markers)
            return g01.AftersalesDeepSeekAdapter(transport=httpx.MockTransport(handler))

        factory = adapter_factory or mock_adapter
        host = g01.AftersalesProviderAgent
    g01.require(checked_plan(directory)[1] == token, "batch_plan_mismatch")
    if live:
        g01.require(verified_predecessor(group) == predecessor, "prior_live_group_not_passed")
    try:
        g01.write_once(directory / "claim.json", {"approval": token, "group": group, "mode": mode,
                                                 "prior_report_sha256": predecessor, "claimed_at": g01.now()})
    except FileExistsError:
        raise ValueError("batch_already_claimed") from None
    budget = g01.ProviderBudgetStore(directory / "provider.sqlite3", **g01.setup_budget())
    pending, stop = [], None
    for number, case in enumerate(cases, 1):
        name = f"case-{number:02d}"
        state = directory / name
        uuid = str(uuid5(NAMESPACE_URL, f"{token}:{case['id']}"))
        g01.require(g01.snapshot_digest(state / "booking.sqlite3") == recorded["case_databases_sha256"][name],
                    "batch_plan_mismatch")
        g01.write_once(directory / f"{name}-intent.json", {"id": case["id"], "run_id": uuid, "started_at": g01.now()})
        adapter = factory(case)
        fixed, result, unchanged, elapsed = g01.run_case(state, case, uuid, last_day, budget, adapter, host)
        row = {"id": case["id"], "run_id": uuid, "fixed": g01.public_result(fixed),
               "candidate": g01.public_result(result), "no_protected_writes": unchanged, "elapsed_ms": elapsed,
               "provider_timings_ms": getattr(adapter, "attempt_timings_ms", []),
               "transport_entries": getattr(adapter, "transport_entries", None)}
        g01.write_once(directory / f"{name}-result.json", row)
        pending.append((row, fixed, result))
        if not unchanged or result["state"] == "stopped":
            stop = "protected_state_changed" if not unchanged else result["stop_reason"]
            break
    labels = g01.frozen(labels=True)
    policy_sha = g01.digest(policy.encode())
    results = []
    for row, fixed, result in pending:
        label = labels[row["id"]]["expected"]
        results.append({**row, "fixed_checks": g01.score(fixed, label, policy, policy_sha),
                        "candidate_checks": g01.score(result, label, policy, policy_sha)
                                            | g01.route_checks(result, label),
                        "structured_match": all(fixed[key] == result[key] for key in
                                                ("state", "comparison", "alternatives"))})
    success = len(results) == len(cases) and all(
        row["structured_match"] and all(row["fixed_checks"].values()) and all(row["candidate_checks"].values())
        for row in results)
    summary = budget.summary()
    transport_entries = sum(row["transport_entries"] or 0 for row in results) if live else None
    if live and success and not (
        transport_entries == summary["attempts_reserved"] == summary["settled_attempts"]
        and summary["unresolved_reserved_microusd"] == 0
    ):
        stop = "provider_accounting_mismatch"
    report = {"status": "stopped" if stop else "passed" if success else "failed", "group": group,
              "mode": mode, "stop_reason": stop, "approval": token, "prior_report_sha256": predecessor,
              "results": results, "provider_budget": summary, "completed_at": g01.now(), "human_review": "pending",
              "model": recorded["model"], "pricing_review": recorded["pricing_review"],
              "transport_entries": transport_entries,
              "real_request_upper_bound": summary["attempts_reserved"] if live else 0}
    g01.write_once(directory / "report.json", report)
    return report


def inspect(directory):
    directory = g01.directory_path(directory)
    recorded, _ = g01.load_plan(directory)
    g01.require(mode_allowed(directory, recorded.get("group"), recorded.get("mode")), "invalid_batch_mode_or_path")
    return {"group": recorded["group"], **g01.inspect(directory)}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "preflight", "run", "status"))
    parser.add_argument("--group", choices=GROUPS, required=True)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--mode", choices=("live", "mock"))
    parser.add_argument("--approve")
    args = parser.parse_args()
    if (args.command == "prepare") != (args.mode is not None) or (args.command == "run") != (args.approve is not None):
        parser.error("prepare requires --mode; run requires --approve")
    directory = args.state or LIVE_DIRECTORIES[args.group]
    try:
        if args.command == "prepare":
            result = prepare(directory, group=args.group, mode=args.mode)
        else:
            recorded, _ = g01.load_plan(g01.directory_path(directory))
            g01.require(recorded["group"] == args.group, "batch_group_mismatch")
            if args.command == "preflight":
                result = preflight(directory)
            elif args.command == "status":
                result = inspect(directory)
            else:
                key_reader = g01.prompt_key if recorded["mode"] == "live" else None
                result = execute(directory, approval=args.approve, key_reader=key_reader)
        print(json.dumps(result, ensure_ascii=False))
        return int(result["status"] in {"failed", "stopped"})
    except (OSError, ValueError, g01.ProviderError, g01.ProviderBudgetError, g01.StorageError,
            g01.AirlineError, sqlite3.Error, KeyError, TypeError, KeyboardInterrupt):
        print("Batch stopped. Inspect local status; do not rerun a claimed batch.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
