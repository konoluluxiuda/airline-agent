#!/usr/bin/env python3
"""A15 offline bilingual lexical diagnostic; no production or model changes.

``retrieve`` freezes query-only retrieval before ``diagnose`` can read any
review material. ``check`` recomputes both stages without writing files.
All questions and proposed rubrics are already-seen development material.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import unicodedata

ROOT = Path(__file__).resolve().parents[2]
for directory in (ROOT, ROOT / 'src'):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from support_workbench.airline import policy_index
from support_workbench.airline.policy_index import PolicyIndex

CANDIDATE = ROOT / 'data/candidates/airline-rag-v1'
REGISTRY = ROOT / 'experiments/airline_rag/bilingual_glossary_v0.json'
CONFIG = {'format_version': 1, 'methods': ['raw_bm25', 'bilingual_glossary_bm25'],
          'top_k': 3, 'parent_context_character_budget': 6000,
          'indexed_field': 'text', 'original_questions_rewritten': False,
          'model_calls': 0, 'network_calls': 0, 'production_change': False}
REVIEW_PATHS = {
    'legacy_annotations': CANDIDATE / 'review-only/annotations.jsonl',
    'v1_fact_groups': CANDIDATE / 'review-only/fact-groups.json',
    'a4_minimum_claim_review': ROOT / 'evidence/airline-a4-policy-review-20261115/case-review.jsonl',
    'frozen_raw_reference': ROOT / 'evidence/airline-rag-a3-parity-20261114/retrieval.jsonl',
}
SAFE_CODES = frozenset({'invalid_argument', 'output_path_invalid', 'output_already_exists',
    'artifact_collision', 'input_invalid', 'input_binding_mismatch', 'retrieval_phase_missing',
    'retrieval_manifest_invalid', 'execution_binding_changed', 'retrieval_artifact_changed',
    'retrieval_recomputation_mismatch', 'source_snapshot_changed', 'diagnosis_phase_missing',
    'diagnosis_artifact_changed', 'diagnosis_recomputation_mismatch', 'review_binding_changed',
    'review_schema_invalid', 'review_anchor_invalid', 'baseline_parity_mismatch',
    'coverage_input_invalid', 'expansion_invalid', 'operation_failed'})


class DiagnosticError(ValueError):
    """Fixed diagnostic codes only; no exception text or file contents."""


def require(condition, code):
    if not condition:
        raise DiagnosticError(code)


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, 'airline A15 diagnostic rejected: invalid_argument\n')


def encoded(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode()


def jsonl_bytes(rows):
    return b''.join((json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(',', ':'),
                              allow_nan=False) + '\n').encode() for row in rows)


def digest(body):
    return hashlib.sha256(body).hexdigest()


def read_json(path):
    require(path.is_file() and not path.is_symlink() and path.resolve() == path.absolute(), 'input_invalid')
    return json.loads(path.read_bytes())


def read_jsonl(path):
    require(path.is_file() and not path.is_symlink() and path.resolve() == path.absolute(), 'input_invalid')
    return [json.loads(line) for line in path.read_bytes().decode().splitlines()]


def write_new(path, body):
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    except FileExistsError:
        raise DiagnosticError('artifact_collision') from None
    with os.fdopen(descriptor, 'wb') as stream:
        stream.write(body)
        stream.flush()
        os.fsync(stream.fileno())


def output_path(value, *, new=False):
    path = Path(value).absolute()
    evidence = ROOT / 'evidence'
    require(ROOT.resolve() == ROOT and evidence.is_dir() and not evidence.is_symlink() and
            evidence.resolve() == evidence and path.parent == evidence and not path.is_symlink(),
            'output_path_invalid')
    if new:
        require(not path.exists(), 'output_already_exists')
    else:
        require(path.is_dir(), 'retrieval_phase_missing')
    return path


def file_binding(path):
    require(path.is_file() and not path.is_symlink() and path.resolve() == path.absolute(), 'input_invalid')
    body = path.read_bytes()
    return {'bytes': len(body), 'sha256': digest(body)}


def source_bindings():
    """Only query/index/config/code files: no review-only file is opened here."""
    files = [Path(__file__), ROOT / 'experiments/airline_rag/bilingual_query.py', REGISTRY,
             ROOT / 'src/support_workbench/airline/policy_index.py',
             ROOT / 'requirements/airline-agent.lock', CANDIDATE / 'development/inputs.jsonl']
    files += [CANDIDATE / relative for relative in policy_index._ASSETS]
    return {str(path.relative_to(ROOT)): file_binding(path) for path in dict.fromkeys(files)}


def load_retrieval_inputs():
    from experiments.airline_rag.bilingual_query import BilingualQueryAdapter
    index = PolicyIndex.load()
    manifest = read_json(CANDIDATE / 'manifest.json')
    questions_path = CANDIDATE / 'development/inputs.jsonl'
    require(file_binding(questions_path) == manifest['files']['development/inputs.jsonl'], 'input_binding_mismatch')
    questions = read_jsonl(questions_path)
    require(len(questions) == 16 and len({row['case_id'] for row in questions}) == 16 and
        all(type(row) is dict and set(row) == {'case_id', 'input'} and
            type(row['case_id']) is str and re.fullmatch(r'AIR-RAG-DEV-\d{3}', row['case_id']) and
            type(row['input']) is str and bool(row['input'].strip()) for row in questions), 'input_invalid')
    adapter = BilingualQueryAdapter(read_json(REGISTRY), index.full_policy()['text'])
    return index, questions, adapter, manifest


def tokens(text):
    return re.findall(r'\w+', unicodedata.normalize('NFKC', text).casefold())


def retrieval_rows(index, questions, adapter):
    rows = []
    corpus_tokens = set(tokens(index.full_policy()['text']))
    for question in questions:
        raw_query = question['input']
        # The adapter receives only the question text. Case IDs, family IDs,
        # review anchors, answers and expected chapters are never supplied.
        expansion = adapter.expand(raw_query)
        require(type(expansion) is dict and expansion.get('raw_query') == raw_query and
                type(expansion.get('expanded_query')) is str, 'expansion_invalid')
        for method, query in (('raw_bm25', raw_query),
                              ('bilingual_glossary_bm25', expansion['expanded_query'])):
            result = index.search(query, limit=3)
            query_terms = list(dict.fromkeys(tokens(query)))
            hits = []
            for rank, hit in enumerate(result['hits'], 1):
                parent = index.read(hit['parent_evidence_id'])
                hits.append({'rank': rank, 'evidence_id': hit['evidence_id'], 'score': hit['score'],
                    'parent_evidence_id': hit['parent_evidence_id'], 'title_path': hit['title_path'],
                    'parent_chapter': parent['title_path'][-1],
                    'line_start': hit['line_start'], 'line_end': hit['line_end'],
                    'char_start': hit['char_start'], 'char_end': hit['char_end'],
                    'literal_query_tokens_present': sorted(set(query_terms) & set(tokens(hit['text'])))})
            rows.append({'case_id': question['case_id'], 'input': raw_query, 'method': method,
                'query_used': query, 'query_expansion': expansion if method != 'raw_bm25' else None,
                'query_processing': result['query_processing'], 'query_tokens': query_terms,
                'query_corpus_token_intersection': sorted(set(query_terms) & corpus_tokens),
                'query_tokens_absent_from_corpus': sorted(set(query_terms) - corpus_tokens),
                'hits': hits, 'expanded_parent_ids': [parent['evidence_id'] for parent in result['parents']],
                'expanded_parent_chapters': [parent['title_path'][-1] for parent in result['parents']],
                'omitted_parent_ids_due_to_limit': result['omitted_parent_ids'],
                'raw_context_characters': sum(len(hit['text']) for hit in result['hits']),
                'expanded_context_characters': result['context_characters'],
                'complete_for_selected_parents': result['complete_for_selected_parents'],
                'all_hit_parents_included': result['all_hit_parents_included'],
                'policy_version': result['policy_version'], 'source_sha256': result['source_sha256'],
                'index_version': result['index_version'], 'retriever': result['retriever'],
                'top_k': 3, 'parent_context_character_budget': 6000})
    return rows


def glossary_reference(adapter):
    return {'human_review_status': 'human_pending',
        'chinese_aliases': 'AI-authored pending proposals, not source-authored translations',
        'policy_decision': False, 'source_sha256': policy_index.SOURCE_SHA256,
        'english_literal_source_bindings': adapter.glossary_bindings()}


def execution_manifest(index, questions, body, glossary):
    full = index.full_policy()
    return {'format_version': 1, 'stage': 'A15_retrieval_frozen_before_review_read',
        'config': deepcopy(CONFIG), 'config_sha256': digest(encoded(CONFIG)),
        'source_bindings': source_bindings(), 'index_metadata': index.metadata(),
        'cases': len(questions), 'rows': 2 * len(questions), 'retrieval_sha256': digest(body),
        'glossary_source_anchors_sha256': digest(encoded(glossary)),
        'review_only_read': False, 'adapter_receives_case_id': False,
        'all_seen_development': True, 'author_has_seen_questions': True,
        'independent_acceptance_set': False, 'human_review_status': 'human_pending',
        'formal_retrieval_or_answer_score': None, 'generated_answers': 0,
        'environment': {'python': platform.python_version(), 'unicode': unicodedata.unidata_version},
        'full_policy_reference': {'characters': len(full['text']), 'source_sha256': full['text_sha256'],
            'complete': True, 'retrieval_hit': False, 'ranked_method': False,
            'generation_performed': False, 'generation_tokens': None},
        'fixed_baselines_and_original_annotations_modified': False}


def snapshot_sources(output, bindings):
    for relative, binding in bindings.items():
        source = ROOT / relative
        require(file_binding(source) == binding, 'execution_binding_changed')
        target = output / 'executed-source' / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    write_new(output / 'source-snapshot.json', encoded(bindings))


def retrieve(output):
    output = output_path(output, new=True)
    index, questions, adapter, _ = load_retrieval_inputs()
    before = source_bindings()
    rows = retrieval_rows(index, questions, adapter)
    body = jsonl_bytes(rows)
    glossary = glossary_reference(adapter)
    manifest = execution_manifest(index, questions, body, glossary)
    require(before == manifest['source_bindings'], 'execution_binding_changed')
    output.mkdir()
    snapshot_sources(output, before)
    write_new(output / 'retrieval.jsonl', body)
    write_new(output / 'glossary-source-anchors.json', encoded(glossary))
    # The completion marker is last; review-only inputs remain unopened.
    write_new(output / 'execution-manifest.json', encoded(manifest))
    return {'action': 'retrieve', 'rows': len(rows), 'review_only_read': False, 'provider_calls': 0}


def frozen(output):
    output = output_path(output)
    require(all((output / name).is_file() and not (output / name).is_symlink() for name in
                ('execution-manifest.json', 'retrieval.jsonl', 'glossary-source-anchors.json')),
            'retrieval_phase_missing')
    manifest = read_json(output / 'execution-manifest.json')
    require(type(manifest) is dict and manifest.get('format_version') == 1 and
            manifest.get('config') == CONFIG and manifest.get('config_sha256') == digest(encoded(CONFIG)) and
            manifest.get('stage') == 'A15_retrieval_frozen_before_review_read' and
            manifest.get('review_only_read') is False, 'retrieval_manifest_invalid')
    require(manifest.get('source_bindings') == source_bindings(), 'execution_binding_changed')
    require(read_json(output / 'source-snapshot.json') == manifest['source_bindings'], 'source_snapshot_changed')
    for relative, binding in manifest['source_bindings'].items():
        require(file_binding(output / 'executed-source' / relative) == binding, 'source_snapshot_changed')
    body = (output / 'retrieval.jsonl').read_bytes()
    require(digest(body) == manifest.get('retrieval_sha256'), 'retrieval_artifact_changed')
    glossary_body = (output / 'glossary-source-anchors.json').read_bytes()
    require(digest(glossary_body) == manifest.get('glossary_source_anchors_sha256'), 'retrieval_artifact_changed')
    index, questions, adapter, _ = load_retrieval_inputs()
    rows = retrieval_rows(index, questions, adapter)
    glossary = glossary_reference(adapter)
    require(body == jsonl_bytes(rows) and glossary_body == encoded(glossary) and
            manifest == execution_manifest(index, questions, body, glossary),
            'retrieval_recomputation_mismatch')
    return manifest, rows


def covered(start, end, records):
    require(type(start) is int and type(end) is int and 0 <= start < end, 'coverage_input_invalid')
    cursor = start
    for record in sorted(records, key=lambda item: item['char_start']):
        left, right = record['char_start'], record['char_end']
        require(type(left) is int and type(right) is int and 0 <= left < right, 'coverage_input_invalid')
        if left > cursor:
            break
        cursor = max(cursor, right)
        if cursor >= end:
            return True
    return False


def anchor_availability(anchors, records, policy_version):
    if not anchors:
        return None
    flags = [covered(anchor['char_start'], anchor['char_end'], [record for record in records
        if record['source_id'] == anchor['source_id'] and record['policy_version'] == policy_version])
        for anchor in anchors]
    return {'present': sum(flags), 'proposed': len(flags), 'all_proposed_present': all(flags),
            'present_by_anchor': flags}


def support_availability(alternatives, records, policy_version):
    if not alternatives:
        return None
    results = [anchor_availability(alt.get('all_of_anchors', alt.get('anchors', [])), records, policy_version)
               for alt in alternatives]
    require(all(result is not None for result in results), 'review_schema_invalid')
    return {'alternatives': results, 'any_alternative_present': any(r['all_proposed_present'] for r in results)}


def fact_group_availability(groups, records, policy_version):
    if not groups:
        return None
    values = [{'fact_group_id': group['fact_group_id'], 'support': support_availability(
        group['proposed_support_alternatives'], records, policy_version)} for group in groups]
    flags = [value['support']['any_alternative_present'] for value in values if value['support'] is not None]
    # The actual no-answer rubric contains nonempty proposed groups whose
    # alternatives are all empty. It has no source-evidence denominator.
    if not flags:
        return None
    return {'proposed_groups': len(values), 'groups_with_source_alternatives': len(flags),
            'groups_without_source_alternatives': len(values) - len(flags), 'present_groups': sum(flags),
            'all_proposed_groups_present': all(flags) if len(flags) == len(values) else None, 'groups': values}


def minimum_claim_availability(claims, records, policy_version):
    values = [{'claim': claim['claim'], 'support': support_availability(
        claim['support_alternatives'], records, policy_version)} for claim in claims]
    available = [item['support']['any_alternative_present'] for item in values if item['support'] is not None]
    if not available:
        return None
    return {'claims': values, 'claims_with_source_alternatives': len(available),
        'claims_without_source_alternatives': len(values) - len(available),
        'all_minimum_support_present': all(available) if len(available) == len(values) else None}


def validate_anchor(anchor, source):
    require(type(anchor) is dict and anchor.get('source_id') == policy_index.SOURCE_ID and
        type(anchor.get('char_start')) is int and type(anchor.get('char_end')) is int and
        0 <= anchor['char_start'] < anchor['char_end'] <= len(source) and
        source[anchor['char_start']:anchor['char_end']] == anchor.get('quote') and
        anchor.get('source_sha256', policy_index.SOURCE_SHA256) == policy_index.SOURCE_SHA256,
        'review_anchor_invalid')
    if 'utf8_byte_start' in anchor:
        require(anchor['utf8_byte_start'] == len(source[:anchor['char_start']].encode()) and
            anchor['utf8_byte_end'] == len(source[:anchor['char_end']].encode()), 'review_anchor_invalid')
    if 'line_start' in anchor:
        require(anchor['line_start'] == source[:anchor['char_start']].count('\n') + 1 and
            anchor['line_end'] == source[:anchor['char_end'] - 1].count('\n') + 1, 'review_anchor_invalid')


def load_review_inputs():
    """Called only after frozen() verifies code/config/corpus/rows and parity."""
    index = PolicyIndex.load()
    candidate_manifest = read_json(CANDIDATE / 'manifest.json')
    for name in ('legacy_annotations', 'v1_fact_groups'):
        path = REVIEW_PATHS[name]
        require(file_binding(path) == candidate_manifest['files'][str(path.relative_to(CANDIDATE))],
                'review_binding_changed')
    annotations = read_jsonl(REVIEW_PATHS['legacy_annotations'])
    fact_document = read_json(REVIEW_PATHS['v1_fact_groups'])
    a4 = read_jsonl(REVIEW_PATHS['a4_minimum_claim_review'])
    reference = read_jsonl(REVIEW_PATHS['frozen_raw_reference'])
    require(len(annotations) == len(a4) == 16 and len(fact_document['families']) == 8 and
        all(row.get('human_review_status') == 'human_pending' for row in annotations + a4) and
        fact_document.get('human_approved') is False, 'review_schema_invalid')
    source = index.full_policy()['text']
    for row in annotations:
        for anchor in row['proposed_required_source_anchors']:
            validate_anchor(anchor, source)
    for family in fact_document['families']:
        for group in family['proposed_essential_fact_groups']:
            for alternative in group['proposed_support_alternatives']:
                for anchor in alternative['all_of_anchors']:
                    validate_anchor(anchor, source)
    for row in a4:
        for anchor in row['optional_context_source_anchors']:
            validate_anchor(anchor, source)
        for claim in row['proposed_minimum_claim_review']:
            for alternative in claim['support_alternatives']:
                for anchor in alternative['anchors']:
                    validate_anchor(anchor, source)
    return index, annotations, fact_document, a4, reference


def verify_raw_parity(rows, reference):
    reference_map = {row['case_id']: row for row in reference}
    baseline = [row for row in rows if row['method'] == 'raw_bm25']
    require(len(reference_map) == len(baseline), 'baseline_parity_mismatch')
    for row in baseline:
        frozen_row = reference_map.get(row['case_id'], {})
        hits = [{'evidence_id': hit['evidence_id'], 'score': hit['score']} for hit in row['hits']]
        require(hits == frozen_row.get('hits') and row['input'] == frozen_row.get('input') and
                row['expanded_parent_ids'] == frozen_row.get('expanded_parent_ids') and
                row['expanded_context_characters'] == frozen_row.get('expanded_context_characters'),
                'baseline_parity_mismatch')


def diagnostic_rows(rows, review_inputs):
    index, annotations, fact_document, a4, reference = review_inputs
    verify_raw_parity(rows, reference)
    labels = {row['case_id']: row for row in annotations}
    a4_map = {row['case_id']: row for row in a4}
    families = {case_id: family for family in fact_document['families'] for case_id in family['case_ids']}
    require(len(labels) == len(a4_map) == len(families) == len(rows) // 2, 'review_schema_invalid')
    result = []
    for row in rows:
        label, family, claim_review = labels[row['case_id']], families[row['case_id']], a4_map[row['case_id']]
        require(row['input'] == claim_review['input'] and label['family_id'] == family['family_id'] == claim_review['family_id'],
                'review_schema_invalid')
        raw = [index.read(hit['evidence_id']) for hit in row['hits']]
        parents = [index.read(parent_id) for parent_id in row['expanded_parent_ids']]
        contexts = {'raw_child': raw, 'expanded_parent': parents, 'full_policy_reference': [index.full_policy()]}
        contexts_diagnostics = {}
        for name, records in contexts.items():
            contexts_diagnostics[name] = {
                'legacy_proposed_anchor_availability': anchor_availability(
                    label['proposed_required_source_anchors'], records, row['policy_version']),
                'v1_proposed_fact_group_availability': fact_group_availability(
                    family['proposed_essential_fact_groups'], records, row['policy_version']),
                'a4_proposed_minimum_claim_availability': minimum_claim_availability(
                    claim_review['proposed_minimum_claim_review'], records, row['policy_version']),
                'a4_optional_context_anchor_availability': anchor_availability(
                    claim_review['optional_context_source_anchors'], records, row['policy_version'])}
        proposed_parent_ids = {anchor['parent_evidence_id']
            for claim in claim_review['proposed_minimum_claim_review']
            for alternative in claim['support_alternatives'] for anchor in alternative['anchors']}
        support_chapters = sorted({index.read(parent_id)['title_path'][-1] for parent_id in proposed_parent_ids})
        top_chapter = row['hits'][0]['parent_chapter'] if row['hits'] else None
        result.append({'case_id': row['case_id'], 'method': row['method'], 'family_id': label['family_id'],
            'language': label['language'], 'original_answerability': label['answerability'],
            'human_review_status': 'human_pending', 'human_approved': False,
            'formal_retrieval_or_answer_score': None, 'independent_acceptance_set': False,
            'nonempty_candidates': bool(row['hits']), 'literal_token_overlap': row['query_corpus_token_intersection'],
            'top_child_parent_chapter': top_chapter,
            'a4_proposed_minimum_support_chapters_union': support_chapters,
            'top_chapter_outside_a4_support_union': top_chapter not in support_chapters
                if top_chapter is not None and support_chapters else None,
            'expanded_parent_chapters': row['expanded_parent_chapters'],
            'raw_context_characters': row['raw_context_characters'],
            'expanded_context_characters': row['expanded_context_characters'],
            'review_rubrics_kept_separate': True, 'contexts': contexts_diagnostics,
            'operation_scope_note': 'Chapter rank is a diagnostic observation; no routing/filter and no automatic error classification.',
            'cross_chapter_note': 'Missing a chapter is not by itself proof of an incorrect answer; inspect separate minimum/full-support proposals.'})
    return result


def diagnostic_summary(rows, retrieval_manifest):
    groups = []
    for method in CONFIG['methods']:
        for language in sorted({row['language'] for row in rows}):
            group = [row for row in rows if row['method'] == method and row['language'] == language]
            def counts(context, rubric, flag):
                proposed = [r['contexts'][context][rubric] for r in group if r['contexts'][context][rubric] is not None]
                specified = [proposal for proposal in proposed if type(proposal[flag]) is bool]
                return {'cases_with_proposal': len(proposed), 'cases_with_fully_specified_proposal': len(specified),
                    'partial_proposal_cases': len(proposed) - len(specified),
                    'all_proposed_available': sum(p[flag] is True for p in specified)}
            groups.append({'method': method, 'language': language, 'cases': len(group),
                'nonempty_candidates': sum(row['nonempty_candidates'] for row in group),
                'parent_legacy_anchor_availability': counts('expanded_parent', 'legacy_proposed_anchor_availability', 'all_proposed_present'),
                'parent_v1_fact_group_availability': counts('expanded_parent', 'v1_proposed_fact_group_availability', 'all_proposed_groups_present'),
                'parent_a4_minimum_claim_availability': counts('expanded_parent', 'a4_proposed_minimum_claim_availability', 'all_minimum_support_present'),
                'expanded_context_characters_total': sum(row['expanded_context_characters'] for row in group)})
    return {'status': 'pending_diagnostics_not_quality_scores', 'rows': len(rows),
        'cases': len(rows) // 2, 'families': len({row['family_id'] for row in rows}), 'summary': groups,
        'raw_baseline_exact_frozen_rank_and_score_parity': True,
        'retrieval_sha256': retrieval_manifest['retrieval_sha256'], 'review_only_read_after_retrieval_verified': True,
        'all_seen_development': True, 'author_has_seen_questions': True, 'independent_acceptance_set': False,
        'human_review_status': 'human_pending', 'formal_retrieval_or_answer_score': None,
        'generation_performed': False, 'generation_tokens': None, 'provider_calls': 0,
        'production_changed': False, 'full_policy_reference': retrieval_manifest['full_policy_reference'],
        'limitations': ['Three AI-authored pending rubrics are reported separately, never combined or selected by best result.',
            'Availability diagnostics are not approved recall, accuracy, answer quality or generalization evidence.',
            'No-answer questions have null support availability; nonempty candidates are not a generated wrong answer.',
            'One source, 16 seen questions and eight paired families do not form an independent acceptance set.',
            'No Agent, database transaction, reranker, embedding or production query behavior changes.']}


def diagnose(output):
    output = output_path(output)
    targets = [output / name for name in ('diagnostics.jsonl', 'diagnostics.json', 'diagnosis-manifest.json')]
    require(not any(path.exists() or path.is_symlink() for path in targets), 'artifact_collision')
    manifest, retrieval = frozen(output)
    reviews = load_review_inputs()  # First review-only open is after frozen().
    before = {name: file_binding(path) for name, path in REVIEW_PATHS.items()}
    rows = diagnostic_rows(retrieval, reviews)
    body, summary = jsonl_bytes(rows), diagnostic_summary(rows, manifest)
    require(before == {name: file_binding(path) for name, path in REVIEW_PATHS.items()}, 'review_binding_changed')
    marker = {'format_version': 1, 'stage': 'A15_diagnosis_frozen',
        'execution_manifest_sha256': digest((output / 'execution-manifest.json').read_bytes()),
        'review_bindings': before, 'diagnostics_sha256': digest(body), 'summary_sha256': digest(encoded(summary)),
        'rows': len(rows), 'human_review_status': 'human_pending', 'formal_retrieval_or_answer_score': None}
    write_new(targets[0], body)
    write_new(targets[1], encoded(summary))
    write_new(targets[2], encoded(marker))
    return {'action': 'diagnose', 'rows': len(rows), 'formal_score': None, 'provider_calls': 0}


def check(output):
    output = output_path(output)
    manifest, retrieval = frozen(output)
    require(all((output / name).is_file() and not (output / name).is_symlink() for name in
                ('diagnostics.jsonl', 'diagnostics.json', 'diagnosis-manifest.json')), 'diagnosis_phase_missing')
    marker = read_json(output / 'diagnosis-manifest.json')
    require(marker.get('stage') == 'A15_diagnosis_frozen' and marker.get('format_version') == 1 and
        marker.get('execution_manifest_sha256') == digest((output / 'execution-manifest.json').read_bytes()) and
        marker.get('review_bindings') == {name: file_binding(path) for name, path in REVIEW_PATHS.items()},
        'review_binding_changed')
    body, summary_body = (output / 'diagnostics.jsonl').read_bytes(), (output / 'diagnostics.json').read_bytes()
    require(digest(body) == marker.get('diagnostics_sha256') and digest(summary_body) == marker.get('summary_sha256'),
            'diagnosis_artifact_changed')
    rows = diagnostic_rows(retrieval, load_review_inputs())
    require(body == jsonl_bytes(rows) and summary_body == encoded(diagnostic_summary(rows, manifest)) and
            marker.get('rows') == len(rows) and marker.get('human_review_status') == 'human_pending' and
            marker.get('formal_retrieval_or_answer_score') is None, 'diagnosis_recomputation_mismatch')
    return {'action': 'check', 'passed': True, 'rows': len(rows), 'read_only': True, 'provider_calls': 0}


def main(argv=None):
    parser = SafeParser(description=__doc__)
    parser.add_argument('command', choices=('retrieve', 'diagnose', 'check'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = {'retrieve': retrieve, 'diagnose': diagnose, 'check': check}[args.command](args.output)
    except Exception as error:
        code = str(error) if type(error) is DiagnosticError and str(error) in SAFE_CODES else 'operation_failed'
        print(json.dumps({'status': 'rejected', 'code': code, 'provider_calls': 0}))
        return 2
    print(json.dumps({'status': 'passed', **result}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
