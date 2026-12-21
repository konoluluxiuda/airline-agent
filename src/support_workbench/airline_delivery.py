"""Read-only projection of fixed, public/simulated airline execution evidence.

Standard library only. No runtime discovery, credentials, database connection,
provider import, network, application startup or rewriting of old reports.
The standalone export contains an explicit field projection, never raw traces.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_CEILING
import hashlib
import json
import math
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
A5 = 'evidence/airline-a5-protocol-20261116/'
A7 = 'evidence/airline-a7-clarification-20261116/'
OLD = 'evidence/airline-a5-live-20261116/'
SOURCE = 'reference/data-first-audit-20261114/tau/'
TEMPLATE = 'src/support_workbench/airline_delivery_view.html'
DB_SHA = '1af9fea6e03ca7ca15a22bb3fcaf3e351393e3fc9070b6777947da8996f7531b'
POLICY_SHA = '10dc0525421521208be39cee235bba84a16e2bcba9899eb93d92cd81d2f62fc4'
LICENSE_SHA = 'e67c5aa0074dfcaefd3c3a1aedb94cb539234aecd15d5a972574e3200e6252fe'
COMMIT = 'c06b07dd7c4d4ec61ba6ff9bcdf0b15dd7ef36d4'
JSON_INPUTS = (
    A5 + 'plan.json', A5 + 'PROTO-002-request.json', A5 + 'PROTO-002-result.json',
    A5 + 'PROTO-001-result.json', A5 + 'report.json', OLD + 'report.json', OLD + 'business-before.json',
    A7 + 'plan.json', A7 + 'CLARIFY-001-request.json', A7 + 'CLARIFY-001-result.json',
    A7 + 'report.json', A7 + 'postflight-check.json',
)
RAW_INPUTS = (SOURCE + 'data/tau2/domains/airline/db.json',
              SOURCE + 'data/tau2/domains/airline/policy.md', SOURCE + 'LICENSE',
              'evidence/airline-a7-clarification-offline-20261116/full-airline-tests.log', TEMPLATE,
              'src/support_workbench/airline_delivery.py', 'scripts/airline_delivery.py')


class DeliveryError(ValueError):
    """A stable code, never untrusted input, credentials or raw exception text."""


def _require(condition, code):
    if not condition:
        raise DeliveryError(code)


def _sha(body):
    return hashlib.sha256(body).hexdigest()


def _bytes(relative):
    _require(relative in JSON_INPUTS + RAW_INPUTS, 'input_not_allowlisted')
    path = ROOT / relative
    current = path
    while current != ROOT:
        _require(not current.is_symlink(), 'fixed_input_symlink')
        current = current.parent
    _require(not path.is_symlink() and path.is_file(), 'fixed_input_unavailable')
    _require(path.stat().st_size <= 8_000_000, 'fixed_input_too_large')
    return path.read_bytes()


def _read_json(relative):
    return json.loads(_bytes(relative))


def _redact(value):
    _require(type(value) is str, 'invalid_projected_text')
    return re.sub(r'\b(?:gift_card|credit_card|certificate)_\d+\b', '[已隐藏的模拟付款标识]', value)


def _money(cents):
    _require(type(cents) is int, 'invalid_money')
    return format(Decimal(cents) / 100, '.2f')


def _usd(microusd):
    return format(Decimal(microusd) / 1_000_000, '.6f')


def _fee(row):
    u = row['usage']
    values = [u[k] for k in ('input_tokens', 'cached_input_tokens', 'output_tokens')]
    _require(all(type(v) is int and v >= 0 for v in values)
             and u['cached_input_tokens'] <= u['input_tokens'], 'usage_invalid')
    value = ((u['input_tokens'] - u['cached_input_tokens']) * Decimal('0.30')
             + u['cached_input_tokens'] * Decimal('0.006') + u['output_tokens'] * Decimal('1.20'))
    amount = int(value.to_integral_value(rounding=ROUND_CEILING))
    recorded = row.get('charged_microusd', row.get('estimated_microusd'))
    _require(amount == recorded, 'fee_mismatch')
    return amount


def _usage(row):
    _require(row['state'] == 'settled', 'usage_not_settled')
    return {'input': row['usage']['input_tokens'], 'cached': row['usage']['cached_input_tokens'],
            'output': row['usage']['output_tokens'], 'estimated_cost_usd': _usd(_fee(row))}


def _anchors(records, policy):
    projected = []
    for record in records:
        _require(type(record['char_start']) is int and type(record['char_end']) is int
                 and 0 <= record['char_start'] < record['char_end'] <= len(policy)
                 and record['source_sha256'] == POLICY_SHA
                 and policy[record['char_start']:record['char_end']] == record['text'], 'policy_anchor_mismatch')
        if 'text_sha256' in record:
            _require(_sha(record['text'].encode()) == record['text_sha256'], 'policy_text_hash_mismatch')
        if 'line_start' in record:
            _require(record['line_start'] == policy.count('\n', 0, record['char_start']) + 1
                     and record['line_end'] == policy.count('\n', 0, record['char_end'] - 1) + 1,
                     'policy_line_mismatch')
        projected.append({'title': ' / '.join(record.get('title_path', ['业务规则锚点'])),
            'version': record['policy_version'],
            'lines': ('第 ' + str(record['line_start']) + '–' + str(record['line_end']) + ' 行')
                if 'line_start' in record else '字符 ' + str(record['char_start']) + '–' + str(record['char_end']),
            'text': record['text']})
    return projected


def _pairs(run, text):
    transcript = run['transcript']
    _require([m['content'] for m in transcript if m['role'] == 'user'] == [text], 'user_text_mismatch')
    pairs, ids = [], set()
    for index, m in enumerate(transcript):
        if m['role'] != 'assistant' or not m.get('tool_calls'):
            continue
        _require(len(m['tool_calls']) == 1 and index + 1 < len(transcript), 'tool_pair_invalid')
        call, following = m['tool_calls'][0], transcript[index + 1]
        _require(call['id'] not in ids and following['role'] == 'tool'
                 and following['tool_call_id'] == call['id'] and following['name'] == call['name']
                 and following['content']['tool'] == call['name'], 'tool_pair_invalid')
        ids.add(call['id'])
        pairs.append((call, following['content']))
    _require(len(pairs) == len([m for m in transcript if m['role'] == 'tool']), 'orphan_tool_feedback')
    _require(transcript[-1]['role'] == 'assistant'
             and transcript[-1]['action']['type'] == run['action']['type']
             and transcript[-1]['content'] == run['action']['message'], 'final_action_mismatch')
    return pairs


def _prepare_step(data):
    # Intentionally omit passengers, all payment methods/balances and identities.
    return {'title': '宿主读取本人订单', 'kind': 'host', 'round': None, 'tool': 'read_reservation',
        'summary': '计入工具预算的授权准备；由宿主执行。', 'arguments': [],
        'feedback': [{'label': '航线', 'value': data['origin'] + ' → ' + data['destination']},
                     {'label': '人数 / 舱位', 'value': str(data['party_size']) + ' 人 / ' + data['cabin']}],
        'policy_evidence': [], 'message': None, 'usage': None}


def _final_step(run, usage, number):
    return {'title': '交付待审核方案' if run['action']['type'] == 'proposal' else '询问缺失日期',
        'kind': 'model', 'round': number, 'tool': None,
        'summary': '模型返回一个最终行动；宿主校验后交付。', 'arguments': [], 'feedback': [],
        'policy_evidence': [], 'message': _redact(run['action']['message']), 'usage': _usage(usage)}


def _records():
    docs = {p: _read_json(p) for p in JSON_INPUTS}
    db_raw, policy_raw, license_raw = [_bytes(p) for p in RAW_INPUTS[:3]]
    _require(_sha(db_raw) == DB_SHA and _sha(policy_raw) == POLICY_SHA
             and _sha(license_raw) == LICENSE_SHA, 'source_hash_mismatch')
    db, policy = json.loads(db_raw), policy_raw.decode()
    log = _bytes(RAW_INPUTS[3]).decode()
    _require(bool(re.search(r'Ran 342 tests in 44\.537s\s+OK\s*$', log))
             and '... skipped' not in log, 'test_snapshot_mismatch')
    template = _bytes(TEMPLATE).decode()
    _require(template.count('__AIRLINE_RECORDS_JSON__') == 1, 'template_marker_invalid')
    a5, req5, plan5 = (docs[A5 + n] for n in ('PROTO-002-result.json', 'PROTO-002-request.json', 'plan.json'))
    a7, req7, plan7 = (docs[A7 + n] for n in ('CLARIFY-001-result.json', 'CLARIFY-001-request.json', 'plan.json'))
    r5, r7, quote = a5['run'], a7['run'], a5['observed_quote']
    _require(req5['text'] == plan5['cases']['json']['text']
             and req7['text'] == plan7['case']['text'], 'input_plan_mismatch')
    p5, p7 = _pairs(r5, req5['text']), _pairs(r7, req7['text'])
    _require(r5['state'] == 'proposal_ready' and r5['action']['type'] == 'proposal'
             and r5['model_calls'] == r5['tool_calls'] == 4
             and [p[0]['name'] for p in p5] == ['read_reservation', 'search_policy', 'search_flights', 'quote_change']
             and all(f['status'] == 'ok' for _, f in p5), 'proposal_loop_invalid')
    argument_keys = ({}, {'query', 'limit'}, {'target_date', 'cabin', 'limit'},
                     {'target_flight_number', 'target_date', 'cabin', 'payment_id'})
    _require(p5[0][0]['arguments'] == {} and p7[0][0]['arguments'] == {}
             and all(set(call['arguments']) <= set(allowed) for (call, _), allowed in zip(p5, argument_keys)),
             'tool_arguments_invalid')
    policy_args = p5[1][0]['arguments']
    _require(type(policy_args['query']) is str and 0 < len(policy_args['query']) <= 2048
             and type(policy_args.get('limit', 3)) is int and 1 <= policy_args.get('limit', 3) <= 3,
             'policy_arguments_invalid')
    _require(quote == p5[-1][1]['data'] and quote['quote_id'] == r5['action']['quote_id']
             and quote['request_id'] == req5['request_id'] == r5['request_id'], 'quote_association_invalid')
    p = quote['proposal']
    _require(quote['digest'] == _sha(json.dumps(p, sort_keys=True, separators=(',', ':'),
                 ensure_ascii=False, allow_nan=False).encode()), 'quote_digest_invalid')
    order = db['reservations'][req5['reservation_id']]
    target = db['flights'][p['new_flight']['flight_number']]
    target_price = target['dates'][p['new_flight']['date']]['prices'][p['new_flight']['cabin']]
    original_flight = order['flights'][0]
    _require(all(p['old_flight'][k] == original_flight[k] for k in ('flight_number', 'date', 'origin', 'destination'))
             and p['old_flight']['cabin'] == order['cabin'], 'old_flight_identity_invalid')
    quote_args = p5[3][0]['arguments']
    _require(quote_args == {'target_flight_number': p['new_flight']['flight_number'],
                'target_date': p['new_flight']['date'], 'cabin': p['new_flight']['cabin'], 'payment_id': p['payment_id']}
             and p['new_flight']['flight_number'] in req5['text'] and p['new_flight']['date'] in req5['text']
             and p['payment_id'] in req5['text'], 'requested_target_invalid')
    _require(p['old_fare_cents'] == int(Decimal(str(order['flights'][0]['price'])) * 100)
             and p['new_fare_cents'] == int(Decimal(str(target_price)) * 100)
             and p['party_size'] == len(order['passengers']) == 2
             and p['delta_cents'] == (p['new_fare_cents'] - p['old_fare_cents']) * p['party_size'] == 4200
             and p['currency'] == 'BENCHMARK_DOLLARS' and quote['status'] == 'awaiting_confirmation'
             and p['old_flight']['origin'] == p['new_flight']['origin'] == order['origin']
             and p['old_flight']['destination'] == p['new_flight']['destination'] == order['destination'],
             'source_fare_math_invalid')
    for preparation in (p5[0][1], p7[0][1]):
        _require(preparation['status'] == 'ok'
                 and preparation['data']['reservation_id'] == req5['reservation_id'] == req7['reservation_id']
                 and preparation['data']['origin'] == order['origin']
                 and preparation['data']['destination'] == order['destination']
                 and preparation['data']['cabin'] == order['cabin']
                 and preparation['data']['party_size'] == p['party_size'], 'prepared_order_invalid')
    search_args, candidates = p5[2][0]['arguments'], p5[2][1]['data']['items']
    _require(type(search_args.get('limit', 10)) is int
             and search_args['target_date'] == p['new_flight']['date']
             and search_args['cabin'] == p['new_flight']['cabin']
             and 1 <= len(candidates) <= search_args.get('limit', 10) <= 10, 'flight_search_invalid')
    for candidate in candidates:
        source_flight = db['flights'][candidate['flight_number']]
        instance = source_flight['dates'][candidate['date']]
        cabin = candidate['cabin']
        _require(candidate['date'] == search_args['target_date'] and cabin == search_args['cabin']
                 and candidate['origin'] == source_flight['origin'] == order['origin']
                 and candidate['destination'] == source_flight['destination'] == order['destination']
                 and candidate['price_cents'] == int(Decimal(str(instance['prices'][cabin])) * 100)
                 and candidate['available_seats'] == instance['available_seats'][cabin] >= p['party_size'],
                 'candidate_source_fact_invalid')
    _require(any(all(c[k] == p['new_flight'][k] for k in ('flight_number', 'date', 'cabin')) for c in candidates),
             'quoted_target_not_observed')
    retrieval = r5['action']['host_policy_evidence']
    _require(all(retrieval[k] == p5[1][1]['data'][k] for k in p5[1][1]['data'])
             and retrieval['source_sha256'] == POLICY_SHA
             and retrieval['query'] == p5[1][0]['arguments']['query'], 'retrieval_feedback_mismatch')
    parents = _anchors(retrieval['parents'], policy)
    _anchors(retrieval['hits'], policy)
    _anchors(p['evidence'], policy)
    _require(a5['business_effects_unchanged']
             and a5['protected_business_after'] == docs[A5 + 'PROTO-001-result.json']['protected_business_after']
             == docs[OLD + 'business-before.json']
             and not a5['confirmation_or_submit_called'], 'A5_business_guard_mismatch')
    _require(r7['state'] == r7['action']['type'] == 'needs_info'
             and r7['model_calls'] == r7['tool_calls'] == 1
             and [c['name'] for c, _ in p7] == ['read_reservation']
             and '目标日期' in r7['action']['message'] and 'HAT008' in r7['action']['message']
             and re.search(r'\d{4}-\d{2}-\d{2}', r7['action']['message']) is None
             and a7['current_request']['state'] == 'open' and a7['current_request']['quote_id'] is None,
             'clarification_invalid')
    _require(a7['only_one_new_request_business_change'] and not a7['quote_generated']
             and a7['business_before'] == a7['business_after_excluding_one_new_request']
             and set(a7['business_before']['entities']) == {'reservation', 'profile', 'flight', 'request',
                 'quote', 'confirmation', 'receipt', 'ledger', 'policy'}
             and all(k in a7['business_before'] for k in ('members', 'operations', 'audit'))
             and not a7['confirmation_or_submit_called'], 'A7_business_guard_mismatch')
    for result, count in ((a5, 4), (a7, 1)):
        _require(len(result['transport_events']) == count and all(
            e['transport'] == 'actual_httpx_tls' and e['http_status'] == 200 for e in result['transport_events']),
            'actual_HTTP_evidence_invalid')
    rows = docs[A5 + 'report.json']['financial']['usage_rows']
    for run in (r5, r7):
        model_dispatches = {d['dispatch_id'] for d in run['dispatches'] if d['kind'] == 'model'}
        _require(len(run['provider_usage']) == run['model_calls']
                 and {u['dispatch_id'] for u in run['provider_usage']} == model_dispatches
                 and all(u['actor_id'] == run['actor_id'] and u['request_id'] == run['request_id']
                         and u['run_id'] == run['run_id'] for u in run['provider_usage']), 'usage_scope_invalid')
    previous_by_id = {r['attempt_id']: r for r in rows}
    _require(all(u['attempt_id'] in previous_by_id
                 and u['usage'] == previous_by_id[u['attempt_id']]['usage'] for u in r5['provider_usage'])
             and r7['provider_usage'][0]['attempt_id'] not in previous_by_id, 'attempt_identity_invalid')
    _require(len(rows) == 7 and len({r['attempt_id'] for r in rows}) == 7
             and sum(_fee(r) for r in rows) == 3793
             and sum(_fee(r) for r in r5['provider_usage']) == 2861
             and sum(_fee(r) for r in r7['provider_usage']) == 218, 'cumulative_fees_invalid')
    budget = a7['provider_budget_after']
    _require(a7['provider_budget_before']['charged_microusd'] == 3793
             and budget == docs[A7 + 'postflight-check.json']['provider_budget']
             and budget['charged_microusd'] == 4011 and budget['attempts_reserved'] == budget['settled_attempts'] == 8
             and budget['max_attempts'] == 8 and budget['max_cost_microusd'] == 3_000_000
             and budget['attempts_remaining'] == budget['pending_attempts'] == budget['unknown_attempts'] == 0,
             'final_budget_invalid')
    _require(docs[OLD + 'report.json']['actual_http_dispatches'] == 2
             and all(c['state'] == 'unknown' for c in docs[OLD + 'report.json']['cases'])
             and docs[A5 + 'PROTO-001-result.json']['run']['state'] == 'unknown', 'failure_history_invalid')
    shape = docs[A5 + 'PROTO-001-result.json']['safe_response_shapes'][0]
    _require(shape['parser_code'] == 'provider_tool_call_fields_invalid' and shape['tool_call_count'] == 1
             and shape['calls'][0]['has_unsupported_index'] and shape['calls'][0]['unknown_key_count'] == 1,
             'native_diagnostic_invalid')
    steps = [_prepare_step(p5[0][1]['data'])]
    titles = {'search_policy': '模型检索改签政策', 'search_flights': '模型查询目标航班', 'quote_change': '模型请求宿主报价'}
    for number, (call, feedback) in enumerate(p5[1:], 1):
        name, data = call['name'], feedback['data']
        if name == 'search_policy':
            fields = [{'label': '命中与上下文', 'value': str(len(data['hits'])) + ' 个子块 / '
                       + str(len(data['parents'])) + ' 个父章 / ' + str(data['context_characters']) + ' 字符'}]
        elif name == 'search_flights':
            fields = [{'label': '当次候选', 'value': '\n'.join(f['flight_number'] + ' · ' + f['date'] + ' · '
                + _money(f['price_cents']) + ' 模拟美元/人 · 余座 ' + str(f['available_seats']) for f in data['items'])}]
        else:
            fields = [{'label': '宿主总差额', 'value': _money(p['delta_cents']) + ' 模拟美元（' + str(p['party_size']) + ' 人合计）'},
                      {'label': '报价状态', 'value': '待旅客确认；未提交。此记录现已过期。'}]
        steps.append({'title': titles[name], 'kind': 'model', 'round': number, 'tool': name,
            'summary': '模型在收到上一条实际工具反馈后选择下一步。' if number > 1 else '模型收到授权订单准备后选择政策检索。',
            'arguments': [{'label': k, 'value': _redact(str(v))} for k, v in call['arguments'].items()],
            'feedback': fields, 'policy_evidence': parents if name == 'search_policy' else [],
            'message': None, 'usage': _usage(r5['provider_usage'][number - 1])})
    steps.append(_final_step(r5, r5['provider_usage'][3], 4))
    route = p['old_flight']['origin'] + ' → ' + p['old_flight']['destination']
    quote_card = {'reservation': req5['reservation_id'], 'route': route,
        'old_flight': p['old_flight']['flight_number'] + ' · ' + p['old_flight']['date'],
        'new_flight': p['new_flight']['flight_number'] + ' · ' + p['new_flight']['date'],
        'old_per_person': _money(p['old_fare_cents']), 'new_per_person': _money(p['new_fare_cents']),
        'old_total': _money(p['old_fare_cents'] * p['party_size']),
        'new_total': _money(p['new_fare_cents'] * p['party_size']), 'party_size': p['party_size'],
        'delta_total': _money(p['delta_cents']), 'currency_label': '模拟美元',
        'state': quote['status'], 'historical_expired': True}
    records = {
        'schema_version': 1,
        'project': {'title': '航空客票变更与政策核验',
            'description': '模型选择受限工具，宿主控制权限、预算、状态及交付。此页展示已保存的真实执行记录。',
            'scenario_label': '固定 2024-05-15 EST 公开模拟场景；非实时航司业务',
            'source_label': 'tau2-bench 航空数据与政策', 'policy_commit': COMMIT, 'license': 'MIT'},
        'snapshot': {'real_calls': 8, 'protocol_rejections': 3, 'estimated_cost_usd': '0.004011',
                     'attempts_remaining': 0, 'core_tests': 342, 'core_tests_stage': 'A7'},
        'cases': [
            {'id': 'PROTO-002', 'title': '真实四轮：改签方案', 'kind': 'proposal', 'state': r5['state'],
             'user_request': _redact(req5['text']), 'model_calls': 4, 'tool_calls': 4,
             'model_selected_tools': 3, 'seconds': a5['seconds'], 'steps': steps, 'quote': quote_card,
             'limits': ['一条开发输入，不是成功率或人工金标。',
                '原模型文案保留（付款标识已隐藏）；每人票价和合计金额以宿主结构化报价为准。',
                '本次仅准备方案；A5只核验六类交易实体，不提升为A7同范围全表核验。',
                '检索采用字面 BM25；没有证明语义检索或优于全文的收益。']},
            {'id': 'CLARIFY-001', 'title': '真实单轮：缺日期补问', 'kind': 'clarification', 'state': r7['state'],
             'user_request': _redact(req7['text']), 'model_calls': 1, 'tool_calls': 1,
             'model_selected_tools': 0, 'seconds': a7['seconds'],
             'steps': [_prepare_step(p7[0][1]['data']), _final_step(r7, r7['provider_usage'][0], 1)],
             'quote': None, 'limits': ['这是单轮补问，没有模型选择的工具。',
                '补充日期后的真实恢复尚未验证；离线 Mock 恢复不替代该结论。',
                '同一订单派生输入，不是未见独立验收样本。']},
        ],
        'engineering': [
            {'area': '并发', 'status': '局部已验证', 'implemented': '预算原子竞争、同键幂等、取消与修订隔离。', 'limit': '本机线程/SQLite，不代表集群吞吐。'},
            {'area': '存储', 'status': 'SQLite 已验证', 'implemented': '独立业务、Agent 与费用账本；不可变报价与持久凭据。', 'limit': 'PostgreSQL 业务适配仍待真实后端验证。'},
            {'area': '分布式', 'status': '尚未完成', 'implemented': '已有身份、修订与幂等边界可复用。', 'limit': '航空持久队列、Worker 租约、PG 图 checkpoint 与多机容错未完成。'},
            {'area': '异常兜底', 'status': '机制已验证', 'implemented': '未知不重放，迟到响应记费用但隔离行动，超限停止。', 'limit': '更多真实模型异常样本仍待评测。'},
            {'area': '可观测性', 'status': '本地已接入', 'implemented': '请求/修订/派发关联，状态、用量、费用及来源记录。', 'limit': '没有集中告警或真实模型 P95/吞吐结论。'},
            {'area': '权限沙箱', 'status': '应用边界已验证', 'implemented': '可信身份、订单归属、工具白名单、独立旅客确认与 operator 提交。', 'limit': '应用权限不等同航空场景已完成操作系统或容器沙箱。'},
        ],
        'failed_history': [
            {'case_id': 'LIVE-001', 'state': 'unknown', 'summary': '首次原生协议拒绝', 'reason': '旧解析器错误范围较宽且未留原回包，不能补造更具体原因。'},
            {'case_id': 'LIVE-002', 'state': 'unknown', 'summary': '第二次原生协议拒绝', 'reason': '旧原始回包未保留；行动未知与财务已结算分别记录。'},
            {'case_id': 'PROTO-001', 'state': 'unknown', 'summary': '新增原生结构诊断拒绝', 'reason': '该新样本多出的 index 字段触发严格门禁；index 原值未保存，不能推广到旧回包。'},
        ],
        'boundaries': ['真实模型历史记录，只读查看；此包不执行模型、工具、确认、付款或办理。',
            '八次请求包含三次原生协议拒绝；不能当作八次业务成功。',
            '成本是固定峰值费率估算，非 provider 账单；原八次额度已用尽。',
            '342 项是 A7 时点的统一航空测试快照，不是独立业务案例数。',
            'A3 可交互页面使用明确的本地替身；与本页历史真实轨迹分别说明。',
            '本地证据摘要支持追溯与一致性核验，不是供应商真实性签名或生产验收。'],
        'reproduce': [
            {'title': '仓库离线只读检查', 'command': '.venv-airline-agent/bin/python scripts/airline_delivery.py check', 'description': '核对固定原证据和源事实，不读取 runtime、密钥或数据库。'},
            {'title': '生成新的查看包', 'command': '.venv-airline-agent/bin/python scripts/airline_delivery.py export --output artifacts/airline-records-NEW', 'description': '仅写全新目录；双击 index.html，无须 API key 或服务端口。'},
            {'title': '交互业务演示', 'command': '参见仓库 docs/AIRLINE_A3_RUNBOOK.md', 'description': '另建独立 A3 实例，以显式 fixture 演示政策、报价、人工确认与模拟办理。不要使用原真实费用库。'},
        ],
    }
    _require(all(math.isfinite(c['seconds']) and c['seconds'] >= 0 for c in records['cases']), 'invalid_duration')
    return records


def load_records():
    """Validate fixed source facts, then return only the safe display schema."""
    try:
        return _records()
    except DeliveryError:
        raise
    except (OSError, KeyError, IndexError, TypeError, ValueError, ArithmeticError):
        raise DeliveryError('fixed_evidence_invalid') from None


def check():
    records = load_records()
    return {'status': 'verified', 'cases': len(records['cases']), 'historical_real_calls': 8,
            'provider_calls_by_check': 0, 'runtime_or_key_read': False, 'writes': 0,
            'source_files': len(JSON_INPUTS + RAW_INPUTS), 'model_quality_score': None}


def render_html(records):
    payload = json.dumps(records, ensure_ascii=False, allow_nan=False)
    for char, escaped in (('&', '\\u0026'), ('<', '\\u003c'), ('>', '\\u003e'),
                          ('\u2028', '\\u2028'), ('\u2029', '\\u2029')):
        payload = payload.replace(char, escaped)
    template = _bytes(TEMPLATE).decode()
    _require(template.count('__AIRLINE_RECORDS_JSON__') == 1, 'template_marker_invalid')
    return template.replace('__AIRLINE_RECORDS_JSON__', payload)


def export_bundle(output):
    output = Path(output)
    _require(not output.exists() and not output.is_symlink(), 'output_already_exists')
    sources = {p: _sha(_bytes(p)) for p in JSON_INPUTS + RAW_INPUTS}
    records = load_records()
    html = render_html(records)
    files = {
        'index.html': html.encode(),
        'records.json': (json.dumps(records, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n').encode(),
        'README.txt': ('航空客票变更与政策核验：真实模型历史记录查看包\n\n'
            '双击 index.html；本包不需要 API key、数据库、网络或服务端口。\n'
            '仅为已保存的真实模型开发样本。数据来自 MIT tau2-bench 固定模拟场景。\n'
            'A5 四轮方案与 A7 单轮补问分别呈现；A3 交互演示使用明确的本地替身。\n'
            '八次请求包含三次协议拒绝；不是成功率。费用估算非账单，原额度已用尽。\n'
            '策略/交易仍需宿主权限与人工确认；本包没有办理入口。\n'
            'manifest.json 绑定显示文件和仓库输入摘要，只证明本地一致性。\n'
            '源码、完整测试、模型替身交互与工程缺口请查仓库 docs/AIRLINE_DELIVERY.md。\n').encode(),
        'LICENSE.tau2-bench': _bytes(SOURCE + 'LICENSE'),
    }
    _require(sources == {p: _sha(_bytes(p)) for p in JSON_INPUTS + RAW_INPUTS}, 'source_changed_during_export')
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, body in files.items():
        with (output / name).open('xb') as handle:
            handle.write(body)
    manifest = {'schema_version': 1, 'mode': 'read_only_historical_records',
        'source_commit': COMMIT, 'source_sha256': sources,
        'asset_sha256': {name: _sha(body) for name, body in files.items()},
        'contains_runtime_credentials_or_raw_traces': False, 'provider_calls_by_export': 0,
        'authenticity_scope': 'local consistency, not a provider signature'}
    with (output / 'manifest.json').open('x') as handle:
        json.dump(manifest, handle, ensure_ascii=False, sort_keys=True, indent=2)
        handle.write('\n')
    return {'status': 'exported', 'files': sorted([*files, 'manifest.json']),
            'provider_calls_by_export': 0, 'historical_real_calls': 8}
