"""Pinned airline v1 policy index with verbatim evidence and literal BM25.

Only five fixed candidate assets are read. No experiment runner, development
input, review annotation, embedding, provider, database or recursive ingestion
is imported. Candidate activation flags remain source provenance; constructing
this index does not change those files or authorize a booking transaction.

The tokenizer and Okapi scoring below are copied from the audited pure portion
of experiments/airline_rag/retrieval.py, SHA256
3783572668f57b689575646482dbbef6b4c5686d5543224f13c65cbab1585f11.
There is no title field, translation, stemming, stopword removal or query-TF.
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import unicodedata


PROJECT_ROOT = Path(__file__).resolve().parents[3]
_CANDIDATE_RELATIVE = Path("data/candidates/airline-rag-v1")
_ASSETS = {
    "manifest.json": {"bytes": 5493, "sha256": "9ca3b3d0497310eb4e543007edc4c7bd21d9fd9235eb6918d395db79e23070ac"},
    "source/policy.md": {"bytes": 7676, "sha256": "10dc0525421521208be39cee235bba84a16e2bcba9899eb93d92cd81d2f62fc4"},
    "source/LICENSE": {"bytes": 1072, "sha256": "e67c5aa0074dfcaefd3c3a1aedb94cb539234aecd15d5a972574e3200e6252fe"},
    "corpus/parents.jsonl": {"bytes": 15009, "sha256": "70c700b53433fb8a26dd01a8ab3a731b39361a19a6c765cc7c7b2c8c127e4d5b"},
    "corpus/children.jsonl": {"bytes": 24472, "sha256": "669e034288a778483cc8154f08c7570e5e35a31caba7ceb9518d5ed163073d2f"},
}
SOURCE_SHA256 = _ASSETS["source/policy.md"]["sha256"]
SOURCE_ID = "tau-airline-policy-10dc0525421521208be3"
SNAPSHOT_COMMIT = "c06b07dd7c4d4ec61ba6ff9bcdf0b15dd7ef36d4"
POLICY_VERSION = "tau-airline-c06b07dd7c4d-10dc05254215"
SOURCE_URL = "https://raw.githubusercontent.com/sierra-research/tau2-bench/" + SNAPSHOT_COMMIT + "/data/tau2/domains/airline/policy.md"
FROZEN_BM25_SHA256 = "3783572668f57b689575646482dbbef6b4c5686d5543224f13c65cbab1585f11"
RETRIEVER = "bm25_okapi_unicode_literal_v0"
TOKENIZER_PROFILE = "-".join(("unicode", "word", "nfkc", "casefold", "v1"))
INDEX_VERSION = "airline-policy-v1-bm25-669e034288a7"
PARENT_CHARACTER_BUDGET = 6000
_SCENARIO_CLOCK = {
    "raw": "2024-05-15 15:00:00 EST",
    "meaning": "fixed benchmark scenario time, not a policy effective date",
    "timezone_label": "EST", "utc_conversion_performed": False,
}
_COMMON = {
    "source_id": SOURCE_ID, "source_sha256": SOURCE_SHA256,
    "snapshot_commit": SNAPSHOT_COMMIT, "source_url": SOURCE_URL,
    "authority_kind": "benchmark_policy", "policy_version": POLICY_VERSION,
    "scenario_clock": _SCENARIO_CLOCK, "effective_from": None, "effective_to": None,
    "effective_dates_status": "unknown_not_inferred_from_scenario_clock",
    "candidate_only": True, "activated": False, "license": "MIT",
}
_RECORD_KEYS = {"record_type", "evidence_id", "title_path", "char_start", "char_end",
                "utf8_byte_start", "utf8_byte_end", "line_start", "line_end", "text", "text_sha256"}
_LIMITATIONS = [
    "One 7676-character benchmark source; children are not independent source documents.",
    "Literal Unicode tokens only; no Chinese segmentation, translation, synonyms or semantic ranking.",
    "Empty hits do not establish that a policy condition is absent.",
    "Benchmark scenario clock is not a policy effective date or a real airline rule.",
    "Retrieval evidence does not authorize booking confirmation or submission.",
]


class PolicyIndexError(RuntimeError):
    """Safe error code only; never expose paths, raw JSON or source fragments."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _require(condition, code="index_corpus_invalid"):
    if not condition:
        raise PolicyIndexError(code)


def _read_asset(relative):
    _require(relative in _ASSETS, "index_asset_not_allowed")
    expected = _ASSETS[relative]
    current = PROJECT_ROOT
    descriptor = None
    try:
        for component in (_CANDIDATE_RELATIVE / relative).parts:
            current = current / component
            _require(not current.is_symlink(), "index_asset_symlink_rejected")
        descriptor = os.open(current, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        info = os.fstat(descriptor)
        _require(stat.S_ISREG(info.st_mode) and info.st_size == expected["bytes"], "index_asset_mismatch")
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = None
            body = handle.read(expected["bytes"] + 1)
        _require(len(body) == expected["bytes"] and hashlib.sha256(body).hexdigest() == expected["sha256"], "index_asset_mismatch")
        return body
    except OSError:
        raise PolicyIndexError("index_asset_unavailable") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _json(body, *, lines=False):
    try:
        text = body.decode("utf-8")
        return [json.loads(line) for line in text.splitlines()] if lines else json.loads(text)
    except (ValueError, UnicodeError, TypeError, RecursionError):
        raise PolicyIndexError("index_asset_invalid_json") from None


def _validate_manifest(manifest):
    _require(isinstance(manifest, dict), "index_manifest_invalid")
    for key, value in _COMMON.items():
        _require(key in manifest and type(manifest[key]) is type(value) and manifest[key] == value,
                 "index_manifest_invalid")
    _require(manifest.get("candidate_version") == "v1"
             and manifest.get("index_file_allowlist") == ["corpus/parents.jsonl", "corpus/children.jsonl"],
             "index_manifest_invalid")
    _require(isinstance(manifest.get("files"), dict), "index_manifest_invalid")
    for path, expected in _ASSETS.items():
        if path != "manifest.json":
            _require(manifest["files"].get(path) == expected, "index_manifest_invalid")
    dependencies = manifest.get("frozen_source_dependency_sha256", {})
    _require(isinstance(dependencies, dict)
             and dependencies.get("experiments/airline_rag/retrieval.py") == FROZEN_BM25_SHA256,
             "index_manifest_invalid")


def _offsets(source, start, end):
    return {
        "char_start": start, "char_end": end,
        "utf8_byte_start": len(source[:start].encode("utf-8")),
        "utf8_byte_end": len(source[:end].encode("utf-8")),
        "line_start": source[:start].count("\n") + 1,
        "line_end": source[:end - 1].count("\n") + 1,
    }


def _validate_records(source, parents, children):
    _require(type(source) is str and len(source) == 7676
             and hashlib.sha256(source.encode("utf-8")).hexdigest() == SOURCE_SHA256)
    _require(isinstance(parents, list) and len(parents) == 6
             and isinstance(children, list) and len(children) == 13)
    ids = set()
    for kind, rows, maximum in (("parent", parents, 5999), ("child", children, 900)):
        next_start = 0
        for row in rows:
            keys = set(_COMMON) | _RECORD_KEYS | ({"parent_evidence_id"} if kind == "child" else set())
            _require(isinstance(row, dict) and set(row) == keys)
            for key, value in _COMMON.items():
                _require(type(row[key]) is type(value) and row[key] == value)
            start, end = row["char_start"], row["char_end"]
            _require(type(start) is int and type(end) is int
                     and start == next_start and start < end <= len(source)
                     and end - start <= maximum)
            _require(row["record_type"] == kind and row["text"] == source[start:end]
                     and row["text_sha256"] == hashlib.sha256(source[start:end].encode("utf-8")).hexdigest())
            for key, value in _offsets(source, start, end).items():
                _require(type(row[key]) is int and row[key] == value)
            evidence_id = f"{SOURCE_ID}:{kind}:{start:05d}-{end:05d}"
            _require(row["evidence_id"] == evidence_id and evidence_id not in ids)
            ids.add(evidence_id)
            title_path = row["title_path"]
            _require(type(title_path) is list and 1 <= len(title_path) <= 3
                     and all(type(title) is str and 0 < len(title) <= 256 for title in title_path)
                     and title_path[0] == "Airline Agent Policy")
            if kind == "parent":
                first_line = row["text"].splitlines()[0]
                _require(first_line.startswith("#") and title_path[-1] == first_line.lstrip("# "))
            next_start = end
        _require(next_start == len(source))
    parent_map = {row["evidence_id"]: row for row in parents}
    for child in children:
        parent = parent_map.get(child["parent_evidence_id"])
        _require(parent is not None and parent["char_start"] <= child["char_start"]
                 and child["char_end"] <= parent["char_end"]
                 and child["title_path"][:len(parent["title_path"])] == parent["title_path"])
        for title in child["title_path"][len(parent["title_path"]):]:
            _require(any(line.lstrip("# ") == title and line.startswith("#")
                         for line in child["text"].splitlines()))
    for parent in parents:
        members = [child for child in children if child["parent_evidence_id"] == parent["evidence_id"]]
        _require(bool(members) and members[0]["char_start"] == parent["char_start"]
                 and members[-1]["char_end"] == parent["char_end"]
                 and "".join(child["text"] for child in members) == parent["text"])


def _tokens(text):
    return re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold())


class _BM25:
    """Exact frozen text-only Okapi math; unique sorted query terms, stable ties."""

    def __init__(self, records):
        self._documents = tuple((row["evidence_id"], Counter(_tokens(row["text"]))) for row in records)
        self._lengths = tuple(sum(counts.values()) for _, counts in self._documents)
        self._n = len(self._documents)
        self._average_length = sum(self._lengths) / self._n if self._n else 0.0
        self._df = Counter(term for _, counts in self._documents for term in counts)

    def search(self, query, limit):
        terms = sorted(set(_tokens(query)))
        if not terms or not self._average_length:
            return []
        idfs = {term: math.log1p((self._n - self._df[term] + 0.5) / (self._df[term] + 0.5))
                for term in terms if self._df[term]}
        hits = []
        for (evidence_id, counts), length in zip(self._documents, self._lengths):
            normalization = 1.2 * (1.0 - 0.75 + 0.75 * length / self._average_length)
            score = sum(idf * counts[term] * (1.2 + 1.0) / (counts[term] + normalization)
                        for term, idf in idfs.items() if counts[term])
            if score > 0.0:
                hits.append({"evidence_id": evidence_id, "score": score})
        return sorted(hits, key=lambda hit: (-hit["score"], hit["evidence_id"]))[:limit]


class PolicyIndex:
    def __init__(self, source, parents, children):
        # This validation also protects trusted direct construction in tests;
        # production activation uses load(), which additionally pins file SHAs.
        _validate_records(source, parents, children)
        self._source = source
        self._parents = {row["evidence_id"]: deepcopy(row) | {"domain": "airline"} for row in parents}
        self._children = {row["evidence_id"]: deepcopy(row) | {"domain": "airline"} for row in children}
        self._bm25 = _BM25(list(self._children.values()))

    @classmethod
    def load(cls):
        manifest = _json(_read_asset("manifest.json"))
        _validate_manifest(manifest)
        try:
            source = _read_asset("source/policy.md").decode("utf-8")
            license_text = _read_asset("source/LICENSE").decode("utf-8")
        except UnicodeError:
            raise PolicyIndexError("index_asset_invalid_encoding") from None
        _require(license_text.startswith("MIT License\n") and "Copyright (c) 2025 Sierra Research" in license_text,
                 "index_license_invalid")
        parents = _json(_read_asset("corpus/parents.jsonl"), lines=True)
        children = _json(_read_asset("corpus/children.jsonl"), lines=True)
        return cls(source, parents, children)

    def metadata(self):
        return deepcopy({
            **_COMMON, "domain": "airline", "candidate_version": "v1",
            "index_version": INDEX_VERSION, "retriever": RETRIEVER,
            "tokenizer_profile": TOKENIZER_PROFILE, "indexed_field": "text",
            "bm25": {"k1": 1.2, "b": 0.75, "idf": "log1p((N-df+0.5)/(df+0.5))", "query_term_frequency": "unique"},
            "counts": {"source_documents": 1, "parents": 6, "children": 13,
                       "source_characters": len(self._source), "source_utf8_bytes": len(self._source.encode("utf-8"))},
            "parent_context_character_budget": PARENT_CHARACTER_BUDGET,
            "allowlist_files": list(_ASSETS), "asset_hashes": {name: item["sha256"] for name, item in _ASSETS.items()},
            "bm25_implementation_source": "experiments/airline_rag/retrieval.py (audited pure tokenizer/scoring copy)",
            "bm25_implementation_source_sha256": FROZEN_BM25_SHA256,
            "limitations": _LIMITATIONS,
        })

    def search(self, query, limit=3):
        _require(type(query) is str and len(query) <= 2048, "invalid_query")
        _require(type(limit) is int and 1 <= limit <= 3, "invalid_limit")
        try:
            query.encode("utf-8")
        except UnicodeError:
            raise PolicyIndexError("invalid_query") from None
        ranked = self._bm25.search(query, limit)
        hits, parents, seen, omitted, characters = [], [], set(), [], 0
        for hit in ranked:
            child = deepcopy(self._children[hit["evidence_id"]])
            hits.append(child | {"score": hit["score"]})
            parent_id = child["parent_evidence_id"]
            if parent_id in seen:
                continue
            seen.add(parent_id)
            parent = self._parents[parent_id]
            if characters + len(parent["text"]) > PARENT_CHARACTER_BUDGET:
                omitted.append(parent_id)
            else:
                parents.append(deepcopy(parent))
                characters += len(parent["text"])
        return {
            "status": "ok" if hits else "empty", "hits": hits, "parents": parents,
            "policy_version": POLICY_VERSION, "source_sha256": SOURCE_SHA256,
            "source_id": SOURCE_ID, "authority_kind": "benchmark_policy", "domain": "airline",
            "retriever": RETRIEVER, "index_version": INDEX_VERSION,
            "query_processing": {"profile": TOKENIZER_PROFILE, "tokens": list(dict.fromkeys(_tokens(query))),
                                 "query_term_frequency": "unique", "cross_language_mapping": False,
                                 "stopwords_removed": False, "stemming": False, "indexed_field": "text"},
            "context_characters": characters, "omitted_parent_ids": omitted,
            "complete_for_selected_parents": True, "all_hit_parents_included": not omitted,
            "limitations": list(_LIMITATIONS),
        }

    def read(self, evidence_id):
        _require(type(evidence_id) is str and 0 < len(evidence_id) <= 256, "invalid_evidence_id")
        row = self._children.get(evidence_id) or self._parents.get(evidence_id)
        _require(row is not None, "evidence_unavailable")
        return deepcopy(row)

    def full_policy(self):
        return deepcopy({
            **_COMMON, "domain": "airline", "record_type": "full_policy",
            "evidence_id": SOURCE_ID + f":full_policy:00000-{len(self._source):05d}",
            "title_path": ["Airline Agent Policy"], "text": self._source,
            "text_sha256": SOURCE_SHA256, **_offsets(self._source, 0, len(self._source)),
            "comparison_only": True, "retrieval_hit": False, "index_version": INDEX_VERSION,
        })
