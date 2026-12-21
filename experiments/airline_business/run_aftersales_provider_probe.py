#!/usr/bin/env python3
"""Record local aftersales protocol, metering, and restart evidence."""

from argparse import ArgumentParser
import json
from pathlib import Path
import tempfile
from uuid import uuid4

import httpx

from run_aftersales_pair import ACTOR, ROOT, WORKSPACE, business_digest, digest, put, seed, source_hashes
from airline_aftersales import ChineseAftersalesService
from airline_aftersales_provider_host import AftersalesProviderAgent, initialize_aftersales_provider_runs
from support_workbench.airline.aftersales_provider import AftersalesDeepSeekAdapter
from support_workbench.airline.bootstrap import validate_sources
from support_workbench.airline.deepseek_provider import MODEL
from support_workbench.airline.provider_store import ProviderBudgetStore
from support_workbench.airline.repository import SQLiteRepository


FIELDS = {"target_date": "2024-05-16", "flight_number": "HAT999", "cabin": "business", "reason": "airline_cancelled"}
ORDER = "00GMVN"
_FEEDBACK_PREFIX = "HOST TOOL FEEDBACK DATA "


def completion(action, number):
    return httpx.Response(200, json={
        "id": f"aftersales-local-{number}", "object": "chat.completion", "model": MODEL,
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": json.dumps(action)}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
                  "prompt_cache_hit_tokens": 10, "prompt_cache_miss_tokens": 90},
    })


def next_action(feedback):
    if feedback is None:
        return {"type": "tool", "name": "check_cancellation", "arguments": {"reason": FIELDS["reason"]}}
    branch = feedback["tool"], feedback["result"]["status"]
    if branch == ("check_cancellation", "needs_review"):
        return {"type": "tool", "name": "read_cancellation_policy", "arguments": {}}
    if branch == ("read_cancellation_policy", "available"):
        return {"type": "tool", "name": "preview_change",
                "arguments": {key: FIELDS[key] for key in ("target_date", "flight_number", "cabin")}}
    if branch == ("preview_change", "rejected") and feedback["result"].get("code") == "flight_unavailable":
        return {"type": "tool", "name": "find_alternatives",
                "arguments": {key: FIELDS[key] for key in ("target_date", "cabin")}}
    if branch == ("find_alternatives", "available"):
        return {"type": "answer", "message": "mock text must stay outside the traveler result"}
    raise RuntimeError("unexpected_mock_feedback")


def run_case(name, source, policy, booking_end):
    caps = {"max_attempts": 2 if name == "attempt_cap" else 8}
    trace = []
    with tempfile.TemporaryDirectory(prefix="airline-provider-probe-") as directory:
        path = Path(directory)
        service = seed(path, {"order_id": ORDER, "mutations": []}, source, policy, booking_end)
        initialize_aftersales_provider_runs(service.repository, WORKSPACE)
        budget_path = path / "provider.sqlite3"
        budget = ProviderBudgetStore(budget_path, workspace=WORKSPACE, **caps)
        before = business_digest(service)
        run_id = str(uuid4())

        def handler(request):
            body = json.loads(request.content)
            latest = body["messages"][-1]["content"]
            feedback = json.loads(latest.split("\n", 1)[1]) if latest.startswith(_FEEDBACK_PREFIX) else None
            if ("authorization" in request.headers
                    or any(s in request.content for s in (b"gift_card_7654035", b"payment_id", b"reservation_id", ORDER.encode()))
                    or budget.summary()["pending_attempts"] != 1):
                raise RuntimeError("unsafe_mock_dispatch")
            trace.append(feedback)
            if name == "timeout":
                raise httpx.ReadTimeout("local injected timeout", request=request)
            if name == "illegal_action":
                return completion({"type": "tool", "name": "submit", "arguments": {}}, len(trace))
            return completion(next_action(feedback), len(trace))

        def agent(current, store):
            return AftersalesProviderAgent(
                current, store, adapter_factory=lambda: AftersalesDeepSeekAdapter(transport=httpx.MockTransport(handler)),
            )

        first = agent(service, budget).start(ACTOR, ORDER, run_id, FIELDS)
        reopened = SQLiteRepository(service.repository.path)
        reopened.initialize()
        current = ChineseAftersalesService(reopened, WORKSPACE, booking_end)
        recovered = agent(current, ProviderBudgetStore(budget_path, workspace=WORKSPACE, **caps))
        no_redispatch = recovered.get(ACTOR, run_id) == first and recovered.start(ACTOR, ORDER, run_id, FIELDS) == first
        expected = {
            "feedback": ("answer", None, 5, 5), "attempt_cap": ("stopped", "aftersales_provider_budget", 2, 2),
            "timeout": ("stopped", "aftersales_provider_unknown", 1, 0),
            "illegal_action": ("stopped", "aftersales_provider_rejected", 1, 1),
        }[name]
        actual = (first["state"], first["stop_reason"], len(trace),
                  sum(row["state"] == "settled" for row in first["provider_attempts"]))
        checks = {
            "expected_result_and_meter": actual == expected, "recovery_did_not_redispatch": no_redispatch,
            "no_business_writes": business_digest(current) == before,
            "unknown_reservation_retained": name != "timeout" or first["provider_budget"]["unresolved_reserved_microusd"]
                                          == budget.reservation_microusd,
            "linked_attempts": {row["dispatch_id"] for row in first["provider_attempts"]}
                               == {row["dispatch_id"] for row in first["provider_dispatches"] if row["attempt_id"]},
        }
        if name == "feedback":
            checks["host_supplied_facts"] = (first["comparison"]["cancellation"]["status"] == "needs_review"
                                            and first["alternatives"][0]["delta_cents"] == -64300
                                            and "mock text" not in first["action"]["message"])
        if name == "illegal_action":
            checks["mutation_tool_blocked"] = first["counters"]["tool_calls"] == 0
        return {"case": name, "checks": checks, "mock_requests": len(trace),
                "tool_feedback": trace, "run": first}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    output = (ROOT / parser.parse_args().output).resolve()
    if output.parent != ROOT / "evidence" or not output.name.startswith("airline-aftersales-provider-"):
        parser.error("output must be a new evidence/airline-aftersales-provider-* directory")
    output.mkdir(mode=0o700)
    hashes = source_hashes()
    for relative in (
        str(Path(__file__).resolve().relative_to(ROOT)), "scripts/airline_aftersales_provider_host.py",
        "src/support_workbench/airline/aftersales_provider.py",
        "src/support_workbench/airline/aftersales_provider_dispatch.py",
        "src/support_workbench/airline/deepseek_provider.py", "src/support_workbench/airline/provider_store.py",
    ):
        hashes[relative] = digest((ROOT / relative).read_bytes())
    source, policy, _, provenance = validate_sources()
    last_day = max(day for flight in source["flights"].values() for day in flight["dates"])
    cases = [run_case(name, source, policy, last_day) for name in ("feedback", "attempt_cap", "timeout", "illegal_action")]
    if not all(digest((ROOT / path).read_bytes()) == expected for path, expected in hashes.items()):
        raise RuntimeError("source_changed_during_replay")
    put(output / "traces.json", cases)
    report = {
        "status": "passed" if all(all(case["checks"].values()) for case in cases) else "failed",
        "transport": "httpx.MockTransport", "paid_model_calls": 0, "external_requests": 0,
        "mock_requests": sum(case["mock_requests"] for case in cases),
        "cases": {case["case"]: all(case["checks"].values()) for case in cases},
        "source_provenance": provenance, "bound_source_sha256": hashes,
        "traces_sha256": digest((output / "traces.json").read_bytes()),
    }
    put(output / "report.json", report)
    print(json.dumps({key: report[key] for key in ("status", "cases", "mock_requests", "paid_model_calls")}))
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
