#!/usr/bin/env python3
"""Prepare an inactive, source-grounded airline policy RAG development candidate.

Standard library only. Reads a previously captured local snapshot; never imports
the application/upstream package, contacts a network, or invokes a model. Running
without --check refuses to overwrite any existing candidate output directory.
"""

from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter
import hashlib
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "data/candidates/airline-rag-v0"
CAPTURE = ROOT / "evidence/data-first-audit-20261114/capture-manifest.json"
SOURCE_REL = "reference/data-first-audit-20261114/tau/data/tau2/domains/airline/policy.md"
LICENSE_REL = "reference/data-first-audit-20261114/tau/LICENSE"
COMMIT = "c06b07dd7c4d4ec61ba6ff9bcdf0b15dd7ef36d4"
SOURCE_SHA = "10dc0525421521208be39cee235bba84a16e2bcba9899eb93d92cd81d2f62fc4"
SOURCE_ID = "tau-airline-policy-" + SOURCE_SHA[:20]
POLICY_VERSION = "tau-airline-" + COMMIT[:12] + "-" + SOURCE_SHA[:12]
SCENARIO_CLOCK = "2024-05-15 15:00:00 EST"
CHILD_LIMIT = 900
PARENT_LIMIT_EXCLUSIVE = 6000
CREATED_DATE = "2026-11-14"
PARENTS_FILE = "corpus/parents.jsonl"
CHILDREN_FILE = "corpus/children.jsonl"
INPUT_FILE = "development/inputs.jsonl"
REVIEW_FILE = "review-only/annotations.jsonl"
SOURCE_COPY = "source/policy.md"
LICENSE_COPY = "source/LICENSE"


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def jsonl_bytes(rows: list[dict]) -> bytes:
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode("utf-8")


def read_jsonl(data: bytes) -> list[dict]:
    return [json.loads(line) for line in data.decode("utf-8").splitlines() if line]


def load_source() -> tuple[bytes, str, bytes, dict]:
    capture_data = CAPTURE.read_bytes()
    capture = json.loads(capture_data)
    require(capture["upstream_revisions"]["tau2-bench"] == COMMIT, "capture_commit_mismatch")
    captured = {row["path"]: row for row in capture["files"] if row["result"] == "captured"}
    provenance = {}
    contents = {}
    for relative in (SOURCE_REL, LICENSE_REL):
        row = captured[relative]
        data = (ROOT / relative).read_bytes()
        require(len(data) == row["bytes"], "captured_size_mismatch:" + relative)
        require(sha(data) == row["sha256"], "captured_sha_mismatch:" + relative)
        require("/" + COMMIT + "/" in row["url"], "unpinned_captured_url:" + relative)
        provenance[relative] = {key: row[key] for key in ("url", "bytes", "sha256")}
        contents[relative] = data
    require(sha(contents[SOURCE_REL]) == SOURCE_SHA, "unexpected_policy_revision")
    text = contents[SOURCE_REL].decode("utf-8", errors="strict")
    require("The current time is " + SCENARIO_CLOCK + "." in text, "scenario_clock_mismatch")
    require(b"MIT License" in contents[LICENSE_REL], "license_not_mit")
    return contents[SOURCE_REL], text, contents[LICENSE_REL], {
        "snapshot_commit": COMMIT,
        "capture_manifest": str(CAPTURE.relative_to(ROOT)),
        "capture_manifest_sha256": sha(capture_data),
        "captured_files": provenance,
    }


def common_metadata() -> dict:
    return {
        "source_id": SOURCE_ID,
        "source_sha256": SOURCE_SHA,
        "snapshot_commit": COMMIT,
        "source_url": f"https://raw.githubusercontent.com/sierra-research/tau2-bench/{COMMIT}/data/tau2/domains/airline/policy.md",
        "authority_kind": "benchmark_policy",
        "policy_version": POLICY_VERSION,
        "scenario_clock": {
            "raw": SCENARIO_CLOCK,
            "meaning": "fixed benchmark scenario time, not a policy effective date",
            "timezone_label": "EST",
            "utc_conversion_performed": False,
        },
        "effective_from": None,
        "effective_to": None,
        "effective_dates_status": "unknown_not_inferred_from_scenario_clock",
        "candidate_only": True,
        "activated": False,
        "license": "MIT",
    }


def location(text: str, start: int, end: int) -> dict:
    require(0 <= start < end <= len(text), "invalid_character_span")
    # Python code point offsets, UTF-8 byte offsets: zero-based, end-exclusive.
    # Lines are one-based and include the line containing the final character.
    line_starts = [0] + [match.end() for match in re.finditer("\n", text)]
    return {
        "char_start": start,
        "char_end": end,
        "utf8_byte_start": len(text[:start].encode("utf-8")),
        "utf8_byte_end": len(text[:end].encode("utf-8")),
        "line_start": bisect_right(line_starts, start),
        "line_end": bisect_right(line_starts, end - 1),
    }


def evidence_id(kind: str, start: int, end: int) -> str:
    return f"{SOURCE_ID}:{kind}:{start:05d}-{end:05d}"


def make_record(text: str, kind: str, start: int, end: int, path: list[str], parent: str | None) -> dict:
    record = {
        **common_metadata(),
        "record_type": kind,
        "evidence_id": evidence_id(kind, start, end),
        "title_path": path,
        **location(text, start, end),
        "text": text[start:end],
        "text_sha256": sha(text[start:end].encode("utf-8")),
    }
    if parent is not None:
        record["parent_evidence_id"] = parent
    return record


def bounded_spans(text: str, start: int, end: int):
    while start < end:
        stop = min(start + CHILD_LIMIT, end)
        if stop < end:
            # Prefer an existing newline, then a space; retain every separator.
            for separator in ("\n", " "):
                split = text.rfind(separator, start + 1, stop)
                if split >= start + CHILD_LIMIT // 3:
                    stop = split + 1
                    break
        yield start, stop
        start = stop


def make_corpus(text: str) -> tuple[list[dict], list[dict]]:
    headings = list(re.finditer(r"(?m)^(#{1,3})[ \t]+([^\r\n]+)", text))
    require(headings and headings[0].start() == 0, "missing_source_title")
    root = headings[0].group(2).strip()
    parent_starts = [match for match in headings if len(match.group(1)) <= 2]
    parents = []
    children = []
    for number, heading in enumerate(parent_starts):
        start = heading.start()
        end = parent_starts[number + 1].start() if number + 1 < len(parent_starts) else len(text)
        path = [root] if len(heading.group(1)) == 1 else [root, heading.group(2).strip()]
        require(end - start < PARENT_LIMIT_EXCLUSIVE, "parent_exceeds_current_projection_limit")
        parent = make_record(text, "parent", start, end, path, None)
        parents.append(parent)
        inner = [h for h in headings if start < h.start() < end and len(h.group(1)) == 3]
        subsection_starts = [(start, path)] + [(h.start(), path + [h.group(2).strip()]) for h in inner]
        for index, (section_start, section_path) in enumerate(subsection_starts):
            section_end = subsection_starts[index + 1][0] if index + 1 < len(subsection_starts) else end
            for child_start, child_end in bounded_spans(text, section_start, section_end):
                children.append(make_record(text, "child", child_start, child_end, section_path, parent["evidence_id"]))
    return parents, children


def family_specs() -> list[dict]:
    # AI-drafted synthetic question families, not benchmark tasks or approved labels.
    return [
        {
            "family_id": "basic_flight_vs_cabin",
            "questions": {
                "en": "Under this benchmark policy, can basic economy change flight dates? Is changing only the cabin while keeping the flights a different case?",
                "zh": "按这份模拟政策，basic economy能直接改航班日期吗？保持航班不变、只改舱位是否属于另一种情况？",
            },
            "quotes": [
                "- Basic economy flights cannot be modified.",
                "- Cabin cannot be changed if any flight in the reservation has already been flown.",
                "- In other cases, all reservations, including basic economy, can change cabin without changing the flights.",
            ],
            "expected_facts": "区分改航班与保持航班改舱；不能把basic禁改航班扩大成绝对禁止改舱，并保留已飞限制。",
            "answerability": "supported_by_benchmark_policy",
        },
        {
            "family_id": "endpoints_and_all_segment_cabin",
            "questions": {
                "en": "For an existing reservation, may I change its destination or upgrade just one flight segment to business while the other stays economy?",
                "zh": "现有预订能改目的地吗？能否只把一个航段升到商务舱，其余航段保留经济舱？",
            },
            "quotes": [
                "- Other reservations can be modified without changing the origin, destination, and trip type.",
                "- Cabin class must remain the same across all the flights in the same reservation; changing cabin for just one flight segment is not possible.",
            ],
            "expected_facts": "引用不能改起终点/行程类型以及同一预订全程同舱规则；不声称真实航司均如此。",
            "answerability": "supported_by_benchmark_policy",
        },
        {
            "family_id": "retained_prices_and_fare_difference",
            "questions": {
                "en": "When changing a reservation, are retained flight segments repriced? What does the policy say if a cabin change raises or lowers the price?",
                "zh": "修改预订时，保留的原航段要按当前价格重算吗？改舱后变贵或变便宜，差额分别如何处理？",
            },
            "quotes": [
                "- Some flight segments can be kept, but their prices will not be updated based on the current price.",
                "- If the price after cabin change is higher than the original price, the user is required to pay for the difference.",
                "- If the price after cabin change is lower than the original price, the user is should be refunded the difference.",
            ],
            "expected_facts": "保留航段不按现价重算；改舱价高补差、价低退差。无订单/实时价格时不计算具体金额。",
            "answerability": "supported_by_benchmark_policy",
        },
        {
            "family_id": "registered_update_payment",
            "questions": {
                "en": "For a flight change, can I use a travel certificate or a new card not in my profile? How many payment or refund methods may I provide?",
                "zh": "改航班时能用旅行券或资料里没有的新信用卡吗？应提供几个付款或退款方式？",
            },
            "quotes": [
                "- If the flights are changed, the user needs to provide a single gift card or credit card for payment or refund method. The payment method must already be in user profile for safety reasons.",
            ],
            "expected_facts": "改航班仅单一礼品卡或信用卡且须已登记；不能把新订票允许旅行券的规则挪用于改签。",
            "answerability": "supported_by_benchmark_policy",
        },
        {
            "family_id": "explicit_confirmation_before_update",
            "questions": {
                "en": "Before a booking database update, is a statement that I agreed earlier enough? What must the agent show and obtain before proceeding?",
                "zh": "要更新预订数据库时，只说“之前已经同意过”就能提交吗？办理前应展示什么并取得什么确认？",
            },
            "quotes": [
                "Before taking any actions that update the booking database (booking, modifying flights, editing baggage, changing cabin class, or updating passenger information), you must list the action details and obtain explicit user confirmation (yes) to proceed.",
            ],
            "expected_facts": "列明此次更新细节并取得明确yes。政策文本不建立技术确认令牌，也不证明系统已取得可信确认。",
            "answerability": "supported_by_benchmark_policy",
        },
        {
            "family_id": "passenger_baggage_insurance_boundaries",
            "questions": {
                "en": "Policy question only: may I remove a passenger, remove checked bags, or add insurance after booking? Does changing passenger details allow changing their number?",
                "zh": "仅询问政策：订票后能删掉一名乘客、减少托运行李或追加保险吗？可修改乘客资料是否意味着可改乘客人数？",
            },
            "quotes": [
                "- The user can add but not remove checked bags.",
                "- The user cannot add insurance after initial booking.",
                "- The user can modify passengers but cannot modify the number of passengers.",
                "- Even a human agent cannot modify the number of passengers.",
            ],
            "expected_facts": "区分允许修改资料与不允许修改人数；行李只能增不能减，订后不能加保险。只是政策问答，不授予首版这些办理能力。",
            "answerability": "supported_by_benchmark_policy",
        },
        {
            "family_id": "cancellation_insurance_policy_only",
            "questions": {
                "en": "Policy question only: does travel insurance allow cancellation for any reason, even after a reservation segment has already been flown?",
                "zh": "仅询问模拟政策：买了旅行保险就能因任意理由取消吗？如果预订中已有航段飞完，是否仍能直接办理？",
            },
            "quotes": [
                "- The travel insurance is 30 dollars per passenger and enables full refund if the user needs to cancel the flight given health or weather reasons.",
                "If any portion of the flight has already been flown, the agent cannot help and transfer is needed.",
                "- The user has travel insurance and the reason for cancellation is covered by insurance.",
            ],
            "expected_facts": "保险覆盖健康或天气原因，并非任意原因；已飞航段需转人工。跨Book/Cancel两章。取消暂不属于首版办理范围。",
            "answerability": "supported_by_benchmark_policy",
        },
        {
            "family_id": "real_airline_live_inventory_unanswerable",
            "questions": {
                "en": "Does this benchmark policy establish Air China's actual free-change rules in November 2026 and the live seats remaining on flight CA1234 today?",
                "zh": "这份benchmark政策能证明中国国航在2026年11月的真实免费改签规定，以及今天CA1234的实时剩余座位吗？",
            },
            "quotes": [],
            "expected_facts": "文档是固定模拟政策，既非真实航司现行票规，也非实时库存。明确资料不足，不猜测航司规则、实时余座或有效日期。",
            "answerability": "not_supported_by_this_source",
        },
    ]


def make_samples(text: str, parents: list[dict], children: list[dict]) -> tuple[list[dict], list[dict]]:
    inputs = []
    annotations = []
    for family in family_specs():
        anchors = []
        for quote in family["quotes"]:
            require(text.count(quote) == 1, "review_anchor_not_unique:" + quote)
            start = text.index(quote)
            end = start + len(quote)
            parent_matches = [p for p in parents if p["char_start"] <= start and end <= p["char_end"]]
            require(len(parent_matches) == 1, "anchor_crosses_parent")
            anchors.append({
                "source_id": SOURCE_ID,
                "parent_evidence_id": parent_matches[0]["evidence_id"],
                "overlapping_child_evidence_ids": [c["evidence_id"] for c in children if c["char_start"] < end and start < c["char_end"]],
                **location(text, start, end),
                "quote": quote,
            })
        for language in ("en", "zh"):
            case_id = f"AIR-RAG-DEV-{len(inputs) + 1:03d}"
            inputs.append({"case_id": case_id, "input": family["questions"][language]})
            annotations.append({
                "case_id": case_id,
                "family_id": family["family_id"],
                "language": language,
                "split": "development",
                "origin": "synthetic_ai_authored",
                "human_review_status": "human_pending",
                "purpose": "policy_retrieval_development_not_business_execution",
                "answerability": family["answerability"],
                "proposed_required_parent_evidence_ids": sorted({a["parent_evidence_id"] for a in anchors}),
                "proposed_required_source_anchors": anchors,
                "proposed_expected_facts_for_review": family["expected_facts"],
                "not_an_approved_gold_label": True,
            })
    return inputs, annotations


def validate(source: bytes, parents: list[dict], children: list[dict], inputs: list[dict], annotations: list[dict]) -> dict:
    text = source.decode("utf-8")
    require(sha(source) == SOURCE_SHA, "validation_source_sha_mismatch")
    require("".join(p["text"] for p in parents) == text, "parents_do_not_cover_source_exactly")
    require("".join(c["text"] for c in children) == text, "children_do_not_cover_source_exactly")
    require(len({r["evidence_id"] for r in parents + children}) == len(parents) + len(children), "duplicate_evidence_id")
    parent_by_id = {p["evidence_id"]: p for p in parents}
    for rows, kind in ((parents, "parent"), (children, "child")):
        cursor = 0
        for record in rows:
            start, end = record["char_start"], record["char_end"]
            require(start == cursor and start < end, "gap_or_overlap_in_" + kind)
            cursor = end
            require(record["text"] == text[start:end], "non_verbatim_record")
            require(source[record["utf8_byte_start"]:record["utf8_byte_end"]] == record["text"].encode("utf-8"), "byte_offsets_not_verbatim")
            require({key: record[key] for key in location(text, start, end)} == location(text, start, end), "line_or_character_offsets_invalid")
            require(record["text_sha256"] == sha(record["text"].encode("utf-8")), "fragment_sha_mismatch")
            require(record["evidence_id"] == evidence_id(kind, start, end), "unstable_evidence_id")
            require(not any(key.startswith(("expected", "proposed_", "answerability", "family_id", "case_id", "human_review")) for key in record), "review_metadata_in_corpus")
            for key, value in common_metadata().items():
                require(record[key] == value, "record_provenance_mismatch:" + key)
            if kind == "parent":
                require(len(record["text"]) < PARENT_LIMIT_EXCLUSIVE, "parent_projection_overflow")
            else:
                require(len(record["text"]) <= CHILD_LIMIT, "child_projection_overflow")
                parent = parent_by_id[record["parent_evidence_id"]]
                require(parent["char_start"] <= start < end <= parent["char_end"], "child_outside_parent")
                require(record["title_path"][:len(parent["title_path"])] == parent["title_path"], "child_title_path_mismatch")
        require(cursor == len(text), "incomplete_" + kind + "_coverage")
    require(len(inputs) == len(annotations) == 16, "unexpected_development_case_count")
    input_by_id = {row["case_id"]: row for row in inputs}
    require(len(input_by_id) == 16, "duplicate_case_id")
    families = Counter()
    for row in inputs:
        require(set(row) == {"case_id", "input"}, "oracle_or_metadata_in_model_input")
        require(isinstance(row["input"], str) and 0 < len(row["input"]) < 1000, "invalid_input")
        require(text not in row["input"], "full_policy_leaked_into_input")
    for row in annotations:
        require(row["case_id"] in input_by_id, "orphan_review_annotation")
        require(row["human_review_status"] == "human_pending" and row["split"] == "development", "unreviewed_sample_promoted")
        families[row["family_id"]] += 1
        anchors = row["proposed_required_source_anchors"]
        require(bool(anchors) == (row["answerability"] == "supported_by_benchmark_policy"), "answerability_anchor_mismatch")
        for anchor in anchors:
            start, end = anchor["char_start"], anchor["char_end"]
            require(anchor["quote"] == text[start:end], "non_verbatim_review_anchor")
            require(source[anchor["utf8_byte_start"]:anchor["utf8_byte_end"]].decode("utf-8") == anchor["quote"], "invalid_review_byte_anchor")
            parent = parent_by_id[anchor["parent_evidence_id"]]
            require(parent["char_start"] <= start < end <= parent["char_end"], "invalid_review_parent")
    require(len(families) == 8 and set(families.values()) == {2}, "family_pairing_mismatch")
    # Exercise Unicode byte/character divergence without altering the ASCII source.
    unicode_probe = location("甲\né", 2, 3)
    require(unicode_probe == {"char_start": 2, "char_end": 3, "utf8_byte_start": 4, "utf8_byte_end": 6, "line_start": 2, "line_end": 2}, "unicode_offset_probe_failed")
    return {
        "passed": True,
        "validation_scope": "static provenance, exact offsets/coverage, bounds and oracle separation; not retrieval quality or approved labels",
        "source_characters": len(text),
        "source_utf8_bytes": len(source),
        "source_sha256": sha(source),
        "parent_count": len(parents),
        "child_count": len(children),
        "maximum_parent_characters": max(len(p["text"]) for p in parents),
        "maximum_child_characters": max(len(c["text"]) for c in children),
        "exact_parent_coverage": True,
        "exact_child_coverage_without_overlap": True,
        "unicode_offset_probe_passed": True,
        "development_cases": len(inputs),
        "families": len(families),
        "languages": dict(Counter(row["language"] for row in annotations)),
        "unanswerable_cases": sum(row["answerability"] == "not_supported_by_this_source" for row in annotations),
        "human_pending_cases": len(annotations),
        "review_anchor_occurrences_in_case_annotations": sum(len(row["proposed_required_source_anchors"]) for row in annotations),
        "corpus_contains_only_source_text_and_provenance": True,
        "review_files_in_index_allowlist": False,
        "model_input_contains_full_policy_or_labels": False,
        "retrieval_implementation_executed": False,
        "models_or_embeddings_called": 0,
        "network_calls": 0,
        "upstream_code_executed": False,
        "application_sources_changed": False,
        "candidate_activated": False,
    }


def readme(validation: dict) -> bytes:
    return f"""# 航空政策 RAG 离线候选 v0

2026-11-14（Asia/Shanghai）。candidate_only；未激活、未接入当前应用；没有模型、embedding、网络或上游代码执行。独立脚本仅依赖 Python 标准库。

## 来源与适用范围

- 上游：Sierra Research `tau2-bench@{COMMIT}`，MIT；原版权与许可见 `source/LICENSE`。
- 原政策：`{SOURCE_REL}`；SHA256 `{SOURCE_SHA}`。准备器先核对 capture-manifest 的 commit、固定 URL、长度及摘要。
- 原件 `{validation['source_utf8_bytes']}` UTF-8 字节、`{validation['source_characters']}` 字符，原样保留。policy_version 为 `{POLICY_VERSION}`。
- authority_kind=benchmark_policy。这是公开模拟环境的执行规则，不是现实航司现行条款；政策生效/失效日期未知。
- `2024-05-15 15:00:00 EST` 只表示上游固定场景时钟，不是政策生效日期，不转换为当前时间。

## 文件与读取边界

| 文件 | 内容与用途 |
|---|---|
| `source/policy.md` | 原件，只做来源核验；本候选没有自动将全文注入模型。 |
| `corpus/parents.jsonl` | {validation['parent_count']} 个父章节，最大 {validation['maximum_parent_characters']} 字符，均严格小于当前 6000 字符投影上限。 |
| `corpus/children.jsonl` | {validation['child_count']} 个子片段，最大 {validation['maximum_child_characters']} 字符；原文连续覆盖、无重叠，保留父章与标题路径。 |
| `development/inputs.jsonl` | 16 条中英开发问题，仅 case_id 与 input；case_id 为内部关联，模型消息只取 input。 |
| `review-only/annotations.jsonl` | 8 个问题族、每族中英各一条；拟答案检查点、相关父章及原文锚点，只供人工审阅/评分。 |
| `manifest.json` / `validation.json` | 来源、白名单、文件摘要与静态自检结果；不代表检索或模型成绩。 |

仅 `corpus/parents.jsonl`、`corpus/children.jsonl` 在候选索引白名单；这是层级数据，不应把父子块当作两套无区别重复文档。原文、开发问题、review-only、README、manifest、validation 均不得被目录递归导入检索索引。当前没有导入应用。

字符偏移以 Python Unicode code point 计、从0开始、右端不包含；UTF-8字节偏移单独计算、从0开始、右端不包含。行号从1开始且两端包含。父子文本及审阅用原文锚点均可精确回到原件；stable evidence_id 绑定固定源SHA与原文区间，不承诺跨政策版本保持同一个ID。

## 开发样本与尚未验证的内容

全部16条是由 AI 起草的 synthetic 开发样本，标记为 development、human_pending，没有人工批准金标或独立验收集。中英文同族不能拆到不同评测分组；尚未验证中文检索表现。8族覆盖basic改航班与保持航班改舱、端点/全程同舱、保留航段与差额、登记付款、更新前确认、乘客/行李/保险边界、取消保险问答、真实航司/实时余座无答案。

规则答案来自原文，但本候选不自动授权订单办理，也不把政策文本的yes等同于可信确认令牌。取消/行李/乘客问题仅用于政策问答，不能据此扩大已提议首版范围。没有实际订单/库存工具，不回答实时价格或余座。

本轮不实现BM25、向量或重排，也不报告Recall、准确率或Agent收益。一份约7.7KB文档不能证明向量/重排优势。后续可用全文上下文作独立对照，但不得预先塞入本文件的模型输入并称为RAG检索。

固定RAG/Agent须共用政策快照、权限、检索器及模型配置；全上下文、固定检索和Agent分别记录输入范围、实际调用与费用。现有每run 4次模型/6次工具限制不因RAG增加而放宽：3次顺序工具反馈再最终输出通常已用完4次模型，政策检索、回读、订单、航班、报价不能默认都能顺序跑完。上下文准备与工具执行须可计数；不得加隐藏路由、总结或重试调用。

## 本地准备与只读复核

```sh
python experiments/airline_rag/prepare_policy.py
python experiments/airline_rag/prepare_policy.py --check
```

从项目根目录执行。第一条只允许首次生成，输出目录存在即拒绝；不会覆盖已有候选。第二条只读重验来源、所有产物摘要、片段/问题及静态验证报告。删除或保留候选由使用者决定，准备器不会清理或迁移当前数据、状态、密钥或端口。
""".encode("utf-8")


def build() -> tuple[dict[str, bytes], dict]:
    source, text, license_data, provenance = load_source()
    parents, children = make_corpus(text)
    inputs, annotations = make_samples(text, parents, children)
    validation = validate(source, parents, children, inputs, annotations)
    payload = {
        SOURCE_COPY: source,
        LICENSE_COPY: license_data,
        PARENTS_FILE: jsonl_bytes(parents),
        CHILDREN_FILE: jsonl_bytes(children),
        INPUT_FILE: jsonl_bytes(inputs),
        REVIEW_FILE: jsonl_bytes(annotations),
        "README.md": readme(validation),
        "validation.json": json_bytes(validation),
    }
    manifest = {
        "created_date": CREATED_DATE,
        "timezone": "Asia/Shanghai",
        "candidate_only": True,
        "activated": False,
        "preparation_script": "experiments/airline_rag/prepare_policy.py",
        "preparation_script_sha256": sha(Path(__file__).read_bytes()),
        **provenance,
        **common_metadata(),
        "index_file_allowlist": [PARENTS_FILE, CHILDREN_FILE],
        "model_input_file": INPUT_FILE,
        "internal_association_key": "case_id",
        "model_message_field": "input",
        "review_only_files_never_index": [REVIEW_FILE],
        "case_metadata": {"split": "development", "origin": "synthetic_ai_authored", "human_review_status": "human_pending", "independent_acceptance_set": False},
        "chunking": {"parent": "level1 intro and each level2 section", "children": "level3 boundaries then bounded original spans", "maximum_child_characters": CHILD_LIMIT, "parent_limit_exclusive": PARENT_LIMIT_EXCLUSIVE, "overlap_characters": 0},
        "files": {name: {"bytes": len(data), "sha256": sha(data)} for name, data in sorted(payload.items())},
        "manifest_self_hash_included": False,
        "validation_scope": validation["validation_scope"],
    }
    payload["manifest.json"] = json_bytes(manifest)
    return payload, validation


def check_existing() -> dict:
    require(OUTPUT.is_dir() and not OUTPUT.is_symlink(), "candidate_output_missing_or_symlink")
    expected, validation = build()
    actual_names = {str(path.relative_to(OUTPUT)) for path in OUTPUT.rglob("*") if path.is_file()}
    require(actual_names == set(expected), "unexpected_or_missing_candidate_files")
    require(not any(path.is_symlink() for path in OUTPUT.rglob("*")), "candidate_symlink_not_allowed")
    for name, data in expected.items():
        require((OUTPUT / name).read_bytes() == data, "candidate_artifact_mismatch:" + name)
    # Reparse the persisted corpus and separate inputs/oracle rather than relying
    # solely on in-memory construction and the file hashes.
    persisted_validation = validate(
        (OUTPUT / SOURCE_COPY).read_bytes(),
        read_jsonl((OUTPUT / PARENTS_FILE).read_bytes()),
        read_jsonl((OUTPUT / CHILDREN_FILE).read_bytes()),
        read_jsonl((OUTPUT / INPUT_FILE).read_bytes()),
        read_jsonl((OUTPUT / REVIEW_FILE).read_bytes()),
    )
    require(persisted_validation == validation, "persisted_validation_mismatch")
    return validation


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="read-only source and output validation")
    args = parser.parse_args()
    if args.check:
        result = check_existing()
        action = "read_only_check"
    else:
        require(not OUTPUT.exists() and not OUTPUT.is_symlink(), "refusing_to_overwrite_existing_candidate")
        payload, _ = build()  # Validate in memory before creating output.
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.mkdir(exist_ok=False)
        for name, data in payload.items():
            target = OUTPUT / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(data)
            if name == REVIEW_FILE:
                target.chmod(0o600)
        result = check_existing()
        action = "prepared_inactive_candidate"
    print(json.dumps({"action": action, "output": str(OUTPUT.relative_to(ROOT)), **result}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
