#!/usr/bin/env python3
"""Freeze production retrieval, then compare the frozen v1 BM25 mechanism.

This helper never imports an old experiment runner or reads review-only labels.
The controls use the same transparent context-echo fixture, not a real model.
Fresh exclusive artifacts only; ``check`` replays without writing evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import platform
import sys
import unicodedata


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from support_workbench.airline.policy_baseline import run_fixed_rag, run_full_context
from support_workbench.airline.policy_index import PolicyIndex


CANDIDATE = ROOT / "data/candidates/airline-rag-v1"
REFERENCE = ROOT / "evidence/airline-rag-v1-20261114"
OUTPUT = ROOT / "evidence/airline-rag-a3-parity-20261114"
MANIFEST_SHA = "9ca3b3d0497310eb4e543007edc4c7bd21d9fd9235eb6918d395db79e23070ac"
INPUT_SHA = "feefccddafdb47834a18b2696cc0db1b6bb782e9ccd60070225d77f867c690eb"
REFERENCE_RETRIEVAL_SHA = "f258500f20dcb0ccd969b60746783b73c77f6649b2022ee2287c40e3c0ec586d"
CODE = (
    "experiments/airline_rag/run_online_parity.py",
    "src/support_workbench/airline/policy_index.py",
    "src/support_workbench/airline/policy_baseline.py",
    "src/support_workbench/airline/contracts.py",
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                       allow_nan=False) + "\n").encode("utf-8")


def jsonl_bytes(rows):
    return b"".join((json.dumps(row, ensure_ascii=False, sort_keys=True,
                               allow_nan=False) + "\n").encode("utf-8") for row in rows)


def digest(body):
    return hashlib.sha256(body).hexdigest()


def sha(path):
    return digest(path.read_bytes())


def jsonl(body):
    return [json.loads(line) for line in body.decode("utf-8").splitlines()]


def write_new(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as handle:
        handle.write(body)
        handle.flush()


def inputs():
    manifest_body = (CANDIDATE / "manifest.json").read_bytes()
    require(digest(manifest_body) == MANIFEST_SHA, "candidate manifest changed")
    manifest = json.loads(manifest_body)
    body = (CANDIDATE / "development/inputs.jsonl").read_bytes()
    require(digest(body) == INPUT_SHA == manifest["files"]["development/inputs.jsonl"]["sha256"],
            "original input file changed")
    rows = jsonl(body)
    require(len(rows) == 16, "expected exactly 16 original questions")
    require([row.get("case_id") for row in rows] == [f"AIR-RAG-DEV-{n:03}" for n in range(1, 17)],
            "unexpected case identifiers/order")
    require(all(set(row) == {"case_id", "input"} and type(row["input"]) is str
                and row["input"].strip() for row in rows), "invalid input schema")
    return rows


def retrieval_rows(index, questions):
    rows = []
    for question in questions:
        # Only the original input reaches production retrieval, never case_id.
        result = index.search(question["input"], limit=3)
        rows.append({
            **question, "method": "production_bm25",
            "hits": [{"evidence_id": hit["evidence_id"], "score": hit["score"]}
                     for hit in result["hits"]],
            "query_processing": result["query_processing"],
            "expanded_parent_ids": [row["evidence_id"] for row in result["parents"]],
            "omitted_parent_ids_due_to_limit": result["omitted_parent_ids"],
            "raw_context_characters": sum(len(hit["text"]) for hit in result["hits"]),
            "expanded_context_characters": result["context_characters"],
            "top_k_child_limit": 3, "expanded_text_limit_characters": 6000,
            "complete_for_selected_parents": result["complete_for_selected_parents"],
            "all_hit_parents_included": result["all_hit_parents_included"],
            "policy_version": result["policy_version"],
            "source_sha256": result["source_sha256"],
            "index_version": result["index_version"], "retriever": result["retriever"],
        })
    return rows


def manifest(index, retrieval_body):
    return {
        "date": "2026-11-14", "timezone": "Asia/Shanghai",
        "purpose": "production BM25 equivalence and transparent fixture controls, not QA quality",
        "environment": {"python": platform.python_version(), "unicode": unicodedata.unidata_version},
        "candidate_manifest_sha256": MANIFEST_SHA, "original_inputs_sha256": INPUT_SHA,
        "code_sha256": {path: sha(ROOT / path) for path in CODE},
        "index_metadata": index.metadata(), "cases": 16,
        "top_k": 3, "parent_context_limit_characters": 6000,
        "retrieval_sha256": digest(retrieval_body),
        "retrieval_frozen_before_reference_read": True,
        "review_only_read": False, "original_questions_rewritten": False,
        "real_model_calls": 0, "network_calls": 0, "services_started": False,
        "quality_evaluated": False, "human_review_status": "human_pending",
        "limitations": [
            "The 16 synthetic development questions are not an independent acceptance set.",
            "Identical rankings and scores demonstrate implementation parity, not retrieval relevance.",
            "Literal Chinese tokens have no cross-language mapping; originals remain unchanged.",
            "One source document with 13 children is not 13 independent documents.",
        ],
    }


def retrieve(output=OUTPUT):
    require(not output.exists(), "refusing to reuse an evidence directory")
    questions = inputs()
    index = PolicyIndex.load()
    body = jsonl_bytes(retrieval_rows(index, questions))
    # No REFERENCE or review-only files are opened before BOTH artifacts exist.
    run = manifest(index, body)
    write_new(output / "retrieval.jsonl", body)
    write_new(output / "run-manifest.json", encoded(run))
    return {"action": "retrieve", "cases": len(questions), "retrieval_sha256": digest(body)}


def frozen(output):
    # Validate the new immutable boundary before callers may open old results.
    questions = inputs()
    body = (output / "retrieval.jsonl").read_bytes()
    recorded = json.loads((output / "run-manifest.json").read_bytes())
    index = PolicyIndex.load()
    require(recorded == manifest(index, body), "new run manifest/code/source/input mismatch")
    rows = jsonl(body)
    require(rows == retrieval_rows(index, questions), "new retrieval replay mismatch")
    return index, questions, rows


def reference_rows():
    run_body = (REFERENCE / "run-manifest.json").read_bytes()
    run = json.loads(run_body)
    require(run["candidate_manifest_sha256"] == MANIFEST_SHA, "reference candidate changed")
    require(run["top_k"] == 3 and run["context_limit_characters"] == 6000
            and run["indexed_fields"] == ["text"], "reference configuration mismatch")
    require(run["bm25"]["k1"] == 1.2 and run["bm25"]["b"] == 0.75,
            "reference BM25 configuration mismatch")
    for path, expected in run["code_sha256"].items():
        require(sha(ROOT / path) == expected, "frozen reference code changed")
    body = (REFERENCE / "retrieval.jsonl").read_bytes()
    require(digest(body) == REFERENCE_RETRIEVAL_SHA == run["retrieval_sha256"],
            "frozen reference retrieval changed")
    rows = [row for row in jsonl(body) if row["method"] == "bm25"]
    require(len(rows) == 16 and len({row["case_id"] for row in rows}) == 16,
            "invalid reference BM25 rows")
    return rows, {"run_manifest_sha256": digest(run_body), "retrieval_sha256": digest(body)}


def comparison(output):
    index, questions, actual = frozen(output)
    reference, reference_hashes = reference_rows()
    lookup = {row["case_id"]: row for row in reference}
    fields = ("input", "hits", "expanded_parent_ids", "omitted_parent_ids_due_to_limit",
              "raw_context_characters", "expanded_context_characters",
              "top_k_child_limit", "expanded_text_limit_characters")
    checks = []
    for row in actual:
        old = lookup[row["case_id"]]
        mismatches = [key for key in fields if row[key] != old[key]]
        if row["query_processing"]["tokens"] != old["query_processing"]["tokens"]:
            mismatches.append("query_tokens")
        checks.append({"case_id": row["case_id"], "exact_match": not mismatches,
                       "mismatched_fields": mismatches, "child_hits": len(row["hits"]),
                       "parent_count": len(row["expanded_parent_ids"]),
                       "context_characters": row["expanded_context_characters"]})
    return {
        "status": "mechanism_equivalence_only", "cases": len(questions),
        "matched_cases": sum(row["exact_match"] for row in checks),
        "exact_score_comparison": True, "rank_tie_order_compared": True,
        "parent_order_and_omissions_compared": True, "query_tokens_compared": True,
        "input_queries_unchanged": True, "review_only_read": False,
        "new_retrieval_sha256": sha(output / "retrieval.jsonl"),
        "new_run_manifest_sha256": sha(output / "run-manifest.json"),
        "reference": reference_hashes, "checks": checks,
        "quality_evaluated": False, "source_document_count": 1,
        "interpretation": "Equal original-input rankings, exact float scores, parent expansion and sizes establish production/frozen BM25 equivalence only; no necessary-anchor labels, generated QA or Agent benefit is evaluated.",
    }


def control_summary(result):
    return {key: result[key] for key in (
        "mode", "query", "status", "citation_ids", "context_evidence_ids",
        "retrieved_child_ids", "context_characters", "omitted_parent_ids",
        "complete_for_selected_parents", "source_document_count", "dispatch_counts",
        "source_validation_reads", "generator_mode", "no_answer", "empty_reason",
        "quality_evaluated", "citation_entailment_evaluated", "limitations",
    )} | {"answer_characters": len(result["answer"]),
         "answer_sha256": digest(result["answer"].encode("utf-8")),
         "complete_result_sha256": digest(encoded(result))}


def controls(output):
    index, questions, _ = frozen(output)
    rows = []
    for question in questions:
        fixed = run_fixed_rag(index, question["input"])
        full = run_full_context(index, question["input"])
        rows.append({"case_id": question["case_id"], "input": question["input"],
                     "fixed_rag": control_summary(fixed), "full_policy": control_summary(full)})
    return rows


def check(output):
    # No write path is called here, including when an artifact is absent/invalid.
    expected_comparison = comparison(output)
    require(json.loads((output / "comparison.json").read_bytes()) == expected_comparison,
            "comparison replay mismatch")
    expected_controls = jsonl_bytes(controls(output))
    require((output / "controls.jsonl").read_bytes() == expected_controls,
            "control replay mismatch")
    evidence = json.loads((output / "controls-manifest.json").read_bytes())
    require(evidence == controls_manifest(output, expected_controls), "control manifest mismatch")
    require(expected_comparison["matched_cases"] == 16, "production/reference mismatch")
    return {"action": "check", "passed": True, "cases": 16, "matched_cases": 16,
            "fixed_searches": 16, "full_policy_searches": 0, "fixture_generator_calls": 32,
            "review_only_read": False, "real_model_calls": 0}


def controls_manifest(output, body):
    return {
        "cases": 16, "controls_sha256": digest(body),
        "run_manifest_sha256": sha(output / "run-manifest.json"),
        "comparison_sha256": sha(output / "comparison.json"),
        "generator": "same_transparent_context_echo_fixture",
        "fixed_rag_calls_per_case": {"search": 1, "generator": 1},
        "full_policy_calls_per_case": {"search": 0, "generator": 1},
        "persisted_agent_budget": False, "real_model_calls": 0,
        "generation_quality_evaluated": False, "review_only_read": False,
        "answer_storage": "only sizes and SHA256; original context is reconstructible from pinned source IDs",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("retrieve", "compare", "controls", "check", "run"))
    parser.add_argument("--output", type=Path, default=OUTPUT,
                        help="fresh evidence directory; check never writes")
    args = parser.parse_args()
    output = args.output.resolve()
    if args.action in {"retrieve", "run"}:
        result = retrieve(output)
    if args.action in {"compare", "run"}:
        value = comparison(output)
        write_new(output / "comparison.json", encoded(value))
        result = {"action": "compare", "cases": value["cases"], "matched_cases": value["matched_cases"]}
    if args.action in {"controls", "run"}:
        body = jsonl_bytes(controls(output))
        write_new(output / "controls.jsonl", body)
        write_new(output / "controls-manifest.json", encoded(controls_manifest(output, body)))
        result = {"action": "controls", "cases": 16, "fixture_generator_calls": 32}
    if args.action in {"check", "run"}:
        result = check(output)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
