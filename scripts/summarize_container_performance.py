"""Independently recalculate timing tables from immutable raw probe output."""
import argparse
import csv
import json
import math
from pathlib import Path


def q(values,p):return sorted(values)[math.ceil(len(values)*p)-1]


def main():
    parser=argparse.ArgumentParser();parser.add_argument('directory',type=Path);args=parser.parse_args();directory=args.directory
    report=json.loads((directory/'result.json').read_text())
    if not report['passed']:raise ValueError('probe_not_passed')
    http=[json.loads(x) for x in (directory/'http.jsonl').read_text().splitlines()]
    samples=[json.loads(x) for x in (directory/'memory.jsonl').read_text().splitlines()]
    summary=[];csv_rows=[]
    for scenario in report['scenarios']:
        phase=scenario['phase'];records=[r for r in http if r['phase']==phase]
        requests=[r for b in scenario['rounds'] for r in b['results']]
        reads=[r['seconds'] for r in records if r['kind']=='status' and r['status']==200]
        assert q(reads,.95)==scenario['http']['status']['p95'] and len(reads)==scenario['http']['status']['n']
        row={'phase':phase,'drafts':len(requests),'imports':sum(len(b['imports']) for b in scenario['rounds']),
             'read_samples':len(reads),'status_p50_ms':q(reads,.5)*1000,'status_p95_ms':q(reads,.95)*1000,
             'enqueue_p95_ms':scenario['http']['enqueue']['p95']*1000,
             'queue_p95_s':q([r['queue_s'] for r in requests],.95),'execution_p95_s':q([r['execution_s'] for r in requests],.95),
             'e2e_p95_s':q([r['ended']-r['began'] for r in requests],.95),
             'burst_drafts_per_s':len(requests)/sum(b['duration_s'] for b in scenario['rounds']),
             'http_errors':sum(r['status'] not in (200,202) for r in records),
             'resource':scenario['resource'],'parser_overlap_http':{}}
        assert row['burst_drafts_per_s']==scenario['drafts_per_s']
        for kind in ['status','evidence','import_status']:
            values=[r['seconds'] for r in records if r['kind']==kind and r['status']==200 and r['parser_overlap']]
            row['parser_overlap_http'][kind]={'n':len(values),**({'p95_ms':q(values,.95)*1000,'max_ms':max(values)*1000} if values else {})}
            if kind in scenario['http'] and kind!='status':row[kind+'_p95_ms']=scenario['http'][kind]['p95']*1000
        if row['imports']:
            for burst in scenario['rounds']:
                count=sum(r['parser_overlap'] and r['kind'] in ['status','evidence','import_status'] and burst['wall_started']<=r['wall_started']<=burst['wall_ended'] for r in records)
                assert count==burst['overlap_http_count'] and count>0
        for burst in scenario['rounds']:
            for item in burst['results']:
                csv_rows.append({'phase':phase,'round':burst['round'],'request_id':item['request_id'],'task_id':item['task_id'],
                    'models':item['models'],'tools':item['tools'],'queue_s':item['queue_s'],'execution_s':item['execution_s'],
                    'e2e_s':item['ended']-item['began']})
        summary.append(row)
    aggregate={'smoke':report['smoke'],'scenarios':summary,'checks':report['checks'],'sample_count':len(samples),
        'generator_rss_max_mib':report['resource']['generator_rss_max_bytes']/1024**2,
        'host_available_min_mib':report['resource']['host_available_min_kib']/1024,
        'lifetime_cgroup_peak_mib':{k:v/1024**2 for k,v in report['resource']['lifetime_peak_bytes'].items()},
        'ephemeral_parser_memory_sampled':False,'parser_memory_hard_limit_mib':128}
    (directory/'summary.json').write_text(json.dumps(aggregate,indent=2)+'\n')
    with (directory/'requests.csv').open('w') as file:
        writer=csv.DictWriter(file,fieldnames=list(csv_rows[0]));writer.writeheader();writer.writerows(csv_rows)
    lines=['# 容器替身负载量测','', '| 场景 | 草稿/导入 | 状态读 P50/P95 ms | 排队 P95 s | 执行 P95 s | 草稿到达 P95 s | 草稿/s |',
           '|---|---:|---:|---:|---:|---:|---:|']
    for row in summary:
        lines.append(f'| {row["phase"]} | {row["drafts"]}/{row["imports"]} | {row["status_p50_ms"]:.1f}/{row["status_p95_ms"]:.1f} | {row["queue_p95_s"]:.3f} | {row["execution_p95_s"]:.3f} | {row["e2e_p95_s"]:.3f} | {row["burst_drafts_per_s"]:.3f} |')
    lines+=['','| 实际解析重叠读取 | 样本数 | P95 ms | 最大 ms |','|---|---:|---:|---:|']
    for row in summary:
        for kind,value in row['parser_overlap_http'].items():
            if value['n']:lines.append(f'| {row["phase"]} {kind} | {value["n"]} | {value["p95_ms"]:.1f} | {value["max_ms"]:.1f} |')
    lines+=['','资源为容器 cgroup（含缓存/采样进程），与旧宿主 RSS 分开。瞬时解析容器未采样内存，其 128 MiB 硬限额另列。模型均为替身。']
    (directory/'SUMMARY.md').write_text('\n'.join(lines)+'\n')
    print(json.dumps({'phases':[s['phase'] for s in summary],'requests':len(csv_rows),'raw_timings_recomputed':True}))

if __name__=='__main__':main()
