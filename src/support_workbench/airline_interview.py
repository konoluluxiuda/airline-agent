"""A18 standalone interview hub over fixed, explicitly projected evidence.

Standard library only. No runtime discovery, credentials, provider, network,
database connection or service startup. Historical records use the unchanged
airline_delivery validator/exporter; current summaries read fixed report paths.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re

from . import airline_delivery as history

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = 'src/support_workbench/airline_interview_view.html'
MODULE = 'src/support_workbench/airline_interview.py'
SCRIPT = 'scripts/airline_interview.py'
STAGE = 'evidence/airline-a18-closeout-20261117/'
REVIEW_METADATA = STAGE + 'review-pack/review-template.json'
BATCH_PROPOSAL = STAGE + 'review-pack/live-batch-proposal.json'
A17 = 'evidence/airline-a17-candidate-20261117/'
A12_REPORT = 'evidence/airline-a12-postgres-deployment-20261117/report.json'
A13_REPORT = 'evidence/airline-a13-backup-restore-20261117/report.json'
FIXED_SHA256 = {
    A17 + 'report.json': '8b9cc0e4b871cf8aec6aa76f20194babb77d098c2f7df0071daa309a55113d05',
    A17 + 'full-airline-tests.json': 'd5b554b1a22a2ef2ab6c513970df0248d7c510845b15fc8a7b851290f4f056aa',
    A17 + 'completion-manifest.json': '7bde3b71906a48da8c094f607ea4667889455d66f9838bb0be89b59e048302f6',
    A12_REPORT: 'f6caf2aa14babfe650349304d7db0e93da65990c1b7ad57efb674d3ca52de423',
    A13_REPORT: 'd2bb3128c574d49de86b5f7ab8382e0a14a1bb7e0d503bd996e94733662195a3',
}
JSON_INPUTS = (*FIXED_SHA256, REVIEW_METADATA, BATCH_PROPOSAL)
RAW_INPUTS = (TEMPLATE, MODULE, SCRIPT)
ROOT_FILES = frozenset({'index.html', 'summary.json', 'manifest.json', 'README.txt', 'LICENSE'})
REAL_FILES = frozenset({'index.html', 'records.json', 'manifest.json', 'README.txt', 'LICENSE.tau2-bench'})
SAFE_CODES = frozenset({'input_not_allowlisted', 'fixed_input_unavailable', 'fixed_input_symlink',
    'fixed_input_too_large', 'fixed_input_changed', 'fixed_evidence_invalid', 'historical_evidence_invalid',
    'report_snapshot_mismatch', 'review_metadata_invalid', 'batch_proposal_invalid', 'template_marker_invalid',
    'output_path_invalid', 'output_already_exists', 'bundle_missing', 'bundle_files_invalid',
    'bundle_changed', 'source_changed_during_export', 'output_unavailable'})


class InterviewError(ValueError):
    """Finite public codes only; no untrusted text, path or exception detail."""


def _require(condition, code):
    if not condition:
        raise InterviewError(code)


def _sha(body):
    return hashlib.sha256(body).hexdigest()


def _encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n').encode()


def _bytes(relative):
    _require(relative in JSON_INPUTS + RAW_INPUTS, 'input_not_allowlisted')
    path = ROOT / relative
    _require(path.resolve() == path and not path.is_symlink(), 'fixed_input_symlink')
    _require(path.is_file(), 'fixed_input_unavailable')
    _require(path.stat().st_size <= 2_000_000, 'fixed_input_too_large')
    body = path.read_bytes()
    if relative in FIXED_SHA256:
        _require(_sha(body) == FIXED_SHA256[relative], 'fixed_input_changed')
    return body


def _json(relative):
    return json.loads(_bytes(relative))


def _safe(operation):
    try:
        return operation()
    except InterviewError:
        raise
    except history.DeliveryError:
        raise InterviewError('historical_evidence_invalid') from None
    except (OSError, KeyError, IndexError, TypeError, ValueError, ArithmeticError, RecursionError):
        raise InterviewError('fixed_evidence_invalid') from None


def source_bindings():
    """Fixed source names only; never recurse or follow report-provided paths."""
    current = {relative: _sha(_bytes(relative)) for relative in JSON_INPUTS + RAW_INPUTS}
    current.update({relative: _sha(history._bytes(relative))
                    for relative in history.JSON_INPUTS + history.RAW_INPUTS})
    return current


def _review_projection(document):
    _require(type(document) is dict and document.get('format_version') == 1 and
        document.get('status') == 'pending' and document.get('human_labels_approved') is False and
        document.get('reviewer_identity') is None and document.get('model_quality_score') is None and
        type(document.get('case_count')) is int and 0 < document['case_count'] <= 200 and
        isinstance(document.get('cases'), list) and len(document['cases']) == document['case_count'],
        'review_metadata_invalid')
    return {'case_count': document['case_count'], 'human_review_status': 'human_pending',
            'quality_score': None, 'approved': False}


def _batch_projection(document):
    _require(type(document) is dict and document.get('format_version') == 1 and
        document.get('status') == 'awaiting_explicit_budget_authorization' and
        document.get('physical_attempt_hard_ceiling') == 24 and
        document.get('proposed_usd_cost_hard_ceiling') == '3.00' and
        type(document.get('effective_authorized_additional_attempts')) is int and
        document['effective_authorized_additional_attempts'] == 0 and
        type(document.get('calls_executed_this_stage')) is int and document['calls_executed_this_stage'] == 0 and
        document.get('cost_incurred_this_stage_usd') == '0.00', 'batch_proposal_invalid')
    return {'status': 'proposal_only', 'proposed_calls': 24, 'proposed_budget_usd': '3.00',
            'effective_calls': 0, 'effective_budget_usd': '0.00', 'executed': False}


def _load_summary():
    records = history.load_records()
    a17, tests, complete, a12, a13 = [_json(relative) for relative in (
        A17 + 'report.json', A17 + 'full-airline-tests.json', A17 + 'completion-manifest.json',
        A12_REPORT, A13_REPORT)]
    _require(a17.get('stage') == 'A17' and a17.get('status') == 'completed' and
        a17.get('provider_calls') == 0 and a17.get('model_quality_score') is None and
        a17.get('human_review_status') == 'human_pending' and a17.get('actual_replay_checks') == 25 and
        a17.get('formal_replay_fixture_graph_runs') == 8 and a17.get('normal_fixture_models_tools') == [3, 3] and
        a17.get('raw_chinese_empty_models_tools') == [2, 2] and a17.get('production_pg_or_checkpoint_integration_added') is False and
        tests.get('tests') == a17.get('full_tests') == 592 and tests.get('skips') == a17.get('skips') == 0 and
        tests.get('exit_code') == 0 and tests.get('source_bindings_unchanged') is True,
        'report_snapshot_mismatch')
    _require(complete.get('format_version') == 1 and complete.get('human_review_status') == 'human_pending' and
        complete.get('formal_quality_score') is None and complete.get('report') == A17 + 'report.json',
        'report_snapshot_mismatch')
    for relative in (A17 + 'report.json', A17 + 'full-airline-tests.json'):
        binding = complete['bindings'].get(relative)
        body = _bytes(relative)
        _require(binding == {'bytes': len(body), 'sha256': _sha(body)}, 'report_snapshot_mismatch')
    _require(a12.get('stage') == 'A12' and a12.get('status') == 'completed' and
        a12.get('actual_deployment_checks') == 24 and a12.get('runtime_privilege_rejections') == 15 and
        a12.get('provider_calls') == 0 and a13.get('stage') == 'A13' and a13.get('status') == 'completed' and
        a13.get('actual_checks') == 28 and a13.get('restore_tables') == 13 and a13.get('restore_sequences') == 4 and
        a13.get('provider_calls') == 0 and a13.get('private_backups_in_evidence') is False,
        'report_snapshot_mismatch')
    review, batch = _review_projection(_json(REVIEW_METADATA)), _batch_projection(_json(BATCH_PROPOSAL))
    _require(records['snapshot']['real_calls'] == 8 and records['snapshot']['attempts_remaining'] == 0,
             'report_snapshot_mismatch')
    return {'format_version': 1, 'title': '航空客票变更与政策核验',
        'subtitle': '一个演示入口：业务替身交互、真实模型历史、工程边界',
        'model_quality_score': None, 'answer_quality_score': None, 'human_review_status': 'human_pending',
        'source': {'scenario_year': 2024, 'execution_year': 2026,
            'scenario': '固定 2024-05-15 EST 公开模拟源；非实时航空公司业务',
            'historical_execution': '2026 年保存的真实模型调用；不是当前重新调用',
            'license': 'MIT / tau2-bench', 'source_commit': history.COMMIT},
        'links': {'main_demo': 'http://127.0.0.1:18220', 'candidate_demo': 'http://127.0.0.1:18219',
                  'real_records': 'real-records/index.html'},
        'demonstrations': [
            {'title': '主演示：完整业务链', 'kind': 'fixture', 'href_key': 'main_demo',
             'description': 'A3 本地替身通过 Agent 工具查询订单、政策和航班，形成报价；旅客确认后，由办理人员模拟提交。'},
            {'title': '真实模型历史记录', 'kind': 'historical_real_model', 'href_key': 'real_records',
             'description': 'A5 四轮受限工具循环与 A7 单轮缺日期补问；原始历史投影保留，费用账本没有重置。'},
            {'title': '附加验证：候选检索回读', 'kind': 'fixture', 'href_key': 'candidate_demo',
             'description': 'A17 冻结别名展开、检索反馈与已见原文回读；首个父章不代表正确规则，不报价或办理。'}],
        'historical_models': {'calls': 8, 'protocol_rejections': 3, 'estimated_cost_usd': '0.004011',
            'attempts_remaining': 0, 'successful_business_case_rate': None,
            'cases': [{'title': 'A5 四轮方案', 'model_calls': 4, 'tool_calls': 4, 'outcome': '待确认历史方案；现已过期'},
                      {'title': 'A7 单轮补问', 'model_calls': 1, 'tool_calls': 1, 'outcome': '缺日期补问；未报价'}]},
        'current_engineering': {'through_stage': 'A17', 'historical_test_snapshot': 592,
            'test_snapshot_stage': 'A17', 'test_skips': 0, 'tests_are_quality_score': False,
            'candidate_replay_checks': 25, 'pg_deployment_checks': 24, 'backup_restore_checks': 28,
            'new_provider_calls': 0, 'normal_candidate_fixture_models_tools': [3, 3]},
        'engineering': [
            {'area': '并发', 'implemented': '本机持久队列、独立 Worker、幂等、租约 fencing 与原子预算。', 'evidence': 'A9–A12', 'limit': '单主机验证；不声称集群吞吐或多机容错。'},
            {'area': '存储', 'implemented': 'PostgreSQL 业务／队列账本、运行权限分离，13 表与4 序列一致恢复。', 'evidence': 'A12 / A13', 'limit': '冷备同机迁移要求原源仍在；不是源丢失灾备或在线 PITR。'},
            {'area': '分布式', 'implemented': 'API 与 Worker 进程分离、数据库时间租约、未知派发不自动重放。', 'evidence': 'A10–A13', 'limit': '无多机验收；原生 checkpoint 仅内存语义探针，未接生产。'},
            {'area': '异常兜底', 'implemented': '取消／修订／撤权隔离、超限停止、未知结果保留、旧源退役防双队列。', 'evidence': 'A5–A13', 'limit': '真实模型异常覆盖有限；不能从替身推断模型稳定性。'},
            {'area': '可观测性', 'implemented': '请求／修订／派发、用量／费用、原文来源、执行摘要与固定证据绑定。', 'evidence': 'A5–A17', 'limit': '没有集中告警、真实模型 P95 或生产 SLO 结论。'},
            {'area': '权限沙箱', 'implemented': '可信身份、订单归属、已见证据、独立确认角色、PG 最小权限。', 'evidence': 'A3 / A12 / A17', 'limit': '应用权限不等同操作系统或容器全隔离；不列为首版交付阻断。'}],
        'demo_flow': [
            {'minute': '0–1', 'title': '先说明业务与证据', 'detail': '2024 模拟源与 2026 真实执行分开；当前交互明确为 fixture。'},
            {'minute': '1–3', 'title': '打开主演示走完整业务', 'detail': '本人订单、政策检索和报价；分别演示旅客确认和办理人员提交门禁。'},
            {'minute': '3–4', 'title': '核对真实模型历史', 'detail': '打开包内 A5 四轮工具反馈、A7 补问；八次请求包含三次协议拒绝，不能算成功率。'},
            {'minute': '4–5', 'title': '查看候选机制与工程边界', 'detail': '附加 A17 回读仅验证反馈机制；说明队列、PG 权限与同机冷备的实际范围。'},
            {'minute': '5–6', 'title': '说明完成与待审', 'detail': '展示六工程矩阵；人工审核与受控真实模型验收仍 pending，质量分数为空。'}],
        'remaining': [
            {'item': '人工审核', 'status': 'human_pending', 'detail': str(review['case_count']) + ' 条待审；没有批准后的质量金标或分数。'},
            {'item': '受控真实模型验收', 'status': 'proposal_only', 'detail': '拟24次／3美元；有效新增额度仍为0，尚未执行。'},
            {'item': '最终交付整合', 'status': 'prepared', 'detail': '入口与离线包已准备；继承业务机制与本轮 A18 回放分别留证。'}],
        'review': review, 'batch_proposal': batch,
        'boundaries': ['当前业务与候选交互均为明确工程替身；历史子包才是已保存的真实模型记录。',
            '592 是 A17 时点的测试数量，不是业务样本数、模型准确率或回答质量。',
            '固定 RAG、全文对照、多个 Worker 与非空检索均不单独证明 Agent 能力。',
            '人工审核材料与批次预算仅为待审摘要，不是模型／RAG 输入，也没有授权新模型调用。',
            '长期生产化限制单列说明，不追加为本求职首版的完成门槛。',
            '离线包不需要服务；两个交互按钮仅链接本机已启动的独立实例，不携带凭据。']}


def load_summary():
    return _safe(_load_summary)


def prepare():
    summary = load_summary()
    return {'status': 'prepared', 'historical_cases': 2, 'historical_real_calls': 8,
        'engineering_through_stage': 'A17', 'historical_test_snapshot': 592,
        'model_quality_score': summary['model_quality_score'], 'human_review_status': 'human_pending',
        'provider_calls': 0, 'writes': 0, 'runtime_or_key_read': False}


def render_html(summary):
    payload = json.dumps(summary, ensure_ascii=False, allow_nan=False)
    for char, escaped in (('&', '\\u0026'), ('<', '\\u003c'), ('>', '\\u003e'), ('\u2028', '\\u2028'), ('\u2029', '\\u2029')):
        payload = payload.replace(char, escaped)
    template = _bytes(TEMPLATE).decode()
    _require(template.count('__AIRLINE_INTERVIEW_JSON__') == 1, 'template_marker_invalid')
    return template.replace('__AIRLINE_INTERVIEW_JSON__', payload)


def _output(value, *, new=False):
    output, parent = Path(value).absolute(), ROOT / 'artifacts'
    _require(ROOT.resolve() == ROOT and parent.is_dir() and not parent.is_symlink() and
        parent.resolve() == parent and output.parent == parent and not output.is_symlink() and
        re.fullmatch(r'airline-interview-[A-Za-z0-9][A-Za-z0-9_-]{0,80}', output.name) is not None,
        'output_path_invalid')
    _require(not output.exists() if new else output.is_dir(), 'output_already_exists' if new else 'bundle_missing')
    return output


def _readme():
    return ('航空客票变更与政策核验：单一离线演示入口\n\n'
        '双击 index.html；历史真实模型记录在 real-records/index.html，离线查看无需密钥或服务。\n'
        '主演示 http://127.0.0.1:18220 使用本地 fixture；A17 附加候选 http://127.0.0.1:18219 也为 fixture。\n'
        '按钮不携带凭据；服务和凭据由宿主独立准备，此包不启动应用。\n'
        '2024 年模拟源与 2026 年真实执行记录分开说明。A17 592 项测试不是质量分数。\n'
        '模型／回答质量为空；全部人工审核仍 human_pending。原8次真实额度保持用尽。\n'
        '审核与拟24次／3美元批次只有摘要，有效新增调用与预算均为0。\n'
        '仓库人工材料：evidence/airline-a18-closeout-20261117/review-pack/；它们不是模型输入。\n'
        'LICENSE 为 tau2-bench 公开模拟数据／政策的 MIT 许可。\n'
        'manifest.json 仅支持本地一致性核验，不是供应商签名或生产验收。\n').encode()


def _history_readme():
    # Exact original export text, for read-only validation without a temporary
    # export directory or any changes to the historical implementation.
    return ('航空客票变更与政策核验：真实模型历史记录查看包\n\n'
        '双击 index.html；本包不需要 API key、数据库、网络或服务端口。\n'
        '仅为已保存的真实模型开发样本。数据来自 MIT tau2-bench 固定模拟场景。\n'
        'A5 四轮方案与 A7 单轮补问分别呈现；A3 交互演示使用明确的本地替身。\n'
        '八次请求包含三次协议拒绝；不是成功率。费用估算非账单，原额度已用尽。\n'
        '策略/交易仍需宿主权限与人工确认；本包没有办理入口。\n'
        'manifest.json 绑定显示文件和仓库输入摘要，只证明本地一致性。\n'
        '源码、完整测试、模型替身交互与工程缺口请查仓库 docs/AIRLINE_DELIVERY.md。\n').encode()


def _historical_assets():
    records = history.load_records()
    assets = {'index.html': history.render_html(records).encode(), 'records.json': _encoded(records),
        'README.txt': _history_readme(), 'LICENSE.tau2-bench': history._bytes(history.SOURCE + 'LICENSE')}
    sources = {relative: _sha(history._bytes(relative)) for relative in history.JSON_INPUTS + history.RAW_INPUTS}
    manifest = {'schema_version': 1, 'mode': 'read_only_historical_records', 'source_commit': history.COMMIT,
        'source_sha256': sources, 'asset_sha256': {name: _sha(body) for name, body in assets.items()},
        'contains_runtime_credentials_or_raw_traces': False, 'provider_calls_by_export': 0,
        'authenticity_scope': 'local consistency, not a provider signature'}
    return {**assets, 'manifest.json': _encoded(manifest)}


def _assets(summary):
    return {'index.html': render_html(summary).encode(), 'summary.json': _encoded(summary),
        'README.txt': _readme(), 'LICENSE': history._bytes(history.SOURCE + 'LICENSE')}


def _bundle_manifest(assets, sources):
    return {'format_version': 1, 'mode': 'offline_interview_hub',
        'source_sha256': sources, 'asset_sha256': {name: _sha(body) for name, body in assets.items()},
        'historical_real_model_calls': 8, 'new_provider_calls': 0, 'model_quality_score': None,
        'answer_quality_score': None, 'human_review_status': 'human_pending',
        'raw_traces_or_credentials_included': False, 'services_started': False,
        'authenticity_scope': 'local source consistency, not a provider signature'}


def export_bundle(value):
    def operation():
        output = _output(value, new=True)
        sources = source_bindings()
        summary = load_summary()
        assets = _assets(summary)
        _require(sources == source_bindings(), 'source_changed_during_export')
        output.mkdir(mode=0o700)
        for name, body in assets.items():
            with (output / name).open('xb') as stream:
                stream.write(body)
        history.export_bundle(output / 'real-records')
        for name, expected in _historical_assets().items():
            body = (output / 'real-records' / name).read_bytes()
            _require(body == expected, 'bundle_changed')
            assets['real-records/' + name] = body
        _require(sources == source_bindings(), 'source_changed_during_export')
        with (output / 'manifest.json').open('xb') as stream:
            stream.write(_encoded(_bundle_manifest(assets, sources)))
        return {'status': 'exported', 'files': 10, 'historical_real_calls': 8, 'provider_calls': 0,
                'model_quality_score': None, 'human_review_status': 'human_pending'}
    return _safe(operation)


def check(value=None):
    def operation():
        summary = load_summary()
        sources = source_bindings()
        if value is not None:
            output = _output(value)
            _require({path.name for path in output.iterdir()} == ROOT_FILES | {'real-records'} and
                (output / 'real-records').is_dir() and not (output / 'real-records').is_symlink() and
                {path.name for path in (output / 'real-records').iterdir()} == REAL_FILES,
                'bundle_files_invalid')
            assets = _assets(summary)
            assets.update({'real-records/' + name: body for name, body in _historical_assets().items()})
            assets['manifest.json'] = _encoded(_bundle_manifest(assets, sources))
            for name, expected in assets.items():
                path = output / name
                _require(path.is_file() and not path.is_symlink() and path.resolve() == path and
                    path.stat().st_size == len(expected) and path.read_bytes() == expected, 'bundle_changed')
        return {'status': 'verified', 'bundle_checked': value is not None, 'writes': 0,
            'historical_real_calls': 8, 'historical_test_snapshot': 592, 'provider_calls': 0,
            'runtime_or_key_read': False, 'model_quality_score': None, 'human_review_status': 'human_pending'}
    return _safe(operation)
