"""Offline evidence contexts over the same registered airline PDF snapshot."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re
import unicodedata

from support_workbench.airline import fare_table, pdf_consultation as pdf
from support_workbench.airline.policy_index import PARENT_CHARACTER_BUDGET, _BM25


LANES = ("full_context", "fixed_bm25", "table_continuation")
FOOTNOTE_LANE = "table_footnote_backfill"
TOP_K = 3
TOKENIZER = "NFKC, casefold, Han bigrams, literal ASCII words"
_HAN = r"[\u3400-\u4dbf\u4e00-\u9fff]"
_TERM = re.compile(rf"{_HAN}+|[a-z0-9_]+")


def _prepared_terms(text):
    terms = []
    for match in _TERM.finditer(unicodedata.normalize("NFKC", text).casefold()):
        term = match.group()
        if term.isascii() or len(term) == 1:
            terms.append(term)
        else:
            terms.extend(term[index:index + 2] for index in range(len(term) - 1))
    return " ".join(terms)


def _item(document, page, block_id, text, role, **facts):
    piece = facts.get("row_id", role)
    return {
        "evidence_id": f"{document.source_id}:{document.version}:{block_id}:{piece}",
        "source_id": document.source_id,
        "version": document.version,
        "page": page,
        "block_id": block_id,
        "text": text,
        "role": role,
        "title": document.title,
        **facts,
    }


def _evidence(document):
    for article, blocks in document.clauses.items():
        for block in blocks:
            yield _item(document, block.page, block.block_id, block.text, "clause", article=article)
    table = document.fare
    if table is None:
        return
    header = table.header
    yield _item(document, header.page, header.block_id, header.excerpt, "fare_header")
    for row in table.rows:
        entry = row.evidence
        yield _item(document, entry.page, entry.block_id, entry.excerpt, "fare_row", row_id=row.row_id,
                    cabin=row.cabin, rates=row.rates)
    for note in table.footnotes:
        yield _item(document, note.page, note.block_id, note.excerpt, "fare_footnote")


def _page_key(item):
    return item["source_id"], item["version"], item["page"]


def _last_fare_request(user_turns):
    pending = None
    request = None
    for text in user_turns:
        request = fare_table.parse_fare_request(text, pending=pending)
        if request is not None:
            pending = request.pending
    return request.values if request is not None else None


class PdfPolicyContext:
    """Compare whole reviewed text, parent pages, and linked fare-table context."""

    def __init__(self, directory: Path):
        directory = pdf._directory(directory)
        path = directory / "catalog.json"
        self.catalog_sha256 = pdf._sha(pdf._read(path, pdf._MANIFEST_LIMIT))
        self.catalog = pdf._load_catalog(directory)
        self.documents = {}
        self.items = []
        for source_id, versions in sorted(self.catalog["versions"].items()):
            for version, checksum in sorted(versions.items()):
                document = pdf._load_document(directory, source_id, version, checksum)
                manifest = pdf._read(document.directory / "manifest.json", pdf._MANIFEST_LIMIT)
                pdf._require(pdf._sha(manifest) == checksum, "pdf_manifest_digest_mismatch")
                self.documents[source_id, version] = {**pdf._strict_json(manifest), "manifest_sha256": checksum}
                self.items.extend(_evidence(document))
        pdf._require(self.catalog_sha256 == pdf._sha(pdf._read(path, pdf._MANIFEST_LIMIT)),
                     "pdf_catalog_changed")
        self._active_items = tuple(item for item in self.items
                                   if self.catalog["active"].get(item["source_id"]) == item["version"])
        self._by_id = {item["evidence_id"]: item for item in self._active_items}
        pdf._require(bool(self._active_items) and len(self._by_id) == len(self._active_items),
                     "pdf_evidence_invalid")
        self._pages = defaultdict(list)
        self._fare_links = defaultdict(list)
        self._fare_rows = defaultdict(dict)
        for item in self._active_items:
            self._pages[_page_key(item)].append(item)
            table = item["source_id"], item["version"]
            if item["role"] in {"fare_header", "fare_footnote"}:
                self._fare_links[table].append(item)
            if item["role"] == "fare_row":
                self._fare_rows[table][item["cabin"]] = item
        self._ranker = self._index(self._active_items)

    @staticmethod
    def _index(items):
        return _BM25([
            {"evidence_id": item["evidence_id"], "text": _prepared_terms(item["text"])}
            for item in items
        ])

    def retrieve(self, lane, query, *, requested_versions=None, user_turns=None):
        if lane not in (*LANES, FOOTNOTE_LANE):
            raise ValueError("unknown_pdf_context_lane")
        if not isinstance(query, str):
            raise ValueError("invalid_pdf_context_query")
        if user_turns is not None and (not isinstance(user_turns, (tuple, list)) or not 1 <= len(user_turns) <= 5
                or not all(isinstance(turn, str) and 0 < len(turn) <= 1024 for turn in user_turns)):
            raise ValueError("invalid_pdf_context_turns")
        if requested_versions is not None and (
                not isinstance(requested_versions, dict)
                or not all(pdf._label(source_id) and pdf._label(version)
                           for source_id, version in requested_versions.items())):
            raise ValueError("invalid_requested_pdf_versions")
        requested_versions = requested_versions or {}
        if any(self.catalog["active"].get(source_id) != version
               for source_id, version in requested_versions.items()):
            return self._result([], [], reason="version_unavailable")
        authorized = (tuple(item for item in self._active_items if item["source_id"] in requested_versions)
                      if requested_versions else self._active_items)
        if lane == "full_context":
            return self._result(authorized, [])

        ranker = self._index(authorized) if requested_versions else self._ranker
        hits = ranker.search(_prepared_terms(query), TOP_K)
        ranked = [self._by_id[hit["evidence_id"]] for hit in hits]
        chosen, delivered_ids, omitted = [], set(), []
        used = 0

        def deliver(group):
            nonlocal used
            new = [item for item in group if item["evidence_id"] not in delivered_ids]
            size = sum(len(item["text"]) for item in new)
            if used + size > PARENT_CHARACTER_BUDGET:
                omitted.extend(item["evidence_id"] for item in new)
                return
            chosen.extend(new)
            delivered_ids.update(item["evidence_id"] for item in new)
            used += size

        for hit in ranked:
            deliver(self._pages[_page_key(hit)])
        if lane in {"table_continuation", FOOTNOTE_LANE}:
            selected_tables = dict.fromkeys((item["source_id"], item["version"])
                                            for item in chosen if item["role"] == "fare_row")
            for table in selected_tables:
                deliver(self._fare_links[table])
        if lane != FOOTNOTE_LANE:
            return self._result(chosen, hits, omitted=omitted)

        footnote_tables = defaultdict(list)
        for hit in ranked:
            table = hit["source_id"], hit["version"]
            if hit["role"] == "fare_footnote" and table not in selected_tables:
                footnote_tables[table].append(hit["evidence_id"])
        backfill = []
        if footnote_tables:
            values = _last_fare_request(user_turns or (query,))
            if values is not None:
                cabin = fare_table._CABIN[values["cabin"]]
                for table, cited in footnote_tables.items():
                    row = self._fare_rows[table].get(cabin)
                    if row is None:
                        continue
                    deliver((row, *self._fare_links[table]))
                    if row["evidence_id"] in delivered_ids:
                        backfill.append({"row_evidence_id": row["evidence_id"], "footnote_hit_ids": cited})
        return {**self._result(chosen, hits, omitted=omitted), "footnote_backfill": backfill}

    @staticmethod
    def _result(items, hits, *, reason=None, omitted=()):
        return {
            "items": [dict(item) for item in items],
            "ranked_ids": [hit["evidence_id"] for hit in hits],
            "ranked_hits": hits,
            "reason": reason,
            "context_characters": sum(len(item["text"]) for item in items),
            "omitted_evidence_ids": list(dict.fromkeys(omitted)),
        }
