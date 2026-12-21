"""A15 offline Chinese alias expansion, never a translator or policy authority.

Caller supplies an explicit seen-development glossary and public policy string.
This module opens no file and accepts no case ID, paired English input, labels,
answers or evidence ranking. It appends only literal English policy terminology
for matched Chinese aliases, retaining the original query (including negation).
Chinese aliases are AI-authored translation proposals, not source quotations.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import re
import unicodedata


MAX_INPUT_CHARACTERS = 1024
MAX_EXPANDED_CHARACTERS = 2048
MAX_ADDED_TERMS = 64
_WORDS = re.compile(r"\w+")
_HAN = re.compile(r"[\u3400-\u9fff]+")
_IDENTIFIER = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")
_REGISTRY_KEYS = frozenset({"format_version", "profile_id", "source_sha256", "translation_origin",
    "author_saw_development_inputs", "candidate_only", "description", "limitations", "entries"})


class QueryExpansionError(ValueError):
    """Finite local validation errors, without including caller text."""


def _require(condition, code):
    if not condition:
        raise QueryExpansionError(code)


def _normalized(value):
    return unicodedata.normalize("NFKC", value).casefold()


def _tokens(value):
    return list(dict.fromkeys(_WORDS.findall(_normalized(value))))


class BilingualQueryAdapter:
    """Longest, left-to-right, nonoverlapping literal alias matching.

    English expansions are bound to verbatim policy phrase occurrences. This
    checks lexical provenance only: it cannot certify translation correctness,
    resolve an operation, classify answerability or approve a business action.
    """

    def __init__(self, registry, policy_text):
        _require(type(policy_text) is str and 0 < len(policy_text) <= 128_000, "invalid_policy")
        try:
            policy_bytes = policy_text.encode("utf-8")
        except UnicodeError:
            raise QueryExpansionError("invalid_policy") from None
        _require(type(registry) is dict and set(registry) == _REGISTRY_KEYS, "invalid_registry")
        _require(type(registry["format_version"]) is int and registry["format_version"] == 1
                 and type(registry["profile_id"]) is str and _IDENTIFIER.fullmatch(registry["profile_id"]) is not None,
                 "invalid_registry")
        _require(registry["source_sha256"] == hashlib.sha256(policy_bytes).hexdigest(), "policy_binding_mismatch")
        _require(registry["translation_origin"] == "ai_authored_human_pending"
                 and registry["author_saw_development_inputs"] is True
                 and registry["candidate_only"] is True, "unapproved_development_profile_required")
        _require(type(registry["description"]) is str and len(registry["description"]) <= 3000
                 and type(registry["limitations"]) is list and len(registry["limitations"]) <= 16
                 and all(type(item) is str and len(item) <= 1000 for item in registry["limitations"]), "invalid_registry")
        entries = registry["entries"]
        _require(type(entries) is list and 1 <= len(entries) <= 48, "invalid_registry")
        aliases, concepts, bindings = {}, set(), []
        for entry in entries:
            _require(type(entry) is dict and set(entry) == {"concept_id", "zh_aliases", "english_phrase"}, "invalid_registry_entry")
            concept, phrase = entry["concept_id"], entry["english_phrase"]
            _require(type(concept) is str and _IDENTIFIER.fullmatch(concept) is not None
                     and concept not in concepts, "invalid_registry_entry")
            concepts.add(concept)
            _require(type(phrase) is str and 0 < len(phrase) <= 80
                     and re.fullmatch(r"[A-Za-z]+(?:[ -][A-Za-z]+)*", phrase) is not None,
                     "invalid_english_phrase")
            occurrences = list(re.finditer(r"(?<![A-Za-z])" + re.escape(phrase) + r"(?![A-Za-z])",
                                           policy_text, flags=re.IGNORECASE | re.ASCII))
            _require(bool(occurrences), "english_phrase_absent_from_policy")
            occurrence = occurrences[0]
            start, end = occurrence.span()
            binding = {"concept_id": concept, "english_phrase": phrase,
                "phrase_tokens": _tokens(phrase), "source_sha256": registry["source_sha256"],
                "first_source_occurrence": {"char_start": start, "char_end": end,
                    "utf8_byte_start": len(policy_text[:start].encode("utf-8")),
                    "utf8_byte_end": len(policy_text[:end].encode("utf-8")),
                    "line_start": policy_text.count("\n", 0, start) + 1,
                    "line_end": policy_text.count("\n", 0, end - 1) + 1,
                    "quote": policy_text[start:end]},
                "literal_occurrence_count": len(occurrences),
                "translation_status": "ai_authored_human_pending_not_source_translation"}
            bindings.append(binding)
            names = entry["zh_aliases"]
            _require(type(names) is list and 1 <= len(names) <= 8, "invalid_registry_entry")
            for name in names:
                _require(type(name) is str and 1 <= len(name) <= 24, "invalid_chinese_alias")
                alias = _normalized(name)
                _require(_HAN.fullmatch(alias) is not None and alias not in aliases, "duplicate_or_invalid_chinese_alias")
                aliases[alias] = {"concept_id": concept, "english_phrase": phrase, "phrase_tokens": _tokens(phrase)}
        self.profile_id = registry["profile_id"]
        self._aliases = aliases
        self._ordered_aliases = tuple(sorted(aliases, key=lambda item: (-len(item), item)))
        self._bindings = bindings

    def glossary_bindings(self):
        return deepcopy(self._bindings)

    def expand(self, query):
        _require(type(query) is str and len(query) <= MAX_INPUT_CHARACTERS, "invalid_query")
        try:
            query.encode("utf-8")
        except UnicodeError:
            raise QueryExpansionError("invalid_query") from None
        normalized = _normalized(query)
        base_tokens = _tokens(query)
        present = set(base_tokens)
        cursor, matches, additions, concepts = 0, [], [], []
        mapped = [False] * len(normalized)
        while cursor < len(normalized):
            alias = next((value for value in self._ordered_aliases if normalized.startswith(value, cursor)), None)
            if alias is None:
                cursor += 1
                continue
            entry = self._aliases[alias]
            end = cursor + len(alias)
            matches.append({"alias": alias, "concept_id": entry["concept_id"],
                "normalized_start": cursor, "normalized_end": end, "english_phrase": entry["english_phrase"]})
            mapped[cursor:end] = [True] * len(alias)
            if entry["concept_id"] not in concepts:
                concepts.append(entry["concept_id"])
            for term in entry["phrase_tokens"]:
                if term not in present:
                    additions.append(term)
                    present.add(term)
            cursor = end
        _require(len(additions) <= MAX_ADDED_TERMS, "query_expansion_limit")
        expanded = query + ("\n" + " ".join(additions) if additions else "")
        _require(len(expanded) <= MAX_EXPANDED_CHARACTERS, "query_expansion_limit")
        unmapped, position = [], 0
        while position < len(normalized):
            if mapped[position] or _HAN.fullmatch(normalized[position]) is None:
                position += 1
                continue
            end = position + 1
            while end < len(normalized) and not mapped[end] and _HAN.fullmatch(normalized[end]) is not None:
                end += 1
            unmapped.append({"normalized_start": position, "normalized_end": end, "text": normalized[position:end]})
            position = end
        return {"profile": self.profile_id, "raw_query": query, "normalized_query": normalized,
            "expanded_query": expanded, "base_tokens": base_tokens, "added_terms": additions,
            "expanded_tokens": _tokens(expanded), "matched_aliases": matches, "matched_concepts": concepts,
            "unmapped_han_spans": unmapped, "offset_basis": "nfkc_casefold_query_codepoints",
            "semantic_translation": False, "not_a_full_translation": True, "policy_decision": False}
