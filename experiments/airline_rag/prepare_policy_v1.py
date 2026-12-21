#!/usr/bin/env python3
"""Build an inactive v1 candidate without mutating frozen v0 or its baselines.

Standard-library offline preparation only. Reuses the frozen v0 preparer's pure
source/offset/sample functions. Merges heading-only children forward, retaining
exact source coverage. Existing outputs are never overwritten; --check is read
only. A first build writes its own separate preparation-check evidence.
"""

from __future__ import annotations

from copy import deepcopy
import argparse
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path(__file__).resolve()
BASE_SCRIPT = ROOT / "experiments/airline_rag/prepare_policy.py"
EXPECTED_BASE_SCRIPT_SHA = "b2d38ab904205ba3fd721ac42fabf8d17b74fcb152f25d7e0200be4c71b69cf1"
OUTPUT = ROOT / "data/candidates/airline-rag-v1"
V0 = ROOT / "data/candidates/airline-rag-v0"
AUDIT = ROOT / "evidence/airline-rag-baseline-20261114/annotation-audit.json"
CHECK_EVIDENCE = ROOT / "evidence/airline-rag-v1-20261114/preparation-check.json"
FACT_FILE = "review-only/fact-groups.json"
VERSION = "v1"

_spec = importlib.util.spec_from_file_location("_frozen_airline_policy_preparer_v0", BASE_SCRIPT)
if _spec is None or _spec.loader is None:
    raise ImportError("frozen_v0_preparer_unavailable")
base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(base)
require = base.require
sha = base.sha


def heading_only(text: str) -> bool:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return bool(lines) and all(re.fullmatch(r"#{1,6}\s+.+", line) for line in lines)


def merge_heading_children(text: str, children: list[dict]) -> tuple[list[dict], list[dict]]:
    merged = []
    operations = []
    index = 0
    while index < len(children):
        current = children[index]
        if not heading_only(current["text"]):
            merged.append(deepcopy(current))
            index += 1
            continue
        require(index + 1 < len(children), "heading_without_following_body")
        following = children[index + 1]
        require(not heading_only(following["text"]), "consecutive_heading_only_children_need_review")
        require(current["parent_evidence_id"] == following["parent_evidence_id"], "heading_merge_would_cross_parent")
        require(current["char_end"] == following["char_start"], "heading_and_body_not_contiguous")
        start, end = current["char_start"], following["char_end"]
        require(end - start <= base.CHILD_LIMIT, "heading_body_merge_exceeds_child_limit")
        record = base.make_record(text, "child", start, end, following["title_path"], current["parent_evidence_id"])
        merged.append(record)
        operations.append({
            "old_evidence_ids": [current["evidence_id"], following["evidence_id"]],
            "new_evidence_id": record["evidence_id"],
            "parent_evidence_id": record["parent_evidence_id"],
            "character_lengths_before": [len(current["text"]), len(following["text"])],
            "character_length_after": len(record["text"]),
            "operation": "concatenate_original_heading_and_next_body_without_added_text",
        })
        index += 2
    return merged, operations


def anchor_at_line(text: str, number: int, parents: list[dict], children: list[dict]) -> dict:
    lines = text.splitlines(keepends=True)
    require(type(number) is int and 1 <= number <= len(lines), "audit_line_out_of_source")
    start = sum(len(line) for line in lines[:number - 1])
    end = start + len(lines[number - 1].rstrip("\r\n"))
    require(start < end, "audit_anchor_is_blank_line")
    parent = [p for p in parents if p["char_start"] <= start < end <= p["char_end"]]
    require(len(parent) == 1, "audit_line_crosses_parent")
    return {
        "source_id": base.SOURCE_ID,
        "parent_evidence_id": parent[0]["evidence_id"],
        "overlapping_child_evidence_ids": [c["evidence_id"] for c in children if c["char_start"] < end and start < c["char_end"]],
        **base.location(text, start, end),
        "quote": text[start:end],
    }


def make_fact_groups(text: str, parents: list[dict], children: list[dict], annotations: list[dict]) -> dict:
    audit = json.loads(AUDIT.read_bytes())
    require(audit["reviewer"] == "AI" and audit["review_status"] == "human_pending", "unexpected_annotation_audit_status")
    require(audit["human_approved"] is False and audit["independent_gold"] is False, "audit_must_remain_unapproved")
    for relative, expected_sha in audit["inputs"].items():
        require(sha((ROOT / relative).read_bytes()) == expected_sha, "annotation_audit_input_mismatch:" + relative)
    annotations_by_family = {}
    for row in annotations:
        annotations_by_family.setdefault(row["family_id"], []).append(row)
    families = []
    for family in audit["families"]:
        rows = annotations_by_family[family["family_id"]]
        require(set(family["case_ids"]) == {row["case_id"] for row in rows}, "audit_case_family_mismatch")
        answerable = rows[0]["answerability"] == "supported_by_benchmark_policy"
        groups = []
        for index, fact in enumerate(family["essential_fact_groups"], 1):
            line_numbers = fact["source_lines"]
            require(bool(line_numbers) == answerable, "fact_group_answerability_mismatch")
            groups.append({
                "fact_group_id": f"{family['family_id']}:{index:02d}",
                "proposed_fact": fact["fact"],
                "source_lines": line_numbers,
                "proposed_support_alternatives": [
                    {"all_of_anchors": [anchor_at_line(text, number, parents, children) for number in line_numbers]}
                ] if line_numbers else [],
                "basis": fact.get("basis", "source-grounded AI proposal from frozen annotation audit"),
            })
        families.append({
            "family_id": family["family_id"],
            "case_ids": family["case_ids"],
            "human_review_status": "human_pending",
            "answerability": rows[0]["answerability"],
            "evaluation_branch": "answerable_source_support" if answerable else "no_answer_source_scope",
            "proposed_essential_fact_groups": groups,
            "proposed_optional_context_anchors": [anchor_at_line(text, n, parents, children) for n in family.get("optional_context_lines", [])],
            "proposed_corroborating_eligibility_anchors": [anchor_at_line(text, n, parents, children) for n in family.get("corroborating_eligibility_lines", [])],
            "optional_context_reason": family.get("optional_context_reason"),
            "pending_questions": family.get("pending_questions", []),
            "proposed_scoring_refinements": family.get("corrections", []),
        })
    require(len(families) == 8, "unexpected_fact_family_count")
    return {
        "schema_version": 1,
        "candidate_version": VERSION,
        "policy_version": base.POLICY_VERSION,
        "source_sha256": base.SOURCE_SHA,
        "origin": "synthetic_ai_authored",
        "human_review_status": "human_pending",
        "human_approved": False,
        "independent_gold": False,
        "formal_scoring_authorized": False,
        "original_proposed_annotations_semantics_unchanged": True,
        "based_on_audit": str(AUDIT.relative_to(ROOT)),
        "audit_sha256": sha(AUDIT.read_bytes()),
        "purpose": "Reviewer-only proposals separating essential facts, corroboration and no-answer branches; not a new approved rubric or model input.",
        "scoring_cautions": [
            "All classifications remain AI proposals pending human review.",
            "Equivalent source support may be accepted after review; listed alternatives are not exhaustive.",
            "Original proposed-anchor coverage is not the same as essential-fact coverage.",
            "No-answer cases have no relevant evidence set; do not include them in answerable Recall/MRR denominators or require empty lexical hits.",
            "Prior identical-action consent may need verification; do not invent a policy rule that every earlier valid consent is discarded.",
        ],
        "families": families,
    }


def semantic_annotations(rows: list[dict]) -> list[dict]:
    comparable = deepcopy(rows)
    for row in comparable:
        for anchor in row["proposed_required_source_anchors"]:
            anchor.pop("overlapping_child_evidence_ids", None)
    return comparable


def validate_v1(source: bytes, parents: list[dict], children: list[dict], inputs: list[dict], annotations: list[dict], original_children: list[dict], operations: list[dict], facts: dict) -> dict:
    validation = base.validate(source, parents, children, inputs, annotations)
    require(base.jsonl_bytes(parents) == (V0 / base.PARENTS_FILE).read_bytes(), "frozen_parent_records_changed")
    require(base.jsonl_bytes(inputs) == (V0 / base.INPUT_FILE).read_bytes(), "frozen_questions_changed")
    old_annotations = base.read_jsonl((V0 / base.REVIEW_FILE).read_bytes())
    require(semantic_annotations(old_annotations) == semantic_annotations(annotations), "proposed_answer_semantics_changed")
    require(not any(heading_only(c["text"]) for c in children), "heading_only_child_remains")
    require(len(children) == len(original_children) - len(operations), "unexpected_child_count_change")
    mappings_checked = 0
    for row in annotations:
        require(row["origin"] == "synthetic_ai_authored", "incorrect_sample_authorship")
        for anchor in row["proposed_required_source_anchors"]:
            expected = [c["evidence_id"] for c in children if c["char_start"] < anchor["char_end"] and anchor["char_start"] < c["char_end"]]
            require(anchor["overlapping_child_evidence_ids"] == expected, "stale_annotation_child_mapping")
            mappings_checked += 1
    fact_anchor_count = 0
    for family in facts["families"]:
        anchors = family["proposed_optional_context_anchors"] + family["proposed_corroborating_eligibility_anchors"]
        for fact in family["proposed_essential_fact_groups"]:
            for alternative in fact["proposed_support_alternatives"]:
                require(alternative["all_of_anchors"], "empty_all_of_support_is_not_valid")
                anchors += alternative["all_of_anchors"]
        for anchor in anchors:
            start, end = anchor["char_start"], anchor["char_end"]
            require(source.decode("utf-8")[start:end] == anchor["quote"], "fact_group_quote_mismatch")
            require(source[anchor["utf8_byte_start"]:anchor["utf8_byte_end"]].decode("utf-8") == anchor["quote"], "fact_group_byte_mismatch")
            require(anchor["overlapping_child_evidence_ids"] == [c["evidence_id"] for c in children if c["char_start"] < end and start < c["char_end"]], "stale_fact_group_child_mapping")
            fact_anchor_count += 1
    return {
        **validation,
        "candidate_version": VERSION,
        "policy_version": base.POLICY_VERSION,
        "previous_candidate": "data/candidates/airline-rag-v0",
        "previous_child_count": len(original_children),
        "heading_only_children_before": sum(heading_only(c["text"]) for c in original_children),
        "heading_only_children_after": 0,
        "heading_forward_merges": operations,
        "parent_records_byte_identical_to_v0": True,
        "policy_original_byte_identical_to_v0": source == (V0 / base.SOURCE_COPY).read_bytes(),
        "questions_byte_identical_to_v0": True,
        "proposed_answer_and_anchor_meanings_unchanged": True,
        "annotation_child_mappings_recomputed_and_checked": mappings_checked,
        "proposed_fact_groups": sum(len(f["proposed_essential_fact_groups"]) for f in facts["families"]),
        "proposed_fact_group_source_anchor_occurrences": fact_anchor_count,
        "fact_groups_human_pending": True,
        "formal_quality_scores_computed": False,
        "no_answer_cases_not_given_fabricated_source_support": True,
    }


def readme(validation: dict) -> bytes:
    return f"""# 航空政策 RAG 离线候选 v1

2026-11-14（Asia/Shanghai）。candidate_version=v1，candidate_only，未激活；独立于policy_version。仅标准库准备，不运行应用、上游工具、模型、embedding或网络。

## 与 v0 的唯一分片差异

冻结的 v0 和旧基线不改。v0有14个子片段，其中 `## Domain Basic` 独占17字符且没有正文；v1将它与同父章的后续User正文321字符连续合为338字符，子片段14→13。其余子片段不变；6个父章节逐字不变，原文仍连续覆盖、无重叠，最大子片段{validation['maximum_child_characters']}字符，严格不超过900。不得据此预称检索改善。

原政策仍为{validation['source_characters']}字符／UTF-8字节，SHA256 `{base.SOURCE_SHA}`，来源 `sierra-research/tau2-bench@{base.COMMIT}`。policy_version仍为 `{base.POLICY_VERSION}`。MIT原许可保留在 `source/LICENSE`。authority_kind=benchmark_policy，不代表真实航司现行条款。

模拟场景时钟 `{base.SCENARIO_CLOCK}` 不是政策生效日期，不平移至今天、不推定已失效；effective_from/to仍未知。字符偏移为从0开始的Unicode code point半开区间；UTF-8字节偏移另计；行号从1开始、两端包含。新子片段ID随源SHA及区间确定，合并前两个ID由新ID替代；所有锚点的子片段映射已重新计算。

## 文件与使用边界

| 文件 | 用途 |
|---|---|
| `source/policy.md` / `source/LICENSE` | 逐字原件及许可；不是自动全文模型输入。 |
| `corpus/parents.jsonl` / `corpus/children.jsonl` | 6父章、13子片段；唯一候选索引白名单，父子层级不可当作无区别重复文档。 |
| `development/inputs.jsonl` | 原16条中英问题逐字保留；仅input可进入模型消息，case_id只作内部关联。 |
| `review-only/annotations.jsonl` | 保留原拟答案/原文锚点语义，仅重新计算子块映射。 |
| `review-only/fact-groups.json` | 基于既有AI审阅的必要事实/可选佐证/无答案分支建议；不是已批准的新版金标。 |
| `manifest.json` / `validation.json` | 来源、脚本依赖、分片变更、产物摘要及静态检查。 |

全部16条问题由AI起草，仍为synthetic_ai_authored、development、human_pending；8个问题族中的中英文不是16个独立业务场景。没有人工批准金标、独立验收集或真实模型成绩。review-only、问题和本说明均不得递归加入索引。

原17个不同来源锚点并不等于17个独立必需事实。fact-groups保留第128行作为乘客人数限制的可选佐证，第147行作为保险取消的佐证；必要事实分组仍待人工复核。无答案问题没有相关证据集合，不应放入可回答样本Recall/MRR分母，也不要求词法检索必须空命中。拟评分还须允许等价证据，不得将列出的锚点冒充唯一检索轨迹。

本轮没有运行v1检索评测；后续比较要冻结查询/算法/参数和oracle处理，分别展示分片变化与评分口径变化，不把放宽评分当作检索提升。固定RAG与Agent共用政策、权限、检索配置；仅7.7KB单文档仍不能证明向量或重排收益。后续可另做全文上下文对照，但不能预先向这份输入注入全文并称为检索结果。

政策问答不授权办理；更新前明确确认规则不等于可信确认令牌。真实航司政策与模拟执行政策仍须隔离。现有4次模型/6次工具及请求累计预算不因RAG放宽；无额外路由、翻译、总结或隐藏模型调用。

## 首次准备与只读复核

```sh
python -B experiments/airline_rag/prepare_policy_v1.py
python -B experiments/airline_rag/prepare_policy_v1.py --check
```

脚本复用并校验冻结v0纯函数及产物；首次运行拒绝已存在输出，同时写独立 `evidence/airline-rag-v1-20261114/preparation-check.json`。--check只读，不修改候选或证据。旧prepare_policy.py、retrieval.py、run_baseline.py及旧evidence均不修改；不得拿旧run-manifest声称已验证v1，后续需要独立评测入口/证据。
""".encode("utf-8")


def dependencies() -> dict[str, str]:
    paths = [BASE_SCRIPT, ROOT / "experiments/airline_rag/retrieval.py", ROOT / "experiments/airline_rag/run_baseline.py", V0 / "manifest.json", AUDIT]
    return {str(path.relative_to(ROOT)): sha(path.read_bytes()) for path in paths}


def build() -> tuple[dict[str, bytes], dict]:
    require(sha(BASE_SCRIPT.read_bytes()) == EXPECTED_BASE_SCRIPT_SHA, "frozen_v0_preparation_script_changed")
    base.check_existing()  # Read-only; verifies the complete frozen v0 package.
    source, text, license_data, provenance = base.load_source()
    parents, old_children = base.make_corpus(text)
    require(base.jsonl_bytes(old_children) == (V0 / base.CHILDREN_FILE).read_bytes(), "v0_children_do_not_match_frozen_builder")
    children, operations = merge_heading_children(text, old_children)
    inputs, annotations = base.make_samples(text, parents, children)
    facts = make_fact_groups(text, parents, children, annotations)
    validation = validate_v1(source, parents, children, inputs, annotations, old_children, operations, facts)
    require(validation["policy_original_byte_identical_to_v0"], "policy_original_changed")
    payload = {
        base.SOURCE_COPY: source,
        base.LICENSE_COPY: license_data,
        base.PARENTS_FILE: base.jsonl_bytes(parents),
        base.CHILDREN_FILE: base.jsonl_bytes(children),
        base.INPUT_FILE: base.jsonl_bytes(inputs),
        base.REVIEW_FILE: base.jsonl_bytes(annotations),
        FACT_FILE: base.json_bytes(facts),
        "README.md": readme(validation),
        "validation.json": base.json_bytes(validation),
    }
    manifest = {
        "created_date": base.CREATED_DATE,
        "timezone": "Asia/Shanghai",
        **provenance,
        **base.common_metadata(),
        "candidate_version": VERSION,
        "previous_candidate": "data/candidates/airline-rag-v0",
        "preparation_script": str(SCRIPT.relative_to(ROOT)),
        "preparation_script_sha256": sha(SCRIPT.read_bytes()),
        "frozen_source_dependency_sha256": dependencies(),
        "index_file_allowlist": [base.PARENTS_FILE, base.CHILDREN_FILE],
        "model_input_file": base.INPUT_FILE,
        "internal_association_key": "case_id",
        "model_message_field": "input",
        "review_only_files_never_index": [base.REVIEW_FILE, FACT_FILE],
        "case_metadata": {"split": "development", "origin": "synthetic_ai_authored", "human_review_status": "human_pending", "independent_acceptance_set": False},
        "chunking": {"base_policy": "frozen_v0", "change": "merge heading-only child forward with next body in same parent", "maximum_child_characters": base.CHILD_LIMIT, "parent_limit_exclusive": base.PARENT_LIMIT_EXCLUSIVE, "overlap_characters": 0, "operations": operations},
        "files": {name: {"bytes": len(data), "sha256": sha(data)} for name, data in sorted(payload.items())},
        "manifest_self_hash_included": False,
        "validation_scope": validation["validation_scope"],
    }
    payload["manifest.json"] = base.json_bytes(manifest)
    return payload, validation


def check_existing() -> dict:
    require(OUTPUT.is_dir() and not OUTPUT.is_symlink(), "candidate_output_missing_or_symlink")
    expected, validation = build()
    require(not any(p.is_symlink() for p in OUTPUT.rglob("*")), "candidate_symlink_not_allowed")
    names = {str(p.relative_to(OUTPUT)) for p in OUTPUT.rglob("*") if p.is_file()}
    require(names == set(expected), "unexpected_or_missing_v1_candidate_files")
    for name, content in expected.items():
        require((OUTPUT / name).read_bytes() == content, "v1_artifact_mismatch:" + name)
    persisted = validate_v1(
        (OUTPUT / base.SOURCE_COPY).read_bytes(),
        base.read_jsonl((OUTPUT / base.PARENTS_FILE).read_bytes()),
        base.read_jsonl((OUTPUT / base.CHILDREN_FILE).read_bytes()),
        base.read_jsonl((OUTPUT / base.INPUT_FILE).read_bytes()),
        base.read_jsonl((OUTPUT / base.REVIEW_FILE).read_bytes()),
        base.read_jsonl((V0 / base.CHILDREN_FILE).read_bytes()),
        validation["heading_forward_merges"],
        json.loads((OUTPUT / FACT_FILE).read_bytes()),
    )
    require(persisted == validation, "persisted_v1_validation_mismatch")
    return validation


def protected_snapshot() -> dict[str, str]:
    files = {BASE_SCRIPT, ROOT / "experiments/airline_rag/retrieval.py", ROOT / "experiments/airline_rag/run_baseline.py"}
    for directory in [V0, ROOT / "evidence/airline-rag-baseline-20261114", ROOT / "evidence/airline-rag-preparation-20261114"]:
        files.update(p for p in directory.rglob("*") if p.is_file())
    return {str(path.relative_to(ROOT)): sha(path.read_bytes()) for path in sorted(files)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="read-only source and v1 artifact validation")
    args = parser.parse_args()
    if args.check:
        validation = check_existing()
        action = "read_only_check"
    else:
        require(not OUTPUT.exists() and not OUTPUT.is_symlink(), "refusing_to_overwrite_existing_candidate")
        require(not CHECK_EVIDENCE.exists(), "refusing_to_overwrite_preparation_evidence")
        before = protected_snapshot()
        payload, _ = build()
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.mkdir(exist_ok=False)
        for name, content in payload.items():
            target = OUTPUT / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(content)
            if name.startswith("review-only/"):
                target.chmod(0o600)
        validation = check_existing()
        candidate_hashes = {str(p.relative_to(OUTPUT)): sha(p.read_bytes()) for p in OUTPUT.rglob("*") if p.is_file()}
        refusal = subprocess.run([sys.executable, "-B", str(SCRIPT)], capture_output=True, text=True, timeout=20)
        require(refusal.returncode != 0 and "refusing_to_overwrite_existing_candidate" in refusal.stderr, "overwrite_refusal_check_failed")
        require(candidate_hashes == {str(p.relative_to(OUTPUT)): sha(p.read_bytes()) for p in OUTPUT.rglob("*") if p.is_file()}, "overwrite_refusal_changed_candidate")
        after = protected_snapshot()
        require(before == after, "frozen_files_changed")
        evidence = {
            "date": base.CREATED_DATE,
            "timezone": "Asia/Shanghai",
            "action": "prepared_inactive_v1_candidate",
            "script": str(SCRIPT.relative_to(ROOT)),
            "script_sha256": sha(SCRIPT.read_bytes()),
            "candidate": str(OUTPUT.relative_to(ROOT)),
            "candidate_manifest_sha256": sha((OUTPUT / "manifest.json").read_bytes()),
            "static_validation": validation,
            "read_only_check_passed": True,
            "overwrite_refused": True,
            "candidate_hashes_unchanged_by_refusal": True,
            "frozen_files_unchanged": True,
            "frozen_file_count": len(before),
            "protected_sha256_before": before,
            "protected_sha256_after": after,
            "candidate_file_sha256": candidate_hashes,
            "network_calls": 0,
            "model_or_embedding_calls": 0,
            "upstream_code_executed": False,
            "application_sources_changed": False,
            "candidate_activated": False,
        }
        CHECK_EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
        with CHECK_EVIDENCE.open("xb") as stream:
            stream.write(base.json_bytes(evidence))
        action = "prepared_inactive_candidate"
    print(json.dumps({"action": action, "output": str(OUTPUT.relative_to(ROOT)), **validation}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
