#!/usr/bin/env python3
"""Offline R1 retrieval, followed by a separate, pending-label diagnostic pass.

No application imports, services, models or network. ``retrieve`` never opens
review-only files; ``score`` consumes the frozen retrieval artifact afterward.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import unicodedata

if __package__:
    from .retrieval import BM25, bm25_token_or_search, current_keyword_search, normalize_query, tokenize
else:
    from retrieval import BM25, bm25_token_or_search, current_keyword_search, normalize_query, tokenize


ROOT = Path(__file__).resolve().parents[2]
CANDIDATE = ROOT / "data/candidates/airline-rag-v0"
OUTPUT = ROOT / "evidence/airline-rag-baseline-20261114"
TOP_K = 3
CONTEXT_LIMIT = 6000
METHODS = ("current_keyword_proxy", "sqlite_fts5_configuration", "token_or_stable_id", "bm25")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encoded(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def jsonl(data: bytes) -> list[dict]:
    return [json.loads(line) for line in data.decode().splitlines() if line.strip()]


def write_new(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)


def load_candidate() -> tuple[dict, bytes, list[dict], list[dict], list[dict], str]:
    manifest_data = (CANDIDATE / "manifest.json").read_bytes()
    manifest = json.loads(manifest_data)
    assert manifest["candidate_only"] and not manifest["activated"]
    assert set(manifest["index_file_allowlist"]) == {"corpus/children.jsonl", "corpus/parents.jsonl"}

    def verified(relative: str) -> bytes:
        # An explicit allowlist, never a recursive directory ingestion.
        assert relative in {"corpus/children.jsonl", "corpus/parents.jsonl", "development/inputs.jsonl", "source/policy.md"}
        data = (CANDIDATE / relative).read_bytes()
        expected = manifest["files"][relative]
        assert digest(data) == expected["sha256"] and len(data) == expected["bytes"], relative
        return data

    children = jsonl(verified("corpus/children.jsonl"))
    parents = jsonl(verified("corpus/parents.jsonl"))
    inputs = jsonl(verified("development/inputs.jsonl"))
    source = verified("source/policy.md").decode()
    parent_map = {row["evidence_id"]: row for row in parents}
    assert len(parent_map) == len(parents)
    assert len({row["evidence_id"] for row in children}) == len(children)
    assert len({row["case_id"] for row in inputs}) == len(inputs)
    for row in inputs:
        assert set(row) == {"case_id", "input"} and isinstance(row["input"], str)
    for kind, records in (("child", children), ("parent", parents)):
        for row in records:
            assert row["record_type"] == kind
            for key in ("source_id", "source_sha256", "policy_version", "authority_kind"):
                assert row[key] == manifest[key]
            assert row["text"] == source[row["char_start"]:row["char_end"]]
            assert digest(row["text"].encode()) == row["text_sha256"]
            if kind == "child":
                parent = parent_map[row["parent_evidence_id"]]
                assert parent["char_start"] <= row["char_start"] < row["char_end"] <= parent["char_end"]
    return manifest, manifest_data, children, parents, inputs, source


class SQLiteConfiguration:
    """Actual FTS5/query syntax on the same text, without production auth/PG.

    Unlike the Python keyword proxy this exercises unicode61 phrase tokenization.
    The production title+body mapping and its database IDs are not reproduced.
    """

    def __init__(self, records: list[dict]):
        self.connection = sqlite3.connect(":memory:")
        self.connection.execute("CREATE VIRTUAL TABLE corpus USING fts5(evidence_id UNINDEXED, text)")
        self.connection.executemany("INSERT INTO corpus VALUES (?, ?)", [(r["evidence_id"], r["text"]) for r in records])

    def search(self, query: str, k: int = TOP_K) -> list[dict]:
        terms = normalize_query(query)["terms"]
        match = " AND ".join('"' + term.replace('"', '""') + '"' for term in terms)
        if not match:
            return []
        rows = self.connection.execute("SELECT evidence_id FROM corpus WHERE corpus MATCH ? ORDER BY evidence_id LIMIT ?", (match, k)).fetchall()
        return [{"evidence_id": row[0], "score": 1.0} for row in rows]

    def close(self) -> None:
        self.connection.close()


def expanded_parents(hits: list[dict], children: dict, parents: dict) -> tuple[list[str], list[str]]:
    selected, omitted = [], []
    seen = set()
    size = 0
    for hit in hits:
        parent_id = children[hit["evidence_id"]]["parent_evidence_id"]
        if parent_id in seen:
            continue
        seen.add(parent_id)
        parent_size = len(parents[parent_id]["text"])
        if size + parent_size <= CONTEXT_LIMIT:
            selected.append(parent_id)
            size += parent_size
        else:
            omitted.append(parent_id)
    return selected, omitted


def retrieve(*, checking: bool = False) -> dict:
    targets = [OUTPUT / name for name in ("retrieval.jsonl", "run-manifest.json")]
    assert checking or not any(path.exists() for path in targets), "refusing to overwrite retrieval artifacts"
    manifest, manifest_data, children, parents, inputs, source = load_candidate()
    child_map = {row["evidence_id"]: row for row in children}
    parent_map = {row["evidence_id"]: row for row in parents}
    bm25 = BM25(children, k1=1.2, b=0.75)
    sqlite = SQLiteConfiguration(children)
    rows = []
    try:
        for case in inputs:
            # Only the input string is sent to each retriever. No case ID/labels.
            query = case["input"]
            functions = {
                "current_keyword_proxy": lambda: current_keyword_search(children, query, k=TOP_K),
                "sqlite_fts5_configuration": lambda: sqlite.search(query, k=TOP_K),
                "token_or_stable_id": lambda: bm25_token_or_search(children, query, k=TOP_K),
                "bm25": lambda: bm25.search(query, k=TOP_K),
            }
            for method, search in functions.items():
                hits = search()
                assert len(hits) <= TOP_K and len({h["evidence_id"] for h in hits}) == len(hits)
                parent_ids, omitted = expanded_parents(hits, child_map, parent_map)
                rows.append({
                    "case_id": case["case_id"], "input": query, "method": method,
                    "query_processing": normalize_query(query) if method in METHODS[:2] else {"tokens": list(dict.fromkeys(tokenize(query))), "profile": "nfkc-casefold-unicode-word-no-stopwords"},
                    "hits": hits, "top_k_child_limit": TOP_K,
                    "expanded_parent_ids": parent_ids, "omitted_parent_ids_due_to_limit": omitted,
                    "raw_context_characters": sum(len(child_map[h["evidence_id"]]["text"]) for h in hits),
                    "expanded_context_characters": sum(len(parent_map[p]["text"]) for p in parent_ids),
                    "expanded_text_limit_characters": CONTEXT_LIMIT,
                })
    finally:
        sqlite.close()
    data = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode()
    run_manifest = {
        "date": "2026-11-14", "timezone": "Asia/Shanghai", "status": "offline_development_diagnostics_only",
        "environment": {"python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version, "unicode": unicodedata.unidata_version},
        "candidate_manifest_sha256": digest(manifest_data), "policy_version": manifest["policy_version"],
        "source_sha256": manifest["source_sha256"], "indexed_files": ["corpus/children.jsonl"],
        "indexed_fields": ["text"], "parent_usage": "lookup expansion after ranking only, deduplicate, never refill top-k",
        "configuration_frozen_before_label_read": True, "top_k": TOP_K, "context_limit_characters": CONTEXT_LIMIT,
        "bm25": {"k1": 1.2, "b": 0.75, "idf": "ln(1 + (N - df + 0.5) / (df + 0.5))", "query_term_frequency": "unique terms", "zero_score_hits_returned": False},
        "methods": list(METHODS), "current_keyword_proxy_limit": "Python word-set AND; not SQLite/PG tokenization or online permissions",
        "sqlite_configuration_limit": "actual in-memory FTS5 and existing query normalization; text-only candidate IDs; not production title/body, PG or authorization",
        "or_control_purpose": "same tokenizer and OR candidate set as BM25; stable ID order separates matching changes from BM25 ranking",
        "tokenizer_limit": "literal Unicode words; no translation, synonyms, stemming or stopword removal; Chinese has no cross-language mapping",
        "full_policy_context_control": {"characters": len(source), "utf8_bytes": len(source.encode()), "source_complete": True, "tokens": None, "generation_executed": False, "purpose": "input size reference only; not a generation or retrieval-quality result"},
        "children_count": len(children), "parents_count": len(parents), "cases": len(inputs), "retrieval_rows": len(rows),
        "retrieval_sha256": digest(data), "review_only_opened_by_retrieve": False,
        "real_model_embedding_reranker_calls": 0, "network_calls": 0, "application_or_services_started": False,
        "code_sha256": {str(path.relative_to(ROOT)): digest(path.read_bytes()) for path in (Path(__file__), Path(__file__).with_name("retrieval.py"), ROOT / "src/support_workbench/querying.py")},
    }
    if checking:
        assert targets[0].read_bytes() == data, "retrieval replay mismatch"
        assert targets[1].read_bytes() == encoded(run_manifest), "manifest replay mismatch"
    else:
        write_new(targets[0], data)
        write_new(targets[1], encoded(run_manifest))
    return {"action": "retrieval_replay" if checking else "retrieve", "rows": len(rows), "methods": list(METHODS), "review_only_opened": False}


def covered(start: int, end: int, records: list[dict]) -> bool:
    """Full coverage by the union of original half-open intervals, not overlap."""
    cursor = start
    for row in sorted(records, key=lambda r: r["char_start"]):
        if row["char_start"] > cursor:
            break
        cursor = max(cursor, row["char_end"])
        if cursor >= end:
            return True
    return False


def anchor_availability(anchors: list[dict], records: list[dict], policy_version: str) -> dict | None:
    if not anchors:
        return None
    flags = [covered(anchor["char_start"], anchor["char_end"], [row for row in records if row["source_id"] == anchor["source_id"] and row["policy_version"] == policy_version]) for anchor in anchors]
    return {"present": sum(flags), "proposed": len(flags), "all_proposed_present": all(flags), "present_by_anchor": flags}


def verified_run() -> tuple[dict, list[dict]]:
    run = json.loads((OUTPUT / "run-manifest.json").read_bytes())
    assert run["candidate_manifest_sha256"] == digest((CANDIDATE / "manifest.json").read_bytes())
    assert run["methods"] == list(METHODS) and run["top_k"] == TOP_K
    for name, expected in run["code_sha256"].items():
        assert digest((ROOT / name).read_bytes()) == expected, "code changed: " + name
    data = (OUTPUT / "retrieval.jsonl").read_bytes()
    assert digest(data) == run["retrieval_sha256"]
    return run, jsonl(data)


def score(*, checking: bool = False) -> dict:
    path = OUTPUT / "diagnostics.json"
    assert checking or not path.exists(), "refusing to overwrite diagnostics"
    if checking:
        retrieve(checking=True)
    run, rows = verified_run()  # Frozen and hashed before any oracle read.
    manifest, _, children, parents, inputs, _ = load_candidate()
    review_data = (CANDIDATE / "review-only/annotations.jsonl").read_bytes()
    assert digest(review_data) == manifest["files"]["review-only/annotations.jsonl"]["sha256"]
    annotations = jsonl(review_data)
    labels = {row["case_id"]: row for row in annotations}
    assert len(labels) == len(annotations) == len(inputs)
    assert all(row["human_review_status"] == "human_pending" for row in annotations)
    child_map = {row["evidence_id"]: row for row in children}
    parent_map = {row["evidence_id"]: row for row in parents}
    expected_keys = {(case["case_id"], method) for case in inputs for method in METHODS}
    assert {(row["case_id"], row["method"]) for row in rows} == expected_keys
    assert len(rows) == len(expected_keys)
    results = []
    for row in rows:
        label = labels[row["case_id"]]
        anchors = label["proposed_required_source_anchors"]
        raw = [child_map[hit["evidence_id"]] for hit in row["hits"]]
        expanded = [parent_map[p] for p in row["expanded_parent_ids"]]
        results.append({
            "case_id": row["case_id"], "family_id": label["family_id"], "language": label["language"], "method": row["method"],
            "proposed_answerability": label["answerability"], "human_review_status": label["human_review_status"],
            "nonempty_candidates": bool(raw),
            "raw_proposed_anchor_availability": anchor_availability(anchors, raw, run["policy_version"]),
            "expanded_proposed_anchor_availability": anchor_availability(anchors, expanded, run["policy_version"]),
            "raw_context_characters": row["raw_context_characters"], "expanded_context_characters": row["expanded_context_characters"],
        })
    summaries = []
    for method in METHODS:
        for language in sorted({label["language"] for label in annotations}):
            group = [row for row in results if row["method"] == method and row["language"] == language]
            supported = [row for row in group if row["raw_proposed_anchor_availability"] is not None]
            unanswered = [row for row in group if row["raw_proposed_anchor_availability"] is None]
            summaries.append({
                "method": method, "language": language, "cases": len(group),
                "nonempty_candidates": sum(row["nonempty_candidates"] for row in group),
                "supported_cases_with_proposed_anchors": len(supported),
                "raw_all_proposed_present_cases": sum(row["raw_proposed_anchor_availability"]["all_proposed_present"] for row in supported),
                "expanded_all_proposed_present_cases": sum(row["expanded_proposed_anchor_availability"]["all_proposed_present"] for row in supported),
                "unanswerable_cases": len(unanswered), "unanswerable_nonempty_candidates": sum(row["nonempty_candidates"] for row in unanswered),
                "raw_context_characters_total": sum(row["raw_context_characters"] for row in group),
                "expanded_context_characters_total": sum(row["expanded_context_characters"] for row in group),
            })
    diagnostic = {
        "status": "provisional_diagnostics_not_approved_quality_scores", "labels": "AI-authored synthetic development; all human_pending",
        "review_only_read_after_retrieval_hash_verification": True, "retrieval_sha256": run["retrieval_sha256"],
        "annotation_sha256": digest(review_data),
        "metric_limit": "availability of all proposed verbatim anchors is a debugging measure, not human-approved necessary-evidence recall; redundant or alternative anchors may overconstrain it",
        "unanswerable_limit": "nonempty results mean candidates needing rejection; not a wrong generated answer and not proof that zero retrieval is required",
        "families": len({row["family_id"] for row in annotations}), "cases": len(annotations),
        "independent_acceptance_set": False, "generated_answer_quality_evaluated": False, "agent_or_transaction_evaluated": False,
        "summary": summaries, "cases_by_method": results,
    }
    if checking:
        assert json.loads(path.read_bytes()) == diagnostic, "diagnostics mismatch"
    else:
        write_new(path, encoded(diagnostic))
    return {"action": "check" if checking else "score", "passed": True, "summary": summaries}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("retrieve", "score", "check"))
    args = parser.parse_args()
    result = retrieve() if args.action == "retrieve" else score(checking=args.action == "check")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
