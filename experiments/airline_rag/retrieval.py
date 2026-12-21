"""Offline lexical baselines over caller-supplied evidence text only.

This module never reads candidate cases/oracles, opens a database, or imports the
application. BM25 is Okapi with positive IDF and no stopwords, stemming, synonyms,
translation, or title field. Query/document tokenization is identical. Contiguous
Han text is a literal Unicode word, not segmented or translated.

The current keyword *proxy* reuses the pure production normalize_query helper,
its unique/limited terms, AND condition, and stable ID ordering. Python word sets
do not reproduce PostgreSQL simple or SQLite FTS5 tokenization. Production also
indexes title+body and applies visibility/version/identity gates; this experiment
uses text only and does not claim online equivalence or implement those gates.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import importlib.util
import math
from pathlib import Path
import re
import unicodedata


TOKENIZER_PROFILE = "-".join(("unicode", "word", "nfkc", "casefold", "v1"))
BM25_METHOD = "bm25_okapi_unicode_literal_v0"
KEYWORD_METHOD = "current_keyword_proxy"
OR_METHOD = "same_token_or_stable_id"
QUERY_NORMALIZER_SOURCE = "src/support_workbench/querying.py"
_QUERY_HELPER = Path(__file__).resolve().parents[2] / QUERY_NORMALIZER_SOURCE
QUERY_NORMALIZER_SHA256 = hashlib.sha256(_QUERY_HELPER.read_bytes()).hexdigest()
_spec = importlib.util.spec_from_file_location("_airline_rag_pure_querying", _QUERY_HELPER)
if _spec is None or _spec.loader is None:
    raise ImportError("pure_query_normalizer_unavailable")
_querying = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_querying)
# Exposed directly: callers can record profile/mode/omitted/truncated metadata.
normalize_query = _querying.normalize_query
_WORDS = re.compile(r"\w+")


def tokenize(text: str) -> list[str]:
    """Return NFKC/casefold Unicode word tokens, retaining repetition.

    No cap, de-duplication, stopwords, accent removal, or cross-language mapping.
    A Chinese word and its English translation have no automatic relationship.
    """
    if not isinstance(text, str):
        raise ValueError("text_must_be_string")
    return _WORDS.findall(unicodedata.normalize("NFKC", text).casefold())


def _records(records: list[dict]) -> tuple[tuple[str, str], ...]:
    if not isinstance(records, list):
        raise ValueError("records_must_be_list")
    validated = []
    seen = set()
    for row in records:
        if not isinstance(row, dict):
            raise ValueError("record_must_be_dict")
        eid, body = row.get("evidence_id"), row.get("text")
        if not isinstance(eid, str) or not eid.strip():
            raise ValueError("invalid_evidence_id")
        if eid in seen:
            raise ValueError("duplicate_evidence_id")
        if not isinstance(body, str):
            raise ValueError("record_text_must_be_string")
        seen.add(eid)
        validated.append((eid, body))
    return tuple(validated)


def _limit(k: int, *, maximum: int | None = None) -> None:
    if type(k) is not int or k < 1 or (maximum is not None and k > maximum):
        raise ValueError("invalid_limit")


def _real_parameter(value: float, name: str, lower: float, upper: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("invalid_" + name)
    value = float(value)
    if not math.isfinite(value) or value < lower or (upper is not None and value > upper):
        raise ValueError("invalid_" + name)
    return value


class BM25:
    """Okapi BM25 over text; query terms are unique (no query-TF factor).

    IDF(t) = log(1 + (N - df(t) + .5) / (df(t) + .5)).
    Sum IDF(t) * tf(t,d)*(k1+1) /
        (tf(t,d) + k1*(1-b+b*len(d)/avgdl)) over unique query terms.

    Empty documents contribute to N/avgdl but never score. Empty/punctuation-only
    queries return no hits. Repeating query terms cannot inflate scores. Results
    contain only positive scores, sorted score descending then evidence_id.
    """

    def __init__(self, records: list[dict], k1: float = 1.2, b: float = 0.75):
        self.k1 = _real_parameter(k1, "k1", 0.0)
        if self.k1 == 0:
            raise ValueError("invalid_k1")
        self.b = _real_parameter(b, "b", 0.0, 1.0)
        rows = _records(records)
        self._documents = tuple((eid, Counter(tokenize(body))) for eid, body in rows)
        self._lengths = tuple(sum(counts.values()) for _, counts in self._documents)
        self._n = len(self._documents)
        self._average_length = sum(self._lengths) / self._n if self._n else 0.0
        self._df = Counter(term for _, counts in self._documents for term in counts)

    def search(self, query: str, k: int = 3) -> list[dict]:
        _limit(k)
        terms = sorted(set(tokenize(query)))
        if not terms or self._average_length == 0:
            return []
        idfs = {
            term: math.log1p((self._n - self._df[term] + 0.5) / (self._df[term] + 0.5))
            for term in terms if self._df[term]
        }
        hits = []
        for (eid, counts), length in zip(self._documents, self._lengths):
            normalization = self.k1 * (1.0 - self.b + self.b * length / self._average_length)
            score = sum(
                idf * counts[term] * (self.k1 + 1.0) / (counts[term] + normalization)
                for term, idf in idfs.items() if counts[term]
            )
            if score > 0.0:
                hits.append({"evidence_id": eid, "score": score})
        return sorted(hits, key=lambda hit: (-hit["score"], hit["evidence_id"]))[:k]


def current_keyword_search(records: list[dict], query: str, k: int = 3) -> list[dict]:
    """Python proxy: production query normalization + literal AND + ID order.

    Query validation and the 1..10 result limit follow current KnowledgeStore.
    Match/rank operate only on text's Python Unicode word tokens. This is not a
    database FTS emulator. Every hit has constant score 1.0 (not relevance).
    """
    _limit(k, maximum=10)
    rows = _records(records)
    processing = normalize_query(query)
    terms = set(processing["terms"])
    if not terms:
        return []
    matches = [eid for eid, body in rows if terms <= set(tokenize(body))]
    return [{"evidence_id": eid, "score": 1.0} for eid in sorted(matches)[:k]]


def bm25_token_or_search(records: list[dict], query: str, k: int = 3) -> list[dict]:
    """BM25's literal tokens with OR matching and stable ID order, no ranking.

    Helps separate the effect of AND-to-OR recall expansion from BM25's ranking.
    No hit without literal token intersection; scores are constant 1.0.
    """
    _limit(k)
    rows = _records(records)
    terms = set(tokenize(query))
    if not terms:
        return []
    matches = [eid for eid, body in rows if terms & set(tokenize(body))]
    return [{"evidence_id": eid, "score": 1.0} for eid in sorted(matches)[:k]]
