#!/usr/bin/env python3
"""Run the frozen lexical experiment on candidate v1, preserving v0 artifacts.

Only candidate/output paths change. Rankings, top-k, tokenizers, budgets and
pending-anchor diagnostic code are reused without modifying the original runner.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

if __package__:
    from . import run_baseline as base
else:
    import run_baseline as base


ROOT = Path(__file__).resolve().parents[2]
OLD_CANDIDATE = ROOT / "data/candidates/airline-rag-v0"
OLD_OUTPUT = ROOT / "evidence/airline-rag-baseline-20261114"
NEW_CANDIDATE = ROOT / "data/candidates/airline-rag-v1"
NEW_OUTPUT = ROOT / "evidence/airline-rag-v1-20261114"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def configure() -> None:
    base.CANDIDATE = NEW_CANDIDATE
    base.OUTPUT = NEW_OUTPUT


def wrapper_metadata() -> dict:
    return {
        "date": "2026-11-14", "timezone": "Asia/Shanghai",
        "wrapper": str(Path(__file__).relative_to(ROOT)), "wrapper_sha256": sha(Path(__file__)),
        "frozen_runner": str(Path(base.__file__).relative_to(ROOT)), "frozen_runner_sha256": sha(Path(base.__file__)),
        "candidate": str(NEW_CANDIDATE.relative_to(ROOT)), "output": str(NEW_OUTPUT.relative_to(ROOT)),
        "candidate_manifest_sha256": sha(NEW_CANDIDATE / "manifest.json"),
        "run_manifest_sha256": sha(NEW_OUTPUT / "run-manifest.json"),
        "configuration_change": "candidate and output paths only; all methods use the same v1 children",
        "activated": False, "provider_calls": 0,
    }


def verify_wrapper() -> None:
    assert json.loads((NEW_OUTPUT / "wrapper-manifest.json").read_bytes()) == wrapper_metadata()


def read_experiment(candidate: Path, output: Path) -> tuple[dict, list[dict], dict]:
    run = json.loads((output / "run-manifest.json").read_bytes())
    assert run["candidate_manifest_sha256"] == sha(candidate / "manifest.json")
    for name, expected in run["code_sha256"].items():
        assert sha(ROOT / name) == expected
    assert run["retrieval_sha256"] == sha(output / "retrieval.jsonl")
    diagnostic = json.loads((output / "diagnostics.json").read_bytes())
    assert diagnostic["retrieval_sha256"] == run["retrieval_sha256"]
    assert diagnostic["annotation_sha256"] == sha(candidate / "review-only/annotations.jsonl")
    rows = base.jsonl((output / "retrieval.jsonl").read_bytes())
    return run, rows, diagnostic


def comparison(*, checking: bool = False) -> dict:
    verify_wrapper()
    path = NEW_OUTPUT / "comparison.json"
    assert checking or not path.exists(), "refusing to overwrite comparison"
    old, old_rows, old_diagnostic = read_experiment(OLD_CANDIDATE, OLD_OUTPUT)
    new, new_rows, new_diagnostic = read_experiment(NEW_CANDIDATE, NEW_OUTPUT)
    assert (OLD_CANDIDATE / "source/policy.md").read_bytes() == (NEW_CANDIDATE / "source/policy.md").read_bytes()
    assert (OLD_CANDIDATE / "development/inputs.jsonl").read_bytes() == (NEW_CANDIDATE / "development/inputs.jsonl").read_bytes()
    assert (OLD_CANDIDATE / "corpus/parents.jsonl").read_bytes() == (NEW_CANDIDATE / "corpus/parents.jsonl").read_bytes()
    def annotation_semantics(candidate: Path) -> list[dict]:
        labels = base.jsonl((candidate / "review-only/annotations.jsonl").read_bytes())
        for label in labels:
            for anchor in label["proposed_required_source_anchors"]:
                # Only this field is derived from the child partition.
                anchor.pop("overlapping_child_evidence_ids", None)
        return sorted(labels, key=lambda row: row["case_id"])
    assert annotation_semantics(OLD_CANDIDATE) == annotation_semantics(NEW_CANDIDATE), "annotation semantics changed"
    for key in ("environment", "context_limit_characters", "indexed_fields", "parent_usage", "code_sha256"):
        assert old[key] == new[key], "comparison configuration changed: " + key
    assert old["methods"] == new["methods"] and old["bm25"] == new["bm25"]
    assert old["top_k"] == new["top_k"] and old["source_sha256"] == new["source_sha256"]
    lookup = {(row["case_id"], row["method"]): row for row in old_rows}
    changes = []
    for row in new_rows:
        previous = lookup[(row["case_id"], row["method"])]
        old_ids = [h["evidence_id"] for h in previous["hits"]]
        new_ids = [h["evidence_id"] for h in row["hits"]]
        changes.append({
            "case_id": row["case_id"], "method": row["method"],
            "child_ids_changed": old_ids != new_ids,
            "v0_child_ids": old_ids, "v1_child_ids": new_ids,
            "v0_raw_characters": previous["raw_context_characters"], "v1_raw_characters": row["raw_context_characters"],
            "v0_expanded_characters": previous["expanded_context_characters"], "v1_expanded_characters": row["expanded_context_characters"],
        })
    result = {
        "date": "2026-11-14", "status": "pending_development_diagnostic_not_quality_claim",
        "policy_and_inputs_unchanged": True, "parents_unchanged": True,
        "annotation_semantics_unchanged": True, "environment_and_retrieval_configuration_unchanged": True,
        "policy_version": new["policy_version"], "v0_children": old["children_count"], "v1_children": new["children_count"],
        "v0_retrieval_sha256": old["retrieval_sha256"], "v1_retrieval_sha256": new["retrieval_sha256"],
        "v0_diagnostics_sha256": sha(OLD_OUTPUT / "diagnostics.json"), "v1_diagnostics_sha256": sha(NEW_OUTPUT / "diagnostics.json"),
        "v0_summary": old_diagnostic["summary"], "v1_summary": new_diagnostic["summary"],
        "changed_ranking_or_child_identity_rows": sum(row["child_ids_changed"] for row in changes),
        "case_method_changes": changes,
        "interpretation": "Removing an orphan heading changes corpus statistics and candidate identities for every method. A changed result is not automatically an improvement. Labels remain human_pending; no generation, Agent or business implementation is evaluated.",
    }
    if checking:
        assert json.loads(path.read_bytes()) == result, "comparison replay mismatch"
    else:
        base.write_new(path, base.encoded(result))
    return {"action": "comparison_check" if checking else "compare", "passed": True, "v0_children": old["children_count"], "v1_children": new["children_count"], "changed_rows": result["changed_ranking_or_child_identity_rows"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("retrieve", "score", "compare", "check"))
    args = parser.parse_args()
    configure()
    if args.action == "retrieve":
        wrapper_path = NEW_OUTPUT / "wrapper-manifest.json"
        assert not wrapper_path.exists(), "refusing to overwrite wrapper manifest"
        result = base.retrieve()
        base.write_new(wrapper_path, base.encoded(wrapper_metadata()))
    elif args.action == "score":
        verify_wrapper()
        result = base.score()
    elif args.action == "compare":
        result = comparison()
    else:
        verify_wrapper()
        result = base.score(checking=True)
        if (NEW_OUTPUT / "comparison.json").exists():
            result["comparison"] = comparison(checking=True)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
