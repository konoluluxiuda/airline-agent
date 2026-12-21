"""Recompute human-readable fixture performance tables from persisted raw data."""
import argparse
import csv
import json
import math
from pathlib import Path


def q(values, fraction): return sorted(values)[math.ceil(fraction*len(values))-1]


def main():
    parser=argparse.ArgumentParser();parser.add_argument('directory',type=Path);args=parser.parse_args()
    directory=args.directory.resolve()
    report=json.loads((directory/'result.json').read_text())
    http=[json.loads(line) for line in (directory/'http.jsonl').read_text().splitlines()]
    memory=[json.loads(line) for line in (directory/'memory.jsonl').read_text().splitlines()]
    rows=[]; summary=[]
    for scenario in report['scenarios']:
        concurrency=scenario['concurrency']; phase=str(concurrency)
        requests=[row for burst in scenario['rounds'] for row in burst['results']]
        if not all('queue_s' in row for row in requests): raise ValueError('incomplete_scenario')
        reads=[row['seconds'] for row in http if row['phase']==phase and row['method']=='GET' and row['status']==200]
        assert len(reads)==scenario['read_http_s']['n'] and q(reads,.95)==scenario['read_http_s']['p95']
        for burst in scenario['rounds']:
            for row in burst['results']:
                rows.append({'concurrency':concurrency,'round':burst['round'],'request_id':row['request_id'],'task_id':row['task_id'],
                    'state':row['state'],'models':row['models'],'tools':row['tools'],'queue_s':row['queue_s'],'execution_s':row['execution_s'],
                    'observed_end_to_end_s':row['ended']-row['began']})
        samples=[row for row in memory if row['phase']==phase]
        gaps=[b['monotonic']-a['monotonic'] for a,b in zip(memory,memory[1:]) if a['phase']==phase and b['phase']==phase]
        table={'concurrency':concurrency,'completed':len(requests),'read_samples':len(reads),
            'read_p50_ms':1000*q(reads,.5),'read_p95_ms':1000*q(reads,.95),
            'enqueue_p95_ms':1000*scenario['enqueue_http_s']['p95'],
            'queue_p50_s':scenario['queue_s']['p50'],'queue_p95_s':scenario['queue_s']['p95'],
            'execution_p50_s':scenario['execution_s']['p50'],'execution_p95_s':scenario['execution_s']['p95'],
            'observed_e2e_p50_s':scenario['observed_end_to_end_s']['p50'],'observed_e2e_p95_s':scenario['observed_end_to_end_s']['p95'],
            'burst_drafts_per_s':scenario['drafts_per_second'],'http_errors':scenario['http_error_count'],
            'sample_gap_within_phase_max_s':max(gaps,default=0),
            'api_sampled_rss_max_mib':max(row['api_rss_bytes'] for row in samples)/1024**2,
            'worker1_with_descendants_sampled_rss_max_mib':max(row['worker1_rss_bytes'] for row in samples)/1024**2,
            'worker2_with_descendants_sampled_rss_max_mib':max(row['worker2_rss_bytes'] for row in samples)/1024**2,
            'host_service_sampled_rss_sum_max_mib':max(row['host_service_rss_sum_bytes'] for row in samples)/1024**2,
            'pg_sampled_current_max_mib':max(row['postgres_memory_current_bytes'] for row in samples)/1024**2}
        summary.append(table)
    with (directory/'requests.csv').open('w') as file:
        writer=csv.DictWriter(file,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    aggregate={'scenarios':summary,'measured_requests':len(rows),'sample_count':len(memory),
        'pg_lifetime_peak_mib':max(row['postgres_lifetime_peak_bytes'] for row in memory)/1024**2,
        'generator_sampled_rss_max_mib':max(row['generator_rss_bytes'] for row in memory)/1024**2,
        'minimum_host_available_mib':min(row['MemAvailable_kib'] for row in memory)/1024,
        'max_postgres_sample_age_s':max(row['postgres_sample_age_s'] for row in memory),
        'all_http_statuses':{str(code):sum(row['status']==code for row in http) for code in sorted(set(row['status'] for row in http))}}
    (directory/'summary.json').write_text(json.dumps(aggregate,indent=2)+'\n')
    lines=['# 固定替身并发量测','', '100 ms/模型调用，10 KiB 用户输入，每档三轮突发；不代表真实模型吞吐。','',
        '| 并发 | 草稿数 | 状态读 P50/P95 ms | 排队 P50/P95 s | 执行 P50/P95 s | 观察到终态 P50/P95 s | 草稿/s |',
        '|---:|---:|---:|---:|---:|---:|---:|']
    for s in summary:
        lines.append(f'| {s["concurrency"]} | {s["completed"]} | {s["read_p50_ms"]:.1f}/{s["read_p95_ms"]:.1f} | {s["queue_p50_s"]:.3f}/{s["queue_p95_s"]:.3f} | {s["execution_p50_s"]:.3f}/{s["execution_p95_s"]:.3f} | {s["observed_e2e_p50_s"]:.3f}/{s["observed_e2e_p95_s"]:.3f} | {s["burst_drafts_per_s"]:.3f} |')
    lines+=['','| 并发 | API RSS MiB | Worker 1 含子孙 RSS MiB | Worker 2 含子孙 RSS MiB | 同时刻宿主服务 RSS 总和 MiB | PG current MiB |',
            '|---:|---:|---:|---:|---:|---:|---:|']
    for s in summary:
        lines.append(f'| {s["concurrency"]} | {s["api_sampled_rss_max_mib"]:.1f} | {s["worker1_with_descendants_sampled_rss_max_mib"]:.1f} | {s["worker2_with_descendants_sampled_rss_max_mib"]:.1f} | {s["host_service_sampled_rss_sum_max_mib"]:.1f} | {s["pg_sampled_current_max_mib"]:.1f} |')
    lines+=['',f'PG 生命周期 memory.peak：{aggregate["pg_lifetime_peak_mib"]:.1f} MiB；宿主 MemAvailable 最低 {aggregate["minimum_host_available_mib"]:.1f} MiB；生成器采样 RSS 最大 {aggregate["generator_sampled_rss_max_mib"]:.1f} MiB。',
        '', '以上 RSS/current 为约 200 ms 采样最大值。共享页在 RSS 总和可能重复计数；PG cgroup 含缓存和采样工具，不能与 RSS 混作同口径峰值。阶段内部最大采样间隔见 summary.json；原 result.json 的 scenario memory.sample_max_gap_s 也包含轮间准备间隔。',
        '', 'HTTP 原始记录包括预热，统计表排除预热。准备输入、后验核验和人工确认不进入吞吐窗口。1 并发仅 3 个完成样本，其 P95 为最大值。']
    (directory/'SUMMARY.md').write_text('\n'.join(lines)+'\n')
    print(json.dumps(aggregate,indent=2))


if __name__=='__main__':main()
