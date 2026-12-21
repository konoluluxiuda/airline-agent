#!/usr/bin/env python3
"""Freeze and evaluate locally reviewed PDF policy evidence and consultation behavior."""

from argparse import ArgumentParser
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
from statistics import median
import sys
from tempfile import TemporaryDirectory
import time
import unicodedata


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from pdf_policy_context import FOOTNOTE_LANE, LANES, TOKENIZER, TOP_K, PdfPolicyContext
from support_workbench.airline import fare_table, pdf_consultation as pdf
from support_workbench.airline.consultation_history import _reply
from support_workbench.airline.pdf_consultation import PdfConsultationLibrary
from support_workbench.airline.policy_index import PARENT_CHARACTER_BUDGET
from support_workbench.airline.postgres_pdf_corpus import copy_corpus


FIXTURES = {
    "original": Path(__file__).with_name("pdf_policy_holdout.json"),
    "footnote": Path(__file__).with_name("pdf_policy_footnote_holdout.json"),
    "transfer": Path(__file__).with_name("pdf_policy_footnote_transfer.json"),
}
CORPUS = ROOT / "runtime/airline-zh-pdf-20261125/pdf-consultation"
STATES = {"answer", "clarify", "no_answer", "out_of_scope", "version_unavailable"}
_UNCONFIRMED_PERCENT = re.compile(
    r"(?:无法|不能|尚不确定|尚不能)(?:确认|核定|判断)?(?:是否(?:为|是|按)?|是不是)(?:按|为)?\d{1,3}(?:\.\d+)?%"
)
SOURCES = (
    Path(__file__),
    Path(__file__).with_name("pdf_policy_context.py"),
    ROOT / "src/support_workbench/airline/policy_index.py",
    ROOT / "src/support_workbench/airline/pdf_consultation.py",
    ROOT / "src/support_workbench/airline/fare_table.py",
    ROOT / "src/support_workbench/airline/consultation_history.py",
    ROOT / "src/support_workbench/airline/postgres_pdf_corpus.py",
)


def require(condition, code):
    if not condition:
        raise ValueError(code)


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def digest(body):
    return hashlib.sha256(body).hexdigest()


def put(path, value):
    with path.open("xb") as handle:
        handle.write(encoded(value))


def compact(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def identity(block):
    return tuple(block[key] for key in ("source_id", "version", "page", "block_id"))


def evidence_match(block, label):
    excerpt = compact(block.get("text", block.get("excerpt", "")))
    return identity(block) == identity(label) and compact(label["snippet"]) in excerpt


def source_contract(context):
    return {
        "catalog_sha256": context.catalog_sha256,
        "active": context.catalog["active"],
        "documents": [value for _, value in sorted(context.documents.items())],
        "evidence_sha256": digest(encoded(context.items)),
        "source_sha256": {str(path.resolve().relative_to(ROOT)): digest(path.read_bytes()) for path in SOURCES},
    }


def version_isolation(corpus, context, lanes):
    """Register a private, identical-data historical version as a distractor."""
    source = fare_table.SOURCE_ID
    version = context.catalog["active"][source]
    archived = "offline-shadow-v0"
    active_doc = context.documents[source, version]
    query = "查模拟费率：经济舱自愿退票，起飞前48小时"
    with TemporaryDirectory(prefix="airline-pdf-rag-version-") as temporary:
        root = Path(temporary) / "corpus"
        copy_corpus(corpus, root)
        asset = root / source / version
        pdf.register_pdf(root, pdf=asset / "original.pdf", middle_json=asset / "middle.json",
                         source_id=source, version=archived, title=active_doc["title"], profile=active_doc["profile"],
                         expected_sha256=active_doc["pdf_sha256"], page_range=tuple(active_doc["page_range"]))
        catalog = pdf._load_catalog(root)
        catalog["active"][source] = version
        (root / "catalog.json").write_bytes(pdf._json_bytes(catalog))
        mixed = PdfPolicyContext(root)
        shadow_count = sum(item["source_id"] == source and item["version"] == archived for item in mixed.items)
        require(shadow_count > 0, "missing_version_probe_distractor")
        checks = {}
        for lane in lanes:
            ordinary = mixed.retrieve(lane, query)
            denied = mixed.retrieve(lane, query, requested_versions={source: archived})
            scoped = mixed.retrieve(lane, query, requested_versions={source: version})
            checks[lane] = {
                "ordinary_retrieval_excludes_inactive": bool(ordinary["items"]) and all(
                    item["version"] != archived for item in ordinary["items"]),
                "requested_inactive_rejected": denied["reason"] == "version_unavailable" and not denied["items"],
                "exact_active_scope": bool(scoped["items"]) and all(
                    (item["source_id"], item["version"]) == (source, version) for item in scoped["items"]),
            }
        require(all(all(test.values()) for test in checks.values()), "pdf_version_isolation_failed")
    return {"source_id": source, "active_version": version, "inactive_synthetic_version": archived,
            "inactive_evidence_items": shadow_count, "checks": checks}


def prepare(output, context, dataset, lanes):
    fixture_bytes = FIXTURES[dataset].read_bytes()
    fixture = json.loads(fixture_bytes)
    require(fixture["schema_version"] == 1 and fixture["catalog_sha256"] == context.catalog_sha256,
            "fixture_dataset_catalog_mismatch")
    inputs, labels = [], {}
    for case in fixture["cases"]:
        identifier = case["id"]
        require(identifier not in labels and bool(case.get("group")) and bool(case.get("category"))
                and 1 <= len(case["turns"]) <= 5, "invalid_case_identity_or_turns")
        messages, expectations = [], []
        for turn in case["turns"]:
            text = turn["question"]
            requested = turn.get("requested_versions", {})
            expected = turn["expected"]
            require(type(text) is str and 0 < len(text.strip()) <= 1024
                    and isinstance(requested, dict) and all(isinstance(key, str) and isinstance(value, str)
                                                           for key, value in requested.items()),
                    "invalid_case_input")
            evidence = expected.get("evidence", ())
            require(expected["outcome"] in STATES and all(
                any(evidence_match(block, item) for block in context.items)
                for item in (*evidence, *expected.get("allowed_context", ()))
            ),
                    f"invalid_source_annotation:{identifier}")
            require(expected["outcome"] != "answer" or bool(evidence), f"missing_answer_evidence:{identifier}")
            messages.append({"text": text, "requested_versions": requested})
            expectations.append(expected)
        inputs.append({**{key: case[key] for key in ("id", "group", "category")}, "turns": messages})
        labels[identifier] = {"rationale": case["rationale"], "turns": expectations}
    require(bool(inputs), "empty_holdout")
    output.mkdir(mode=0o700)
    put(output / "inputs.json", inputs)
    put(output / "expectations.json", labels)
    manifest = source_contract(context) | {
        "dataset": dataset,
        "dataset_id": fixture["dataset_id"],
        "annotation_status": fixture["annotation_status"],
        "fixture_sha256": digest(fixture_bytes),
        "inputs_sha256": digest((output / "inputs.json").read_bytes()),
        "expectations_sha256": digest((output / "expectations.json").read_bytes()),
        "lanes": list(lanes),
        "bm25": {"tokenizer": TOKENIZER, "top_k": TOP_K, "parent_character_budget": PARENT_CHARACTER_BUDGET,
                 "k1": "1.2", "b": "0.75"},
        "case_count": len(inputs),
        "group_count": len({item["group"] for item in inputs}),
        "scoring": {
            "matched_evidence": "Exact source, version, physical page, block ID and all normalized snippets.",
            "required_context": "Each annotated evidence item must appear in the supplied context.",
            "query": "All user messages in the same case; requested version carried across its turns.",
            "negative_evaluation": "Separate authorization/version gate, explicit host abstention and topical distractors.",
            "host_output": "Run real deterministic consultation logic separately from the three retrieval lanes.",
            "generation": "None; no generator receives references or labels.",
        },
    }
    put(output / "manifest.json", manifest)
    return {"status": "prepared", "cases": len(inputs), "groups": manifest["group_count"]}


def collect(inputs, context, library, lanes=LANES):
    transcripts = []
    for case in inputs:
        pending, spoken, requested, steps = None, [], {}, []
        for turn in case["turns"]:
            spoken.append(turn["text"])
            requested.update(turn["requested_versions"])
            query = "\n".join(spoken)
            retrieved = {}
            for lane in lanes:
                began = time.perf_counter_ns()
                result = context.retrieve(lane, query, requested_versions=requested, user_turns=spoken)
                elapsed = (time.perf_counter_ns() - began) / 1_000_000
                retrieved[lane] = {**result, "retrieval_ms": round(elapsed, 6)}
            require(retrieved["fixed_bm25"]["ranked_hits"] == retrieved["table_continuation"]["ranked_hits"],
                    "bm25_original_ranking_changed")
            if FOOTNOTE_LANE in retrieved:
                require(retrieved[FOOTNOTE_LANE]["ranked_hits"] == retrieved["fixed_bm25"]["ranked_hits"],
                        "footnote_lane_changed_bm25_rank")
            host = _reply(library, turn["text"], pending)
            pending = host.get("pending", pending)
            steps.append({"retrieval_query": query, "requested_versions": dict(requested),
                          "lanes": retrieved, "host": host, "host_pending": pending})
        transcripts.append({**{key: case[key] for key in ("id", "group", "category")}, "turns": steps})
    return transcripts


def pick_matches(items, labels):
    return [index for index, label in enumerate(labels) if any(evidence_match(item, label) for item in items)]


def score_context(result, active, requirement):
    labels = requirement.get("evidence", [])
    matched = pick_matches(result["items"], labels)
    outside = [item["evidence_id"] for item in result["items"] if active.get(item["source_id"]) != item["version"]]
    blocked = result["reason"] == "version_unavailable" and not result["items"]
    target = {label["source_id"] for label in labels}
    supplemental = {item["row_evidence_id"] for item in result.get("footnote_backfill", [])}
    correct_links = sum(
        any(evidence_match(block, label) for label in labels)
        for block in result["items"] if block["evidence_id"] in supplemental
    )
    return {
        "required": len(labels), "matched": len(matched), "matched_indices": matched,
        "complete": len(matched) == len(labels) and not outside if labels else None,
        "blocked": blocked,
        "wrong_version_items": outside,
        "off_target_items": sum(item["source_id"] not in target for item in result["items"]) if target else None,
        "retrieved_any": bool(result["items"]),
        "context_characters": result["context_characters"],
        "retrieval_ms": result["retrieval_ms"],
        "recovered_rows": len(supplemental),
        "recovered_rows_matching_evidence": correct_links,
    }


def score_host(step, active, requirement):
    response = step["host"]
    citations = response["citations"]
    pending = response.get("pending")
    text = compact(response["answer"])
    expected = requirement["outcome"]
    allowed = requirement.get("allowed_context", [])
    allowed_only = bool(allowed) and all(any(evidence_match(citation, item) for item in allowed)
                                        for citation in citations)
    states_limit = bool(re.search(r"未列出|无法核定|无法确认是否|费率需要另行核对|无确切费率|不能.*计价", text))
    outcome = ("version_unavailable" if response.get("reason") == "version_unavailable" else
               "clarify" if pending else "abstain" if not citations or (allowed_only and states_limit) else "answer")
    if outcome == "answer" and expected == "out_of_scope" and not re.search(r"模拟费率为\d{1,3}%", text):
        # Citing the expected applicability note can support a refusal.
        if re.search(r"不适用|只适用于|需要另行核对", text):
            outcome = "abstain"
    compatible = outcome == expected or (outcome == "abstain" and expected in {"no_answer", "out_of_scope"})
    labels = requirement.get("evidence", [])
    matched = pick_matches(citations, labels)
    terms = requirement.get("answer_contains", [])
    missing_words = [term for term in terms if compact(term) not in text]
    facts = requirement.get("facts", {})
    rate = facts.get("rate_percent")
    fees = re.findall(r"模拟费率为(\d{1,3})%", text)
    scope = set((item["source_id"], item["version"]) for item in labels)
    if "source_scope" in requirement:
        source_scope = requirement["source_scope"]
        scope.add((source_scope["source_id"], source_scope["version"]))
    unexpected = [
        {"source_id": item["source_id"], "version": item["version"], "block_id": item["block_id"]}
        for item in citations if active.get(item["source_id"]) != item["version"]
        or scope and (item["source_id"], item["version"]) not in scope
        or allowed and not any(evidence_match(item, label) for label in allowed)
    ]
    checks = {
        "outcome": compatible, "required_evidence": len(matched) == len(labels),
        "active_and_expected_sources": not unexpected, "answer_terms": not missing_words,
        "clarification_fields": requirement.get("missing", []) == (pending or {}).get("missing", []),
        "fare_value": (fees == [str(rate)] if rate is not None else not fees),
    }
    if rate is not None:
        cabin_operation = fare_table._CABIN[facts["cabin"]] + "自愿" + fare_table._OPERATION[facts["operation"]]
        hour_label = f'{facts["hours"]:g}'
        conditions = f'{cabin_operation}，距计划起飞 {hour_label} 小时属于时段 {facts["band"]}'
        checks["fare_conditions"] = compact(conditions) in text and "仅用于演示" in text
    if facts.get("exact_rate_available") is False:
        checks["explicit_rate_boundary"] = states_limit and not re.search(
            r"\d(?:\.\d+)?%", _UNCONFIRMED_PERCENT.sub("", text))
    if expected == "no_answer":
        checks["explicit_answer_boundary"] = states_limit or text in {
            compact(pdf._NO_ANSWER), "这份资料的所查条款超出已核对的咨询范围。",
        }
    return {
        "passed": all(checks.values()), "checks": checks, "outcome": outcome,
        "matched_indices": matched, "unexpected_citations": unexpected,
        "missing_answer_terms": missing_words, "fee_percent_claims": fees,
    }


def summarize(scored, lane_names):
    turns = [turn for case in scored for turn in case["turns"]]
    positive = [turn for turn in turns if turn["state"] == "answer"]
    fare = [turn for turn in positive if turn["category"] in {"table_boundary", "clarification"}]
    version = [turn for turn in turns if turn["state"] == "version_unavailable" and turn["requested_versions"]]
    groups = sorted({case["category"] for case in scored})
    lanes = {}
    for lane in lane_names:
        rows = [turn["lanes"][lane] for turn in turns]
        hits = [turn["lanes"][lane] for turn in positive]
        fare_hits = [turn["lanes"][lane] for turn in fare]
        lanes[lane] = {
            "complete_evidence_turns": sum(row["complete"] for row in hits),
            "required_evidence_items": sum(row["required"] for row in hits),
            "matched_evidence_items": sum(row["matched"] for row in hits),
            "median_context_characters": median(row["context_characters"] for row in hits),
            "mean_context_characters": round(sum(row["context_characters"] for row in hits) / len(hits), 2),
            "fare_complete_evidence_turns": sum(row["complete"] for row in fare_hits),
            "median_retrieval_ms": round(median(row["retrieval_ms"] for row in rows), 6),
            "wrong_version_items": sum(len(row["wrong_version_items"]) for row in rows),
            "explicit_version_turns_blocked": sum(turn["lanes"][lane]["blocked"] for turn in version),
            "no_answer_turns_with_context": sum(turn["lanes"][lane]["retrieved_any"] for turn in turns
                                                if turn["state"] in {"no_answer", "out_of_scope"}),
            "recovered_fare_rows": sum(row["recovered_rows"] for row in rows),
            "recovered_rows_matching_evidence": sum(row["recovered_rows_matching_evidence"] for row in hits),
            "recovered_rows_in_non_answer_turns": sum(turn["lanes"][lane]["recovered_rows"] for turn in turns
                                                       if turn["state"] != "answer"),
        }
    return {
        "case_count": len(scored), "turn_count": len(turns), "answer_turns": len(positive),
        "fare_answer_turns": len(fare),
        "explicit_version_turns": len(version), "by_expected_state": dict(Counter(turn["state"] for turn in turns)),
        "lanes": lanes,
        "by_category": {category: {
            "cases": sum(case["category"] == category for case in scored),
            "answer_turns": sum(turn["category"] == category for turn in positive),
            "complete_evidence_turns": {lane: sum(turn["lanes"][lane]["complete"] for turn in positive
                                                if turn["category"] == category) for lane in lane_names},
            "host_failed_turns": sum(not turn["host"]["passed"] for turn in turns if turn["category"] == category),
        } for category in groups},
        "host": {
            "passed_turns": sum(turn["host"]["passed"] for turn in turns),
            "passed_cases": sum(all(turn["host"]["passed"] for turn in case["turns"]) for case in scored),
            "failed_turns": [{"id": turn["id"], "index": turn["index"], "category": turn["category"],
                              "failed_checks": [name for name, passed in turn["host"]["checks"].items() if not passed]}
                             for turn in turns if not turn["host"]["passed"]],
        },
    }


def run(output, context, corpus):
    manifest = json.loads((output / "manifest.json").read_bytes())
    contract = source_contract(context)
    require(all(manifest[key] == value for key, value in contract.items()), "frozen_source_or_corpus_changed")
    dataset = manifest["dataset"]
    lanes = tuple(manifest["lanes"])
    require(dataset in FIXTURES and manifest["fixture_sha256"] == digest(FIXTURES[dataset].read_bytes()),
            "frozen_fixture_changed")
    require(lanes in (LANES, (*LANES, FOOTNOTE_LANE)), "invalid_frozen_lanes")
    require(not (output / "traces.json").exists(), "replay_output_already_written")
    inputs = (output / "inputs.json").read_bytes()
    expected = (output / "expectations.json").read_bytes()
    require(digest(inputs) == manifest["inputs_sha256"]
            and digest(expected) == manifest["expectations_sha256"], "frozen_questions_or_labels_changed")
    probe = version_isolation(corpus, context, lanes)
    transcripts = collect(json.loads(inputs), context, PdfConsultationLibrary(corpus), lanes)
    put(output / "traces.json", transcripts)
    labels = json.loads(expected)
    active = context.catalog["active"]
    scored = []
    for case in transcripts:
        results = []
        for index, (step, requirement) in enumerate(zip(case["turns"], labels[case["id"]]["turns"], strict=True), 1):
            results.append({"id": case["id"], "index": index, "category": case["category"],
                            "state": requirement["outcome"], "requested_versions": step["requested_versions"],
                            "lanes": {lane: score_context(step["lanes"][lane], active, requirement) for lane in lanes},
                            "host": score_host(step, active, requirement)})
        scored.append({**{key: case[key] for key in ("id", "group", "category")}, "turns": results})
    put(output / "case_scores.json", scored)
    require(source_contract(PdfPolicyContext(corpus)) == contract, "source_or_corpus_changed_during_run")
    report = summarize(scored, lanes) | {
        "status": "measured", "dataset_id": manifest["dataset_id"], "human_review_status": "pending",
        "catalog_sha256": context.catalog_sha256,
        "manifest_sha256": digest((output / "manifest.json").read_bytes()),
        "traces_sha256": digest((output / "traces.json").read_bytes()),
        "scores_sha256": digest((output / "case_scores.json").read_bytes()),
        "version_isolation_probe": probe,
        "real_model_calls": 0, "real_model_quality": None,
    }
    put(output / "report.json", report)
    return report


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, default=CORPUS)
    parser.add_argument("--dataset", choices=tuple(FIXTURES))
    parser.add_argument("--with-footnote-backfill", action="store_true")
    args = parser.parse_args()
    output = (ROOT / args.output).absolute()
    require(output.parent == ROOT / "evidence" and output.name.startswith("airline-pdf-rag-")
            and not output.is_symlink(), "invalid_pdf_rag_evidence_path")
    corpus = (ROOT / args.corpus).absolute()
    context = PdfPolicyContext(corpus)
    if args.command == "prepare":
        lanes = (*LANES, FOOTNOTE_LANE) if args.with_footnote_backfill else LANES
        result = prepare(output, context, args.dataset or "original", lanes)
    else:
        require(args.dataset is None and not args.with_footnote_backfill, "run_uses_frozen_dataset_and_lanes")
        result = run(output, context, corpus)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
