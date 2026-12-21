#!/usr/bin/env python3
"""A16 offline frozen-glossary contrast diagnostics, never answer scoring.

Retrieval receives only original query strings. Review scope/operation/anchors
are opened after retrieval, code, glossary and source hashes are verified.
No production integration, model, network, database or runtime instance.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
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

from experiments.airline_rag import run_a15_diagnostics as a15
from experiments.airline_rag.bilingual_query import BilingualQueryAdapter
from support_workbench.airline import policy_index
from support_workbench.airline.policy_index import PolicyIndex

CANDIDATE = ROOT / 'data/candidates/airline-rag-a16'
INPUTS = CANDIDATE / 'development/inputs.jsonl'
EXPECTATIONS = CANDIDATE / 'review-only/expectations.json'
FREEZE = ROOT / 'evidence/airline-a16-rag-contrasts-20261117/candidate-freeze.json'
REGISTRY = ROOT / 'experiments/airline_rag/bilingual_glossary_v0.json'
CONFIG = {'format_version': 1, 'methods': ['raw_bm25', 'bilingual_glossary_bm25'],
    'top_k': 3, 'parent_context_character_budget': 6000, 'indexed_field': 'text',
    'glossary_profile': 'unchanged_A15_38_concepts', 'case_routing': False,
    'original_query_rewritten': False, 'model_calls': 0, 'network_calls': 0, 'production_change': False}
SCOPES = frozenset({'source_supported', 'clarification_needed', 'out_of_scope'})
SAFE_CODES = frozenset({'invalid_argument', 'output_path_invalid', 'output_already_exists',
    'artifact_collision', 'input_invalid', 'freeze_invalid', 'freeze_binding_changed',
    'retrieval_phase_missing', 'retrieval_manifest_invalid', 'execution_binding_changed',
    'retrieval_artifact_changed', 'retrieval_recomputation_mismatch', 'source_snapshot_changed',
    'diagnosis_phase_missing', 'diagnosis_artifact_changed', 'diagnosis_recomputation_mismatch',
    'expectations_binding_changed', 'expectation_invalid', 'anchor_invalid', 'coverage_input_invalid',
    'retrieval_failed', 'operation_failed'})


class ContrastError(ValueError):
    """Finite local codes only; never include an exception, query or path."""


def require(condition, code):
    if not condition:
        raise ContrastError(code)


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, 'airline A16 contrast rejected: invalid_argument\n')


encoded, digest, jsonl_bytes = a15.encoded, a15.digest, a15.jsonl_bytes


def safe_file(path):
    path = Path(path)
    require(path.is_file() and not path.is_symlink() and path.resolve() == path.absolute(), 'input_invalid')
    return path


def read_json(path):
    return json.loads(safe_file(path).read_bytes())


def file_binding(path):
    body = safe_file(path).read_bytes()
    return {'bytes': len(body), 'sha256': digest(body)}


def write_new(path, body):
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    except FileExistsError:
        raise ContrastError('artifact_collision') from None
    with os.fdopen(descriptor, 'wb') as stream:
        stream.write(body)
        stream.flush()
        os.fsync(stream.fileno())


def output_path(value, *, new=False):
    path, evidence = Path(value).absolute(), ROOT / 'evidence'
    require(ROOT.resolve() == ROOT and evidence.is_dir() and not evidence.is_symlink() and
        evidence.resolve() == evidence and path.parent == evidence and not path.is_symlink(), 'output_path_invalid')
    require(not path.exists() if new else path.is_dir(), 'output_already_exists' if new else 'retrieval_phase_missing')
    return path


def public_paths():
    """Absolute explicit paths required in the externally prepared freeze."""
    paths = [Path(__file__).resolve(), ROOT / 'experiments/airline_rag/run_a15_diagnostics.py',
        ROOT / 'experiments/airline_rag/bilingual_query.py', REGISTRY,
        ROOT / 'src/support_workbench/airline/policy_index.py', ROOT / 'requirements/airline-agent.lock', INPUTS]
    paths += [ROOT / 'data/candidates/airline-rag-v1' / relative for relative in policy_index._ASSETS]
    return list(dict.fromkeys(paths))


def load_freeze():
    freeze = read_json(FREEZE)
    require(type(freeze) is dict and type(freeze.get('format_version')) is int and
        freeze['format_version'] == 1 and type(freeze.get('bindings')) is dict, 'freeze_invalid')
    public = {str(path.relative_to(ROOT)): path for path in public_paths()}
    review_relative = str(EXPECTATIONS.relative_to(ROOT))
    require(set(freeze['bindings']) == set(public) | {review_relative}, 'freeze_invalid')
    for relative, binding in freeze['bindings'].items():
        require(type(relative) is str and Path(relative).as_posix() == relative and
            not Path(relative).is_absolute() and '..' not in Path(relative).parts and
            type(binding) is dict and set(binding) == {'bytes', 'sha256'} and
            type(binding['bytes']) is int and binding['bytes'] >= 0 and
            type(binding['sha256']) is str and re.fullmatch('[0-9a-f]{64}', binding['sha256']) is not None,
            'freeze_invalid')
        if relative in public:
            require(file_binding(public[relative]) == binding, 'freeze_binding_changed')
        # The review path is deliberately not stat'ed or opened in this phase.
    return freeze


def source_bindings(freeze):
    public = {str(path.relative_to(ROOT)): file_binding(path) for path in public_paths()}
    require(all(freeze['bindings'].get(relative) == binding for relative, binding in public.items()),
            'freeze_binding_changed')
    public[str(FREEZE.relative_to(ROOT))] = file_binding(FREEZE)
    return public


def load_retrieval_inputs():
    freeze = load_freeze()
    questions = [json.loads(line) for line in safe_file(INPUTS).read_bytes().decode().splitlines()]
    require(type(questions) is list and len(questions) == 24 and all(type(row) is dict and
        set(row) == {'case_id', 'input'} and type(row['case_id']) is str and
        re.fullmatch('[A-Za-z0-9_-]{1,128}', row['case_id']) is not None and
        type(row['input']) is str and 0 < len(row['input']) <= 1024 and bool(row['input'].strip()) for row in questions) and
        len({row['case_id'] for row in questions}) == len(questions), 'input_invalid')
    index = PolicyIndex.load()
    adapter = BilingualQueryAdapter(read_json(REGISTRY), index.full_policy()['text'])
    return index, questions, adapter, freeze


def retrieval_rows(index, questions, adapter):
    try:
        # This helper takes only explicit arguments and never opens review data
        # or modifies any A15 globals. The adapter receives no case identifier.
        return a15.retrieval_rows(index, questions, adapter)
    except a15.DiagnosticError:
        raise ContrastError('retrieval_failed') from None


def glossary_reference(adapter):
    return {'source_sha256': policy_index.SOURCE_SHA256, 'profile_frozen': True,
        'translation_status': 'AI_authored_human_pending_not_source_translation',
        'english_literal_source_bindings': adapter.glossary_bindings()}


def full_reference(index):
    return {**index.full_policy(), 'comparison_only': True, 'ranked_method': False,
            'generation_performed': False, 'generation_tokens': None}


def execution_manifest(index, questions, body, glossary, full, freeze):
    return {'format_version': 1, 'stage': 'A16_retrieval_frozen_before_expectations_read',
        'config': deepcopy(CONFIG), 'config_sha256': digest(encoded(CONFIG)),
        'source_bindings': source_bindings(freeze), 'candidate_freeze_sha256': file_binding(FREEZE)['sha256'],
        'expectations_frozen_binding': deepcopy(freeze['bindings'][str(EXPECTATIONS.relative_to(ROOT))]),
        'index_metadata': index.metadata(), 'cases': len(questions), 'rows': len(questions) * 2,
        'retrieval_sha256': digest(body), 'glossary_source_anchors_sha256': digest(encoded(glossary)),
        'full_policy_reference_sha256': digest(encoded(full)), 'full_policy_characters': len(full['text']),
        'full_policy_not_subject_to_top3_or_parent_budget': True,
        'expectations_read': False, 'case_id_forwarded_to_adapter': False, 'case_routing': False,
        'glossary_retuned': False, 'independent_gold': False, 'formal_score': None,
        'human_review_status': 'human_pending', 'provider_calls': 0, 'generation_performed': False,
        'environment': {'python': platform.python_version(), 'unicode': unicodedata.unidata_version}}


def snapshot_sources(output, bindings):
    for relative, binding in bindings.items():
        require(file_binding(ROOT / relative) == binding, 'execution_binding_changed')
        target = output / 'executed-source' / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, target)
    write_new(output / 'source-snapshot.json', encoded(bindings))


def retrieve(output):
    output = output_path(output, new=True)
    index, questions, adapter, freeze = load_retrieval_inputs()
    before = source_bindings(freeze)
    rows = retrieval_rows(index, questions, adapter)
    body, glossary, full = jsonl_bytes(rows), glossary_reference(adapter), full_reference(index)
    manifest = execution_manifest(index, questions, body, glossary, full, freeze)
    require(before == manifest['source_bindings'], 'execution_binding_changed')
    output.mkdir()
    snapshot_sources(output, before)
    write_new(output / 'retrieval.jsonl', body)
    write_new(output / 'glossary-source-anchors.json', encoded(glossary))
    write_new(output / 'full-policy-reference.json', encoded(full))
    write_new(output / 'execution-manifest.json', encoded(manifest))
    return {'action': 'retrieve', 'rows': len(rows), 'expectations_read': False, 'provider_calls': 0}


def frozen(output):
    output = output_path(output)
    files = ('execution-manifest.json', 'retrieval.jsonl', 'glossary-source-anchors.json',
             'full-policy-reference.json', 'source-snapshot.json')
    require(all((output / name).is_file() and not (output / name).is_symlink() for name in files),
            'retrieval_phase_missing')
    manifest = read_json(output / 'execution-manifest.json')
    freeze = load_freeze()
    require(type(manifest) is dict and manifest.get('format_version') == 1 and
        manifest.get('stage') == 'A16_retrieval_frozen_before_expectations_read' and
        manifest.get('config') == CONFIG and manifest.get('config_sha256') == digest(encoded(CONFIG)) and
        manifest.get('expectations_read') is False, 'retrieval_manifest_invalid')
    bindings = source_bindings(freeze)
    require(manifest.get('source_bindings') == bindings, 'execution_binding_changed')
    require(read_json(output / 'source-snapshot.json') == bindings, 'source_snapshot_changed')
    for relative, binding in bindings.items():
        require(file_binding(output / 'executed-source' / relative) == binding, 'source_snapshot_changed')
    body = safe_file(output / 'retrieval.jsonl').read_bytes()
    glossary_body = safe_file(output / 'glossary-source-anchors.json').read_bytes()
    full_body = safe_file(output / 'full-policy-reference.json').read_bytes()
    require(digest(body) == manifest.get('retrieval_sha256') and
        digest(glossary_body) == manifest.get('glossary_source_anchors_sha256') and
        digest(full_body) == manifest.get('full_policy_reference_sha256'), 'retrieval_artifact_changed')
    index, questions, adapter, current_freeze = load_retrieval_inputs()
    rows, glossary, full = retrieval_rows(index, questions, adapter), glossary_reference(adapter), full_reference(index)
    require(body == jsonl_bytes(rows) and glossary_body == encoded(glossary) and full_body == encoded(full) and
        safe_file(output / 'execution-manifest.json').read_bytes() ==
            encoded(execution_manifest(index, questions, body, glossary, full, current_freeze)),
        'retrieval_recomputation_mismatch')
    return manifest, rows


def line_anchor(anchor, source):
    require(type(anchor) is dict and type(anchor.get('line_start')) is int and
        type(anchor.get('line_end')) is int and type(anchor.get('quote')) is str, 'anchor_invalid')
    lines = source.splitlines(keepends=True)
    start, end = anchor['line_start'], anchor['line_end']
    require(1 <= start <= end <= len(lines), 'anchor_invalid')
    quote = ''.join(lines[start - 1:end])
    require(anchor['quote'] == quote and bool(quote), 'anchor_invalid')
    left, right = sum(map(len, lines[:start - 1])), sum(map(len, lines[:end]))
    canonical = {'source_id': policy_index.SOURCE_ID, 'source_sha256': policy_index.SOURCE_SHA256,
        'policy_version': policy_index.POLICY_VERSION, 'line_start': start, 'line_end': end,
        'quote': quote, 'char_start': left, 'char_end': right,
        'utf8_byte_start': len(source[:left].encode()), 'utf8_byte_end': len(source[:right].encode())}
    require(all(key not in anchor or anchor[key] == value for key, value in canonical.items()), 'anchor_invalid')
    return canonical


def normalize_groups(groups, source):
    require(type(groups) is list and len(groups) <= 32, 'expectation_invalid')
    result = []
    for group in groups:
        require(type(group) is dict and set(group) == {'group_id', 'description', 'alternatives'} and
            type(group['group_id']) is str and 0 < len(group['group_id']) <= 128 and
            type(group['description']) is str and 0 < len(group['description']) <= 3000 and
            type(group['alternatives']) is list and len(group['alternatives']) <= 16, 'expectation_invalid')
        alternatives = []
        for alternative in group['alternatives']:
            require(type(alternative) is list and 0 < len(alternative) <= 32, 'expectation_invalid')
            alternatives.append([line_anchor(anchor, source) for anchor in alternative])
        result.append({**group, 'alternatives': alternatives})
    require(len({group['group_id'] for group in result}) == len(result), 'expectation_invalid')
    return result


def load_expectations(index, questions, freeze):
    # No caller may open this material until frozen() succeeds.
    require(file_binding(EXPECTATIONS) == freeze['bindings'][str(EXPECTATIONS.relative_to(ROOT))],
            'expectations_binding_changed')
    document = read_json(EXPECTATIONS)
    require(type(document) is dict and type(document.get('format_version')) is int and
        document['format_version'] == 1 and type(document.get('cases')) is list and
        len(document['cases']) == len(questions) and document.get('status') == 'human_pending' and
        document.get('author_saw_development_inputs') is True and document.get('holdout') is False,
        'expectation_invalid')
    if 'source_sha256' in document:
        require(document['source_sha256'] == policy_index.SOURCE_SHA256, 'expectation_invalid')
    required = {'case_id', 'family', 'language', 'status', 'scope', 'intended_operation',
                'fact_groups', 'forbidden_inferences', 'notes'}
    cases, source = {}, index.full_policy()['text']
    for case in document['cases']:
        require(type(case) is dict and required <= set(case) and set(case) <= required | {'context_groups'} and
            type(case['case_id']) is str and case['case_id'] not in cases and
            type(case['family']) is str and 0 < len(case['family']) <= 128 and
            type(case['language']) is str and case['language'] in {'en', 'zh', 'mixed'} and
            case['status'] == 'human_pending' and type(case['scope']) is str and
            case['scope'] in SCOPES and type(case['intended_operation']) is str and
            0 < len(case['intended_operation']) <= 2000 and type(case['forbidden_inferences']) is list and
            all(type(value) is str for value in case['forbidden_inferences']) and
            (type(case['notes']) is str or type(case['notes']) is list and all(type(v) is str for v in case['notes'])),
            'expectation_invalid')
        require(case['scope'] != 'out_of_scope' or case['fact_groups'] == [], 'expectation_invalid')
        cases[case['case_id']] = {**case, 'fact_groups': normalize_groups(case['fact_groups'], source),
                                'context_groups': normalize_groups(case.get('context_groups', []), source)}
    require(set(cases) == {question['case_id'] for question in questions}, 'expectation_invalid')
    return cases


def group_availability(groups, records, policy_version):
    if not groups:
        return None
    values = []
    for group in groups:
        alternatives = []
        for anchors in group['alternatives']:
            require(type(anchors) is list and bool(anchors), 'expectation_invalid')
            try:
                availability = a15.anchor_availability(anchors, records, policy_version)
            except a15.DiagnosticError:
                raise ContrastError('coverage_input_invalid') from None
            require(availability is not None, 'expectation_invalid')
            alternatives.append(availability)
        values.append({'group_id': group['group_id'], 'alternatives': alternatives,
            'any_alternative_available': any(alt['all_proposed_present'] for alt in alternatives) if alternatives else None})
    flags = [value['any_alternative_available'] for value in values if value['any_alternative_available'] is not None]
    if not flags:
        return None
    return {'groups': values, 'groups_with_source_alternatives': len(flags),
        'groups_without_source_alternatives': len(values) - len(flags), 'available_groups': sum(flags),
        'all_groups_available': all(flags) if len(flags) == len(values) else None}


def case_support_availability(case, records, policy_version):
    if case['scope'] == 'out_of_scope':
        require(case['fact_groups'] == [], 'expectation_invalid')
        return None
    return group_availability(case['fact_groups'], records, policy_version)


def diagnostic_rows(rows, index, cases):
    source = index.full_policy()['text']
    lines = source.splitlines(keepends=True)
    global_anchor = line_anchor({'line_start': 7, 'line_end': 7, 'quote': lines[6]}, source)
    all_chapters = re.findall(r'^## (.+)$', source, flags=re.MULTILINE)
    results = []
    for row in rows:
        case = cases[row['case_id']]
        children = [index.read(hit['evidence_id']) for hit in row['hits']]
        parents = [index.read(parent_id) for parent_id in row['expanded_parent_ids']]
        raw_chapters = list(dict.fromkeys(hit['parent_chapter'] for hit in row['hits']))
        contexts = {}
        for name, records, chapters in (('raw_child', children, raw_chapters),
            ('expanded_parent', parents, row['expanded_parent_chapters']),
            ('full_policy_reference', [index.full_policy()], all_chapters)):
            contexts[name] = {'positive_source_support': case_support_availability(case, records, row['policy_version']),
                'context_group_availability': group_availability(case['context_groups'], records, row['policy_version']),
                'global_line7_available': a15.anchor_availability([global_anchor], records, row['policy_version'])['all_proposed_present'],
                'chapters': chapters, 'book_and_modify_both_present': {'Book flight', 'Modify flight'} <= set(chapters)}
        results.append({'case_id': row['case_id'], 'method': row['method'], 'family': case['family'],
            'language': case['language'], 'scope': case['scope'], 'intended_operation': case['intended_operation'],
            'human_review_status': 'human_pending', 'formal_retrieval_or_answer_score': None,
            'nonempty_candidates': bool(row['hits']),
            'top_child_parent_chapter': row['hits'][0]['parent_chapter'] if row['hits'] else None,
            'expanded_parent_chapters': row['expanded_parent_chapters'],
            'query_corpus_token_intersection': row['query_corpus_token_intersection'],
            'unmapped_han_spans': row['query_expansion'].get('unmapped_han_spans', []) if row['query_expansion'] else None,
            'raw_context_characters': row['raw_context_characters'],
            'expanded_context_characters': row['expanded_context_characters'], 'contexts': contexts,
            'forbidden_inferences_for_human_review': case['forbidden_inferences'], 'notes': case['notes'],
            'scope_and_operation_added_only_after_frozen_retrieval': True,
            'generated_answer_or_routing_evaluated': False})
    return results


def diagnostic_summary(rows, manifest):
    summary = []
    for method in CONFIG['methods']:
        for scope in sorted({row['scope'] for row in rows}):
            group = [row for row in rows if row['method'] == method and row['scope'] == scope]
            positive = [row['contexts']['expanded_parent']['positive_source_support'] for row in group]
            specified = [value for value in positive if value is not None and type(value['all_groups_available']) is bool]
            summary.append({'method': method, 'scope': scope, 'cases': len(group),
                'nonempty_candidates': sum(row['nonempty_candidates'] for row in group),
                'fully_specified_source_proposals': len(specified),
                'all_proposed_source_support_available': sum(value['all_groups_available'] for value in specified),
                'positive_source_support_null': sum(value is None for value in positive),
                'global_line7_available_in_parent_context': sum(row['contexts']['expanded_parent']['global_line7_available'] for row in group),
                'book_and_modify_both_in_parent_context': sum(row['contexts']['expanded_parent']['book_and_modify_both_present'] for row in group),
                'expanded_context_characters_total': sum(row['expanded_context_characters'] for row in group)})
    require(all(row['contexts'][name]['positive_source_support'] is None for row in rows
        if row['scope'] == 'out_of_scope' for name in row['contexts']), 'expectation_invalid')
    return {'status': 'pending_source_availability_diagnostics_not_answer_or_routing_scores',
        'cases': len(rows) // 2, 'rows': len(rows), 'families': len({row['family'] for row in rows}),
        'summary': summary, 'retrieval_sha256': manifest['retrieval_sha256'],
        'human_review_status': 'human_pending', 'formal_retrieval_or_answer_score': None,
        'provider_calls': 0, 'generation_performed': False, 'generation_tokens': None,
        'production_change': False, 'glossary_retuned': False, 'independent_gold': False,
        'expectations_read_only_after_retrieval_verified': True,
        'full_policy_reference': {'characters': manifest['full_policy_characters'], 'complete': True,
            'ranked_method': False, 'top3_parent_budget_applies': False},
        'limitations': ['AI-authored contrast expectations are human_pending and are not an independent approved gold set.',
            'Context availability is not answer correctness, operation routing, tool authority or execution quality.',
            'Out-of-scope positive support is always null; context-only source groups remain separate.',
            'Book/Modify chapter co-occurrence and global-line presence are observations, not correct-action decisions.',
            'The frozen bilingual glossary is unchanged; unknown, mixed and negative wording is not a full translation.']}


def diagnose(output):
    output = output_path(output)
    targets = [output / name for name in ('diagnostics.jsonl', 'diagnostics.json', 'diagnosis-manifest.json',
        'normalized-expectations.json', 'review-source-expectations.json')]
    require(not any(path.exists() or path.is_symlink() for path in targets), 'artifact_collision')
    manifest, retrieval = frozen(output)
    index, questions, _, freeze = load_retrieval_inputs()
    cases = load_expectations(index, questions, freeze)
    rows = diagnostic_rows(retrieval, index, cases)
    body, summary = jsonl_bytes(rows), diagnostic_summary(rows, manifest)
    review_body = safe_file(EXPECTATIONS).read_bytes()
    review_binding = {'bytes': len(review_body), 'sha256': digest(review_body)}
    require(review_binding == freeze['bindings'][str(EXPECTATIONS.relative_to(ROOT))], 'expectations_binding_changed')
    normalized = {'human_review_status': 'human_pending', 'status': 'human_pending',
        'author_saw_development_inputs': True, 'holdout': False, 'source_sha256': policy_index.SOURCE_SHA256,
                  'cases': [cases[question['case_id']] for question in questions]}
    marker = {'format_version': 1, 'stage': 'A16_diagnosis_frozen',
        'execution_manifest_sha256': file_binding(output / 'execution-manifest.json')['sha256'],
        'expectations_binding': review_binding, 'review_source_binding': review_binding,
        'diagnostics_sha256': digest(body),
        'summary_sha256': digest(encoded(summary)), 'normalized_expectations_sha256': digest(encoded(normalized)),
        'rows': len(rows), 'human_review_status': 'human_pending', 'formal_score': None}
    write_new(output / 'normalized-expectations.json', encoded(normalized))
    write_new(output / 'review-source-expectations.json', review_body)
    write_new(targets[0], body)
    write_new(targets[1], encoded(summary))
    write_new(targets[2], encoded(marker))
    return {'action': 'diagnose', 'rows': len(rows), 'formal_score': None, 'provider_calls': 0}


def check(output):
    output = output_path(output)
    manifest, retrieval = frozen(output)
    files = ('diagnostics.jsonl', 'diagnostics.json', 'normalized-expectations.json', 'diagnosis-manifest.json',
             'review-source-expectations.json')
    require(all((output / name).is_file() and not (output / name).is_symlink() for name in files), 'diagnosis_phase_missing')
    marker = read_json(output / 'diagnosis-manifest.json')
    freeze = load_freeze()
    require(marker.get('format_version') == 1 and marker.get('stage') == 'A16_diagnosis_frozen' and
        marker.get('execution_manifest_sha256') == file_binding(output / 'execution-manifest.json')['sha256'] and
        marker.get('expectations_binding') == marker.get('review_source_binding') ==
        file_binding(EXPECTATIONS) == file_binding(output / 'review-source-expectations.json') ==
        freeze['bindings'][str(EXPECTATIONS.relative_to(ROOT))],
        'expectations_binding_changed')
    body, summary_body = safe_file(output / 'diagnostics.jsonl').read_bytes(), safe_file(output / 'diagnostics.json').read_bytes()
    normalized_body = safe_file(output / 'normalized-expectations.json').read_bytes()
    require(digest(body) == marker.get('diagnostics_sha256') and digest(summary_body) == marker.get('summary_sha256') and
        digest(normalized_body) == marker.get('normalized_expectations_sha256'), 'diagnosis_artifact_changed')
    index, questions, _, freeze = load_retrieval_inputs()
    cases = load_expectations(index, questions, freeze)
    rows = diagnostic_rows(retrieval, index, cases)
    normalized = {'human_review_status': 'human_pending', 'status': 'human_pending',
        'author_saw_development_inputs': True, 'holdout': False, 'source_sha256': policy_index.SOURCE_SHA256,
                  'cases': [cases[question['case_id']] for question in questions]}
    require(body == jsonl_bytes(rows) and summary_body == encoded(diagnostic_summary(rows, manifest)) and
        normalized_body == encoded(normalized) and marker.get('rows') == len(rows) and
        marker.get('human_review_status') == 'human_pending' and marker.get('formal_score') is None,
        'diagnosis_recomputation_mismatch')
    return {'action': 'check', 'passed': True, 'rows': len(rows), 'read_only': True, 'provider_calls': 0}


def main(argv=None):
    parser = SafeParser(description=__doc__)
    parser.add_argument('command', choices=('retrieve', 'diagnose', 'check'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = {'retrieve': retrieve, 'diagnose': diagnose, 'check': check}[args.command](args.output)
    except Exception as error:
        code = str(error) if type(error) is ContrastError and str(error) in SAFE_CODES else 'operation_failed'
        print(json.dumps({'status': 'rejected', 'code': code, 'provider_calls': 0}))
        return 2
    print(json.dumps({'status': 'passed', **result}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
