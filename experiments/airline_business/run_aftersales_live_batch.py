#!/usr/bin/env python3
"""Prepare, claim and inspect one bounded G01 aftersales comparison."""

from argparse import ArgumentParser
from contextlib import closing
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import time
from uuid import NAMESPACE_URL, uuid4, uuid5
import warnings

import httpx

from run_aftersales_pair import (
    ACTOR, KEYS, ROOT, WORKSPACE, business_digest, digest, encoded, fixed_with_equal_tools, score, seed,
)
from run_aftersales_holdout import hashes, make_mock_handler, route_checks
from airline_aftersales import ChineseAftersalesService
from airline_aftersales_agent import MAX_MODELS
from airline_aftersales_provider_host import AftersalesProviderAgent, initialize_aftersales_provider_runs
from support_workbench.airline.aftersales_live_provider import AftersalesLiveDeepSeekAdapter
from support_workbench.airline.aftersales_provider import AftersalesDeepSeekAdapter
from support_workbench.airline.bootstrap import validate_sources
from support_workbench.airline.deepseek_provider import MODEL, ProviderError
from support_workbench.airline.contracts import AirlineError
from support_workbench.airline.provider_store import (
    DEFAULT_MAX_OUTPUT_TOKENS, DEFAULT_RESERVATION_MICROUSD, PRICING, ProviderBudgetError, ProviderBudgetStore,
)
from support_workbench.airline.repository import SQLiteRepository, StorageError


FROZEN = ROOT / "evidence/airline-aftersales-holdout-20261126-final"
LIVE_DIRECTORY = ROOT / "runtime/airline-aftersales-live-g01"
FROZEN_MANIFEST_SHA = "3b5facd81467103c384790de794b06687efad2f7ca0b8288452030bb8c2f9481"
FROZEN_REPORT_SHA = "86874b6517f12108c51cc0a09d852462e20a477904be08a18b222a9e13346eaf"
MAX_ATTEMPTS, MAX_COST = 10, 1_000_000
_GROUP = "AFTERSALES-HOLDOUT-G01"
_BOUNDARY_UPDATES = {"scripts/airline_aftersales_agent.py", "scripts/airline_aftersales_provider_host.py"}
# The receipt review route and quote display metadata have an exact compatible
# revision. New plans still bind all current source bytes.
_RECEIPT_REVIEW_COMPATIBILITY = {
    "scripts/airline_chinese_web.py": (
        "1ed77f91f4c96cb5a27298961913dd851b2a8cb4c9069e3d91a172504298a577",
        "ec5e64890f07f56e3b49407ad46bf768c51695d3e13d42360246f15adb304682",
    ),
    "src/support_workbench/airline/cancellation.py": (
        "c49fabf5917a3814170a6416338a6d827c3a0da2b36beb1e3bb710a74e52fd98",
        "12dc29ac67b8e23d6848964515882561be559599705683ed3a48f4d22f5d337c",
    ),
}
# The case list adds a read-only HTTP route and capability; it does not change
# the model, tools, write paths, or scoring used by the frozen business cases.
_CHINESE_WEB_COMPATIBLE_HASHES = {
    "f964288b1373a9db28996940182a7c4eb77fb4fcb83cac0673e6d41293514e09",
    "c72d5dbe4d7717746de4fa90425eb74f9c357d83bd59b2764c3d9af4c8f99fc7",
}
_PRICING_REVIEW = {"checked_on": "2026-11-26", "published_model_version": "DeepSeek-V4.1-Flash-1017",
                   "source": "https://api-docs.deepseek.com/quick_start/pricing/"}


class LiveAgent(AftersalesProviderAgent):
    provider_mode = "deepseek_live"
    adapter_type = AftersalesLiveDeepSeekAdapter
    run_seconds, provider_step_seconds = 60, 12.0


def require(condition, code):
    if not condition:
        raise ValueError(code)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def directory_path(path):
    path = Path(path).absolute()
    require(path.resolve() == path, "private_batch_path_required")
    return path


def write_once(path, data):
    """Publish complete durable JSON without replacing an existing record."""
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(encoded(data))
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path, follow_symlinks=False)
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        temporary.unlink(missing_ok=True)


def read_private(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink in {1, 2}
                and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 4_000_000,
                "private_batch_record_required")
        return stream.read()


def optional_record(path):
    try:
        return json.loads(read_private(path))
    except FileNotFoundError:
        return None


# Legacy comparison replayed on all eight frozen cases after extracting the
# shared fare calculation and making the graph's tool set configurable.
# Each tuple is one complete, locally replayed web/fare configuration.
# The later configuration adds read-only transfer options and traveler evidence.
_DISCOVERY_CONFIGS = {
    ("4581b94f785eac8580cf0b7ee261fecf29bc70d76b91ceb02f52abb54ae0bd55",
     "898357032a9ec78ec632ba291f8ec6343b4f264292c213e155f4c368832cc840", None),
    ("a62fb618f2e959c6b0b72dbe81e6f0ed733edb0b422fc50167c7afaa0f452e31",
     "e809143370eeae5496ae9eb3afefa7e5133cc41f25fae741ccd6d099d7f25236",
     "d9340358e396e0ffaf30d2c1eb5852fabfd775f0ea377fe1ff0fa7406955b598"),
}
_LEGACY_GRAPH = ("e81139033e12c57ac6fc522e1b7a3f0141a3e7193c205375d861b7b10de87947",
                 "8bf4e51308ef3ccc726b150fdce5809de67a7a2edbce5b70d077bf7d276783b3")


def bound_sources():
    bound = hashes()
    product = ROOT / "src/support_workbench/airline"
    for path in (Path(__file__).resolve(), product / "aftersales_live_provider.py", product / "manual_review.py", product / "flight_options.py", product / "connection_options.py"):
        bound[str(path.relative_to(ROOT))] = digest(path.read_bytes())
    return bound


def frozen(*, labels=False):
    manifest_raw, report_raw = ((FROZEN / name).read_bytes() for name in ("manifest.json", "report.json"))
    require(digest(manifest_raw) == FROZEN_MANIFEST_SHA and digest(report_raw) == FROZEN_REPORT_SHA,
            "frozen_holdout_changed")
    manifest, report = json.loads(manifest_raw), json.loads(report_raw)
    require(report["status"] == "passed" and report["manifest_sha256"] == FROZEN_MANIFEST_SHA,
            "frozen_holdout_not_passed")
    name = "review-labels.json" if labels else "inputs.json"
    payload = (FROZEN / name).read_bytes()
    require(digest(payload) == manifest["review_labels_sha256" if labels else "inputs_sha256"], "frozen_payload_changed")
    if labels:
        return json.loads(payload)
    current = bound_sources()
    require(all(path in _BOUNDARY_UPDATES or current.get(path) == expected
                or (expected, current.get(path)) == _RECEIPT_REVIEW_COMPATIBILITY.get(path)
                or (path == "src/support_workbench/airline/aftersales_graph.py"
                    and (expected, current.get(path)) == _LEGACY_GRAPH)
                or (path == "scripts/airline_chinese_web.py"
                    and expected == _RECEIPT_REVIEW_COMPATIBILITY[path][0]
                    and (current.get(path), current.get("src/support_workbench/airline/flight_options.py"),
                         current.get("src/support_workbench/airline/connection_options.py")) in _DISCOVERY_CONFIGS)
                or (path == "scripts/airline_chinese_web.py"
                    and expected == _RECEIPT_REVIEW_COMPATIBILITY[path][0]
                    and current.get(path) in _CHINESE_WEB_COMPATIBLE_HASHES)
                for path, expected in manifest["source_hashes"].items()), "frozen_business_contract_changed")
    cases = [case for case in json.loads(payload) if case["group"] == _GROUP]
    require([case["id"] for case in cases] == ["AFTERSALES-HOLDOUT-01", "AFTERSALES-HOLDOUT-02"]
            and cases[0]["order_id"] == cases[1]["order_id"] and cases[0]["fields"] == cases[1]["fields"]
            and len(cases) * MAX_MODELS == MAX_ATTEMPTS, "unexpected_g01_cases")
    source, policy, _, provenance = validate_sources()
    require(provenance == manifest["source_provenance"], "frozen_data_changed")
    last_day = max(day for flight in source["flights"].values() for day in flight["dates"])
    return cases, source, policy, last_day, current


def setup_budget():
    return {"workspace": WORKSPACE, "max_attempts": MAX_ATTEMPTS, "max_cost_microusd": MAX_COST}


def snapshot_digest(path):
    require(path.resolve() == path
            and not any(os.path.lexists(path.with_name(path.name + suffix)) for suffix in ("-wal", "-journal")),
            "case_database_not_idle")
    return digest(read_private(path))


def open_service(path, last_day):
    repository = SQLiteRepository(path)
    repository.initialize()
    return ChineseAftersalesService(repository, WORKSPACE, last_day)


def plan(mode, cases, source_hashes, snapshots):
    return {"format": 1, "group": _GROUP, "mode": mode, "model": MODEL, "case_ids": [case["id"] for case in cases],
            "frozen_manifest_sha256": FROZEN_MANIFEST_SHA, "frozen_report_sha256": FROZEN_REPORT_SHA,
            "source_sha256": source_hashes, "case_databases_sha256": snapshots,
            "caps": {"attempts": MAX_ATTEMPTS, "cost_estimate_microusd": MAX_COST,
                     "reservation_microusd": DEFAULT_RESERVATION_MICROUSD, "max_output_tokens": DEFAULT_MAX_OUTPUT_TOKENS},
            "provider_pricing_assumptions": PRICING,
            "pricing_review": _PRICING_REVIEW,
            "timeouts": {"run_seconds": LiveAgent.run_seconds, "step_seconds": LiveAgent.provider_step_seconds}
            if mode == "live" else {"run_seconds": AftersalesProviderAgent.run_seconds,
                                     "step_seconds": AftersalesProviderAgent.provider_step_seconds}}


def prepare(directory, *, mode="mock"):
    directory = directory_path(directory)
    require(mode in {"live", "mock"} and (mode == "live") == (directory == LIVE_DIRECTORY),
            "invalid_batch_mode_or_path")
    cases, source, policy, last_day, sources = frozen()
    directory.mkdir(mode=0o700)
    snapshots = {}
    for number, case in enumerate(cases, 1):
        name = f"case-{number:02d}"
        state = directory / name
        state.mkdir(mode=0o700)
        service = seed(state, case, source, policy, last_day)
        initialize_aftersales_provider_runs(service.repository, WORKSPACE)
        snapshots[name] = snapshot_digest(service.repository.path)
    ProviderBudgetStore(directory / "provider.sqlite3", **setup_budget())
    write_once(directory / "plan.json", plan(mode, cases, sources, snapshots))
    return preflight(directory)


def load_plan(directory):
    info = directory.stat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o700, "private_batch_directory_required")
    raw = read_private(directory / "plan.json")
    return json.loads(raw), digest(raw)


def checked_plan(directory):
    recorded, approval = load_plan(directory)
    require(recorded["mode"] in {"live", "mock"}
            and (recorded["mode"] == "live") == (directory == LIVE_DIRECTORY), "invalid_batch_mode_or_path")
    cases, source, policy, last_day, sources = frozen()
    snapshots = {}
    for number in range(1, len(cases) + 1):
        name = f"case-{number:02d}"
        path = directory / name / "booking.sqlite3"
        snapshots[name] = snapshot_digest(path)
    require(recorded == plan(recorded["mode"], cases, sources, snapshots), "batch_plan_mismatch")
    budget = ProviderBudgetStore.check(directory / "provider.sqlite3", **setup_budget())
    require(budget["attempts_reserved"] == 0, "batch_budget_already_used")
    return recorded, approval, cases, source, policy, last_day, budget


def preflight(directory):
    directory = directory_path(directory)
    require(not os.path.lexists(directory / "claim.json"), "batch_already_claimed")
    recorded, approval, _, _, _, _, budget = checked_plan(directory)
    return {"status": "prepared", "approval": approval, "mode": recorded["mode"], "case_ids": recorded["case_ids"],
            "caps": recorded["caps"], "provider_budget": budget}


def public_result(result):
    comparison = result.get("comparison")
    options = ({key: {field: value for field, value in comparison[key].items() if field in
                     {"status", "code", "missing", "delta_cents", "refund_cents", "available_seats"}}
                for key in ("change", "cancellation")} if comparison else None)
    return {"state": result["state"], "stop_reason": result.get("stop_reason"), "options": options,
            "alternatives": result["alternatives"], "trace": result["trace"], "counters": result["counters"],
            "provider_attempts": result.get("provider_attempts", []), "provider_dispatches": result.get("provider_dispatches", [])}


def run_case(directory, case, run_id, last_day, budget, adapter, host_type):
    fields = {name: case["fields"].get(name) for name in KEYS}
    service = open_service(directory / "booking.sqlite3", last_day)
    order_id = case["order_id"]
    before = business_digest(service)
    fixed = fixed_with_equal_tools(service, ACTOR, order_id, fields)
    host = host_type(service, budget, adapter_factory=lambda: adapter)
    started = time.perf_counter_ns()
    result = host.start(ACTOR, order_id, run_id, fields)
    elapsed = round((time.perf_counter_ns() - started) / 1_000_000, 3)
    unchanged = business_digest(service) == before
    return fixed, result, unchanged, elapsed


def execute(directory, *, approval, adapter_factory=None, key_reader=None):
    directory = directory_path(directory)
    require(not os.path.lexists(directory / "claim.json"), "batch_already_claimed")
    recorded, token, cases, source, policy, last_day, _ = checked_plan(directory)
    require(approval == token, "batch_approval_mismatch")
    mode = recorded["mode"]
    require((mode == "live" and key_reader is not None and adapter_factory is None)
            or (mode == "mock" and key_reader is None), "invalid_batch_provider_configuration")
    if mode == "live":
        key = key_reader()
        AftersalesLiveDeepSeekAdapter(key)  # Validate before claiming, without sending.
        host_type = LiveAgent
    else:
        host_type = AftersalesProviderAgent
    require(checked_plan(directory)[1] == token, "batch_plan_mismatch")
    try:
        write_once(directory / "claim.json", {"approval": token, "mode": mode, "claimed_at": now()})
    except FileExistsError:
        raise ValueError("batch_already_claimed") from None
    budget = ProviderBudgetStore(directory / "provider.sqlite3", **setup_budget())
    pending, stop_reason = [], None
    for number, case in enumerate(cases, 1):
        name = f"case-{number:02d}"
        run_id = str(uuid5(NAMESPACE_URL, f"{token}:{case['id']}"))
        state = directory / name
        database = state / "booking.sqlite3"
        require(snapshot_digest(database) == recorded["case_databases_sha256"][name], "batch_plan_mismatch")
        write_once(directory / f"{name}-intent.json", {"id": case["id"], "run_id": run_id, "started_at": now()})
        if mode == "live":
            adapter = AftersalesLiveDeepSeekAdapter(key)
        elif adapter_factory is not None:
            adapter = adapter_factory(case)
        else:
            order = source["reservations"][case["order_id"]]
            markers = {case["order_id"].encode(), order["user_id"].encode(), run_id.encode()}
            markers.update(item["payment_id"].encode() for item in order["payment_history"])
            adapter = AftersalesDeepSeekAdapter(transport=httpx.MockTransport(make_mock_handler([], markers)))
        fixed, result, unchanged, elapsed = run_case(state, case, run_id, last_day, budget, adapter, host_type)
        evidence = {"id": case["id"], "run_id": run_id, "fixed": public_result(fixed), "candidate": public_result(result),
                    "no_protected_writes": unchanged, "elapsed_ms": elapsed,
                    "provider_timings_ms": getattr(adapter, "attempt_timings_ms", []),
                    "transport_entries": getattr(adapter, "transport_entries", None)}
        write_once(directory / f"{name}-result.json", evidence)
        pending.append((evidence, fixed, result))
        if not unchanged or result["state"] == "stopped":
            stop_reason = "protected_state_changed" if not unchanged else result["stop_reason"]
            break

    labels = frozen(labels=True)
    policy_sha = digest(policy.encode())
    results = []
    for evidence, fixed, result in pending:
        label = labels[evidence["id"]]["expected"]
        baseline = score(fixed, label, policy, policy_sha)
        candidate = score(result, label, policy, policy_sha) | route_checks(result, label)
        results.append({**evidence, "fixed_checks": baseline, "candidate_checks": candidate,
                        "structured_match": all(fixed[k] == result[k] for k in ("state", "comparison", "alternatives"))})
    successful = len(results) == len(cases) and all(
        row["structured_match"] and all(row["fixed_checks"].values()) and all(row["candidate_checks"].values())
        for row in results)
    summary = budget.summary()
    report = {"status": "stopped" if stop_reason else "passed" if successful else "failed",
              "mode": mode, "stop_reason": stop_reason, "approval": token, "results": results,
              "provider_budget": summary, "completed_at": now(), "human_review": "pending",
              "model": recorded["model"], "pricing_review": recorded["pricing_review"],
              "transport_entries": sum(row["transport_entries"] or 0 for row in results) if mode == "live" else None,
              "real_request_upper_bound": summary["attempts_reserved"] if mode == "live" else 0}
    write_once(directory / "report.json", report)
    return report


def recovered_run(directory, run_id):
    path = directory / "booking.sqlite3"
    before = _checkpoint_signature(path)
    if before is None:
        return {"state": "storage_not_idle"}
    uri = path.as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        row = db.execute("SELECT data_json FROM airline_aftersales_runs WHERE workspace=? AND entity_id=?",
                         (WORKSPACE, run_id)).fetchone()
        if row is None:
            result = None
        else:
            stored = json.loads(row[0])
            dispatches = db.execute("""SELECT model_step,dispatch_id,state,attempt_id
                FROM airline_aftersales_dispatches WHERE workspace=? AND run_id=? ORDER BY model_step""",
                                    (WORKSPACE, run_id)).fetchall()
            result = {"state": stored["result"]["state"] if stored["result"] else "unresolved",
                      "stop_reason": stored["result"]["stop_reason"] if stored["result"] else None,
                      "dispatches": [{"model_step": step, "dispatch_id": dispatch, "state": state, "attempt_id": attempt}
                                     for step, dispatch, state, attempt in dispatches]}
            if stored["result"] is not None:
                result["candidate"] = public_result(stored["result"])
    return result if _checkpoint_signature(path) == before else {"state": "storage_not_idle"}


def _checkpoint_signature(path):
    if path.resolve() != path or any(os.path.lexists(path.with_name(path.name + suffix))
                                     for suffix in ("-wal", "-journal")):
        return None
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def inspect(directory):
    directory = directory_path(directory)
    recorded, token = load_plan(directory)
    completed = optional_record(directory / "report.json")
    claim = optional_record(directory / "claim.json")
    require(claim is None or claim["approval"] == token, "batch_plan_mismatch")
    if completed is not None:
        require(claim is not None and completed["approval"] == claim["approval"] == token, "batch_plan_mismatch")
        return completed
    intents, results = [], []
    for number in range(1, len(recorded["case_ids"]) + 1):
        name = f"case-{number:02d}"
        intent = optional_record(directory / f"{name}-intent.json")
        item = optional_record(directory / f"{name}-result.json")
        if intent is not None:
            intents.append({**intent, "run": recovered_run(directory / name, intent["run_id"])})
        if item is not None:
            results.append(item)
    try:
        budget = ProviderBudgetStore.check(directory / "provider.sqlite3", **setup_budget())
    except ProviderBudgetError:
        budget = None
    return {"status": "claimed" if claim else "prepared", "mode": recorded["mode"], "approval": token,
            "case_intents": intents, "results": results, "provider_budget": budget}


def prompt_key():
    require(sys.stdin.isatty(), "live_key_requires_interactive_terminal")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass("DeepSeek API key (hidden): ")


def main():
    parser = ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("prepare", "preflight", "run", "status"):
        operation = sub.add_parser(name)
        operation.add_argument("--state", type=Path, default=LIVE_DIRECTORY)
        if name == "prepare":
            operation.add_argument("--mode", choices=("live", "mock"), required=True)
        if name == "run":
            operation.add_argument("--approve", required=True)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            result = prepare(args.state, mode=args.mode)
        elif args.command == "preflight":
            result = preflight(args.state)
        elif args.command == "status":
            result = inspect(args.state)
        else:
            mode = preflight(args.state)["mode"]
            result = execute(args.state, approval=args.approve, key_reader=prompt_key if mode == "live" else None)
        print(json.dumps(result, ensure_ascii=False))
        return int(result["status"] in {"failed", "stopped"})
    except (OSError, ValueError, ProviderError, ProviderBudgetError, StorageError, AirlineError,
            sqlite3.Error, KeyError, TypeError, KeyboardInterrupt):
        print("Batch stopped. Inspect local status; do not rerun a claimed batch.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
