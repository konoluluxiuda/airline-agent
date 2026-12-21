"""A17 opt-in query pipeline over the unchanged canonical airline index.

Only the host selects a profile. The frozen glossary is a literal alias
proposal, not a translator, operation router, rule evaluator or policy source.
Canonical evidence dictionaries remain exactly those of PolicyIndex.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import stat
from types import ModuleType

from .policy_index import PolicyIndex, PolicyIndexError, PROJECT_ROOT, SOURCE_SHA256


PROFILES = frozenset({'raw_bm25', 'bilingual_glossary_v0'})
PIPELINE_ID = 'airline-a17-policy-readback-candidate-v0'
GLOSSARY_PATH = 'experiments/airline_rag/bilingual_glossary_v0.json'
ADAPTER_PATH = 'experiments/airline_rag/bilingual_query.py'
GLOSSARY_SHA256 = 'cdc7eb93bd1704be0ad887c9f0d74650ac047ad3ed8b61a4177a0cc6976f3eb1'
ADAPTER_SHA256 = '0e46abad75ccba9dd4dbfdf4c3e58507f71549f295d10de43f3f47d225cef846'
_PINNED = {GLOSSARY_PATH: GLOSSARY_SHA256, ADAPTER_PATH: ADAPTER_SHA256}


def _require(condition, code):
    if not condition:
        raise PolicyIndexError(code)


def _profile(value):
    _require(type(value) is str and value in PROFILES, 'candidate_profile_invalid')
    return value


def _canonical_bytes(value):
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise PolicyIndexError('candidate_trace_invalid') from None


def _read_pinned(relative):
    _require(relative in _PINNED, 'candidate_asset_not_allowed')
    current, descriptor = PROJECT_ROOT, None
    try:
        for component in Path(relative).parts:
            current = current / component
            _require(not current.is_symlink(), 'candidate_asset_symlink_rejected')
        descriptor = os.open(current, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        info = os.fstat(descriptor)
        _require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= 128_000, 'candidate_asset_mismatch')
        with os.fdopen(descriptor, 'rb') as stream:
            descriptor = None
            body = stream.read(128_001)
        _require(len(body) == info.st_size and hashlib.sha256(body).hexdigest() == _PINNED[relative],
                 'candidate_asset_mismatch')
        return body
    except OSError:
        raise PolicyIndexError('candidate_asset_unavailable') from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


class CandidatePolicyIndex:
    """Composition preserves BM25 math, parent expansion and evidence identity."""

    def __init__(self, index, adapter, *, profile):
        self._index, self._adapter, self._profile = index, adapter, _profile(profile)

    @classmethod
    def load(cls, *, profile='raw_bm25'):
        return cls.from_index(PolicyIndex.load(), profile=profile)

    @classmethod
    def from_index(cls, index, *, profile):
        profile = _profile(profile)
        adapter_body, glossary_body = _read_pinned(ADAPTER_PATH), _read_pinned(GLOSSARY_PATH)
        try:
            # Execute the exact verified bytes, not a previously imported or
            # subsequently replaced experiment module. It has no file I/O.
            module = ModuleType('support_workbench.airline._pinned_bilingual_query_v0')
            module.__file__ = str(PROJECT_ROOT / ADAPTER_PATH)
            exec(compile(adapter_body, module.__file__, 'exec'), module.__dict__)
            adapter = module.BilingualQueryAdapter(json.loads(glossary_body), index.full_policy()['text'])
        except Exception:
            raise PolicyIndexError('candidate_configuration_invalid') from None
        return cls(index, adapter, profile=profile)

    @property
    def profile(self):
        return _profile(self._profile)

    def _check_assets(self):
        _read_pinned(ADAPTER_PATH)
        _read_pinned(GLOSSARY_PATH)

    def pipeline_identity(self):
        self._check_assets()
        return {'pipeline_id': PIPELINE_ID, 'profile': self.profile, 'candidate_only': True,
            'glossary_sha256': GLOSSARY_SHA256, 'adapter_module_sha256': ADAPTER_SHA256,
            'source_sha256': SOURCE_SHA256, 'top_k_maximum': 3, 'parent_context_character_budget': 6000,
            'query_character_limit': 2048 if self.profile == 'raw_bm25' else 1024,
            'host_selected_profile': True, 'profile_selectable_in_query': False,
            'semantic_translation': False, 'operation_routing': False,
            'policy_applicability_decision': False, 'automatic_profile_fallback': False}

    def metadata(self):
        pipeline = self.pipeline_identity()
        metadata = self._index.metadata()
        return {**metadata, 'candidate_pipeline': pipeline,
            'candidate_profile': self.profile,
            'query_adapter_active': self.profile == 'bilingual_glossary_v0',
            'underlying_retriever_is_canonical_bm25': True,
            'limitations': [*metadata['limitations'],
                'An optional frozen Chinese alias expansion precedes the unchanged literal BM25 stage.',
                'Alias provenance does not establish correct translation or rule applicability.',
                'Chapter ranking and first-parent readback do not select a correct business operation.',
                'This is an opt-in candidate pipeline; fixed RAG and full-policy controls remain separate.']}

    def search(self, query, limit=3):
        pipeline = self.pipeline_identity()
        _require(type(query) is str and len(query) <= pipeline['query_character_limit'], 'invalid_query')
        _require(type(limit) is int and 1 <= limit <= 3, 'invalid_limit')
        expansion = None
        if self.profile == 'bilingual_glossary_v0':
            try:
                expansion = self._adapter.expand(query)
            except Exception:
                raise PolicyIndexError('candidate_query_invalid') from None
            _require(type(expansion) is dict and expansion.get('raw_query') == query and
                     type(expansion.get('expanded_query')) is str, 'candidate_query_invalid')
        query_used = query if expansion is None else expansion['expanded_query']
        result = self._index.search(query_used, limit=limit)
        return {**result, 'input_query': query, 'query_used': query_used,
            'query_adapter': pipeline, 'query_expansion': deepcopy(expansion), 'requested_limit': limit}

    def read(self, evidence_id):
        self._check_assets()
        return self._index.read(evidence_id)

    def search_literal(self, query, limit=3):
        """Canonical control used by the PostgreSQL manual policy-search form."""
        self._check_assets()
        return self._index.search(query, limit=limit)

    def full_policy(self):
        self._check_assets()
        return self._index.full_policy()

    def validate_search_trace(self, evidence, *, allow_legacy_booking=False):
        """Recompute saved pipeline output before returning a stored delivery."""
        # Older PostgreSQL booking proposals store exactly the original three-hit
        # BM25 response plus its query. Reopen them using that historical search.
        if allow_legacy_booking and isinstance(evidence, dict) and 'input_query' not in evidence:
            query = evidence.get('query')
            expected = self._index.search(query, limit=3) | {'query': query}
            _require(_canonical_bytes(evidence) == _canonical_bytes(expected), 'candidate_trace_invalid')
            return True
        _require(type(evidence) is dict and type(evidence.get('input_query')) is str and
                 type(evidence.get('requested_limit')) is int, 'candidate_trace_invalid')
        expected = self.search(evidence['input_query'], limit=evidence['requested_limit'])
        _require(set(expected) <= set(evidence) and set(evidence) - set(expected) <= {'query'} and
                 _canonical_bytes({key: evidence[key] for key in expected}) == _canonical_bytes(expected) and
                 ('query' not in evidence or evidence['query'] == evidence['input_query']),
                 'candidate_trace_invalid')
        return True
