"""Offline review packet and retrieval diagnostics; never dispatches a model.

The PostgreSQL probe injects a fresh, populated store. Reviewer-only labels and
diagnostic queries are kept outside the separate model-input file.
"""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from support_workbench.querying import PROFILE
INPUTS = ('data/development.json', 'data/development-rubric-v1.json', 'data/corpus-v1.json')
PILOT = ('DEV-007', 'DEV-008')
RETRIEVAL_SOURCES = ('src/support_workbench/querying.py', 'src/support_workbench/knowledge.py',
                     'src/support_workbench/postgres.py')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_inputs():
    cases, rubric, corpus = [json.loads((ROOT / name).read_text()) for name in INPUTS]
    if len({c['case_id'] for c in cases}) != len(cases):
        raise ValueError('duplicate_case_id')
    rules = {r['case_id']: r for r in rubric['cases']}
    if len(rules) != len(rubric['cases']) or set(rules) != {c['case_id'] for c in cases}:
        raise ValueError('rubric_case_mismatch')
    sources = {}
    for case in cases:
        for ref in case['evidence_refs']:
            sources[ref['path']] = ref['sha256']
    for record in corpus['records']:
        for part in record['provenance']['parts']:
            sources['reference/fastapi/' + part['path']] = part['sha256']
    for name, expected in sources.items():
        path = (ROOT / name).resolve()
        if not path.is_relative_to(ROOT / 'reference/fastapi') or digest(path) != expected:
            raise ValueError('reference_integrity_mismatch')
    return cases, rubric, corpus, sources


def make_packet(store, principal, workspace):
    cases, rubric, corpus, sources = load_inputs()
    rules = {r['case_id']: r for r in rubric['cases']}
    rows = []
    for case in cases:
        rule = rules[case['case_id']]
        version = case['environment']['version']
        paths = {r['path'].removeprefix('reference/fastapi/') for r in case['evidence_refs']}
        covered = [r for r in corpus['records'] if any(p['path'] in paths for p in r['provenance']['parts'])]
        exact = [r['source_key'] for r in covered if r['version'] == version]
        searches = {}
        for name, query in [('original_question', case['question']), ('manual_diagnostic', rule['diagnostic_query'])]:
            searches[name] = {'query': query, 'result': store.search(principal, query=query,
                version=version, expected_workspace=workspace)}
        rows.append({'case_id': case['case_id'], 'case': case, 'proposed_rubric': rule,
                     'source_keys_at_any_version': [r['source_key'] for r in covered],
                     'source_keys_at_exact_version': exact, 'retrieval': searches,
                     'semantic_support': 'human_pending', 'scores': None})
    retrievers = {v['result']['retriever'] for r in rows for v in r['retrieval'].values()}
    if len(retrievers) != 1:
        raise ValueError('mixed_retrievers')
    return {'schema_version': 1, 'scope': 'development review preparation; not model evaluation',
            'inputs': {name: digest(ROOT / name) for name in INPUTS}, 'sources': sources,
            'retriever': retrievers.pop(), 'limit': 5, 'query_profile': PROFILE,
            'retrieval_implementation': {name: digest(ROOT / name) for name in RETRIEVAL_SOURCES},
            'reference_mapping': 'source path overlap only; not human relevance or claim-support labels',
            'scoring_policy': rubric['scoring'], 'critical_failures': rubric['policy']['critical_failures'],
            'summary': {'candidates': len(rows),
                'original_question_nonempty': sum(bool(r['retrieval']['original_question']['result']['hits']) for r in rows),
                'manual_diagnostic_nonempty': sum(bool(r['retrieval']['manual_diagnostic']['result']['hits']) for r in rows),
                'positive_candidates': [r['case_id'] for r in rows if 'answer' in r['proposed_rubric']['acceptable_actions']],
                'human_approved': 0, 'quality_scores': None, 'recall_at_k': None, 'mrr': None},
            'model_calls': 0, 'model_cost': 0, 'cases': rows}


def write_json(path, value):
    with path.open('x') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def write_packet(output, packet):
    """Only create new files; never updates the source data or existing reviews."""
    output = Path(output)
    names = ['review-packet.json', 'review-packet.md', 'review-decisions.json',
             'model-inputs.jsonl', 'evaluation-plan.json']
    if any((output / name).exists() for name in names):
        raise ValueError('new_review_files_required')
    write_json(output / names[0], packet)
    packet_hash = digest(output / names[0])
    review = {'schema_version': 1, 'packet_sha256': packet_hash,
              'scope': 'human declarations; structural validation is not identity verification or model-call authorization',
              'cases': [{'case_id': row['case_id'], 'status': 'human_pending', 'reviewer': None,
                         'reviewed_at': None, 'notes': None,
                         'checks': {'rewrite_fidelity': None, 'source_and_version': None,
                                    'proposed_actions_and_points': None}}
                        for row in packet['cases']]}
    write_json(output / names[2], review)
    # Only this file can become model task input. Expected answers, reference IDs,
    # manual English queries and reviewer decisions are deliberately absent.
    with (output / names[3]).open('x') as stream:
        for row in packet['cases']:
            case = row['case']
            stream.write(json.dumps({'case_id': case['case_id'], 'input': {
                'question': case['question'], 'version': case['environment']['version']}}, ensure_ascii=False) + '\n')
    plan = {'schema_version': 1, 'status': 'proposed_not_authorized', 'packet_sha256': packet_hash,
            'scope': 'two synthetic development candidates; not held-out or public-case generalization evidence',
            'proposed_cases': list(PILOT),
            'common': {'corpus_sha256': packet['inputs']['data/corpus-v1.json'],
                       'retriever': packet['retriever'], 'retrieval_limit': 5,
                       'query_preprocessing': packet['query_profile'],
                       'retrieval_implementation': packet['retrieval_implementation'],
                       'version_policy': 'exact; unknown never defaults to latest',
                       'identity_and_snapshot': 'same workspace reader and unchanged corpus for both arms',
                       'model_provider': None, 'model_name': None, 'temperature': None,
                       'hidden_model_retrieval': False, 'automatic_provider_retries': False},
            'arms': {'fixed_rag': {'model_calls_max_per_case': 1, 'tool_calls_max_per_case': 1,
                                  'query': 'original question; no manual diagnostic query or expected labels'},
                     'agent': {'model_calls_max_per_case': 4, 'tool_calls_max_per_case': 6,
                               'tools': ['search_knowledge', 'read_evidence'],
                               'query': 'chosen from task and real tool feedback by model'}},
            'budget': {'max_model_dispatches': len(PILOT) * 5, 'max_tool_dispatches': len(PILOT) * 7,
                       'attempts_per_case_and_arm': 1, 'deadline_seconds_per_arm': 60,
                       'max_cost_currency': None, 'max_cost_amount': None,
                       'input_output_token_caps': None,
                       'uncertain_dispatch': 'count and stop; no automatic replay'},
            'report_required': ['per-arm outputs and stop reason', 'authorized tool/action trace',
                                'model/tool dispatch counts including failed and unknown',
                                'tokens and actual fees or explicitly unknown', 'latency per arm',
                                'human scoring with critical failures and individual cases'],
            'preconditions': ['human approval of selected cases', 'identical model and base retrieval config',
                              'review current original-question retrieval gap before spending model budget',
                              'explicit second-project authorization and monetary/token limits',
                              'provider adapter dispatch accounting and no-hidden-retry verification'],
            'real_provider_runner_implemented': False, 'model_calls': 0}
    write_json(output / names[4], plan)
    lines = ['# 十条开发样本人工审核包', '',
             '本文件由离线工具整理，所有审核仍待人工填写。没有模型答题、语义评分、Recall@K 或 MRR。', '',
             '编辑同目录 review-decisions.json；不要覆盖原始 data 文件。确认来源、改写和当前版本下的评分草案。', '',
             f"原始问题非空检索 {packet['summary']['original_question_nonempty']}/{len(packet['cases'])}；"
             f"人工英文诊断词非空 {packet['summary']['manual_diagnostic_nonempty']}/{len(packet['cases'])}。"
             '非空不等于相关或足以支持答案。', '',
             f"检索器：`{packet['retriever']}`；查询规则：`{packet['query_profile']}`，K≤5，精确版本。路径重合只用于来源清点。", '',
             '混合汉字/ASCII 查询只匹配 ASCII 字面词，省略的中文约束并未被理解；纯中文保留字面查询。命中只代表候选证据。', '',
             'model-inputs.jsonl 只有问题和版本，不含本审核包、评分点或人工诊断词；这些审核材料不能传给待测模型。', '']
    for row in packet['cases']:
        case, rule = row['case'], row['proposed_rubric']
        raw, diagnostic = [row['retrieval'][key]['result'] for key in ('original_question', 'manual_diagnostic')]
        lines += [f"## {case['case_id']} · {case['case_family']}", '', case['question'], '',
                  f"来源性质：{case['origin_kind']}；版本：{case['environment']['version']}；原预期：{case['expected_action']}。", '',
                  f"[原来源]({case['source_url']})" + ('（只作生成背景，不能证明私有插件根因）。' if case['case_id'] == 'DEV-010' else '。'), '',
                  f"当前资料下提议动作：{', '.join(rule['acceptable_actions'])}；唯一答案评分适用：{rule['answer_scoring']}。", '',
                  f"原问题命中 {len(raw['hits'])}；诊断词 `{rule['diagnostic_query']}` 命中 {len(diagnostic['hits'])}。", '',
                  f"同版本路径候选：{', '.join(row['source_keys_at_exact_version']) or '无'}。", '',
                  '提议必要点：', '', *['- ' + point for point in rule['profile_required_points']], '',
                  '禁项：', '', *['- ' + point for point in case['forbidden_claims']], '',
                  '参考文件（存在不表示已经入库或语义支撑）：', '']
        for ref in case['evidence_refs']:
            relative = os.path.relpath(ROOT / ref['path'], output)
            lines.append(f"- [{ref['path']}]({relative}) · {ref['section']} · SHA256 `{ref['sha256']}`")
        if not case['evidence_refs']:
            lines.append('- 无支持答案的参考文件。')
        lines += ['', '下一项资料工作：' + rule['next_data_action'], '',
                  '人工填写：改写忠实性、来源及版本、动作和必要点；审核人、带时区时间、备注；结论待审/认可/退修/排除。', '']
    with (output / names[1]).open('x') as stream:
        stream.write('\n'.join(lines))


def check_review(packet_path, decisions_path, selected):
    """Structural readiness only. Never changes review state or authorizes calls."""
    packet_path, decisions_path = Path(packet_path), Path(decisions_path)
    packet = json.loads(packet_path.read_text())
    decisions = json.loads(decisions_path.read_text())
    if (packet.get('query_profile') != PROFILE or packet.get('retrieval_implementation') !=
            {name: digest(ROOT / name) for name in RETRIEVAL_SOURCES}):
        raise ValueError('stale_or_unbound_retrieval_implementation')
    current_cases, current_rubric, _, current_sources = load_inputs()
    if (packet.get('inputs') != {name: digest(ROOT / name) for name in INPUTS}
            or packet.get('sources') != current_sources):
        raise ValueError('stale_packet_inputs')
    if decisions.get('packet_sha256') != digest(packet_path):
        raise ValueError('review_packet_binding_mismatch')
    cases = {r['case_id']: r for r in packet['cases']}
    rules = {r['case_id']: r for r in current_rubric['cases']}
    if (len(cases) != len(packet['cases']) or set(cases) != {c['case_id'] for c in current_cases}
            or any(cases[c['case_id']]['case'] != c
                   or cases[c['case_id']]['proposed_rubric'] != rules[c['case_id']]
                   or cases[c['case_id']]['scores'] is not None for c in current_cases)):
        raise ValueError('packet_labels_changed')
    reviews = {r['case_id']: r for r in decisions['cases']}
    if len(reviews) != len(decisions['cases']) or set(reviews) != set(cases):
        raise ValueError('review_case_mismatch')
    if not selected or len(set(selected)) != len(selected) or not set(selected) <= set(cases):
        raise ValueError('invalid_selected_cases')
    pending = []
    if any(r['status'] not in {'human_pending', 'approved', 'needs_revision', 'excluded'} for r in reviews.values()):
        raise ValueError('invalid_review_status')
    for cid in selected:
        row = reviews[cid]
        if row['status'] != 'approved':
            pending.append(cid)
            continue
        if not all(isinstance(row.get(k), str) and row[k].strip() for k in ('reviewer', 'reviewed_at', 'notes')):
            raise ValueError('incomplete_human_declaration')
        if datetime.fromisoformat(row['reviewed_at']).utcoffset() is None:
            raise ValueError('review_timestamp_timezone_required')
        checks = row.get('checks')
        if (not isinstance(checks, dict) or set(checks) != {'rewrite_fidelity', 'source_and_version', 'proposed_actions_and_points'}
                or not all(value is True for value in checks.values())):
            raise ValueError('incomplete_review_checks')
    return {'selected_cases': selected, 'data_review_ready': not pending, 'pending_or_unapproved': pending,
            'answer_scoring_excluded': [cid for cid in selected if not cases[cid]['proposed_rubric']['answer_scoring']],
            'human_identity_verified': False, 'execution_authorized': False,
            'real_provider_runner_implemented': False, 'model_calls': 0, 'quality_scores': None}
