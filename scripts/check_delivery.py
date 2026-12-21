"""Read-only delivery/evidence audit and optional local-runtime readiness check.

Never reads token/password contents, starts services, pulls images or calls models.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'scripts'),str(ROOT/'src')]
DOCS=['README.md','docs/DELIVERY.md','docs/ARCHITECTURE.md','docs/CONTRIBUTIONS.md','docs/DEMO_GUIDE.md']


def command(argv):
    result=subprocess.run(argv,cwd=ROOT,capture_output=True,text=True,timeout=20)
    if result.returncode:raise ValueError('local_check_failed')
    return result.stdout


def artifacts():
    validator=command([sys.executable,'scripts/validate_artifacts.py']).strip()
    verified=json.loads(command([sys.executable,'scripts/verify_onyx_sources.py']))
    assert verified['upstream_revision']=='a757433ddef3b75a4286e026ee943c6bc63950bc'
    index=json.loads((ROOT/'docs/DELIVERY_EVIDENCE.json').read_text())
    evidence_files=set();tests=[]
    for entry in index['tests']:
        path=ROOT/entry['log'];log=path.read_text()
        match=re.search(r'Ran (\d+) tests? in [^\n]+\n\nOK\s*$',log)
        assert match and int(match[1])==entry['count'],entry['id']
        assert (ROOT/entry['report']).is_file()
        tests.append({'id':entry['id'],'count':entry['count']});evidence_files.add(entry['log'])
    perf=index['performance'];result=json.loads((ROOT/perf['result']).read_text())
    summary=json.loads((ROOT/perf['summary']).read_text())
    assert result['passed'] and result['real_model_calls']==0 and not result['smoke']
    assert result['checks']['idempotent_tickets']==perf['requests']==sum(s['drafts'] for s in summary['scenarios'])
    assert result['checks']['imports_verified']==perf['imports']
    assert result['checks']['cross_scope_denials']==perf['denials']
    assert all(s['http_errors']==0 for s in summary['scenarios'])
    cases=json.loads((ROOT/index['data']['path']).read_text())
    assert len(cases)==10 and all(x['review_status']=='human_pending' for x in cases)
    assert sum(x['origin_kind']=='public_discussion' for x in cases)==6
    assert sum(x['origin_kind']=='synthetic' for x in cases)==4
    if 'retrieval_preparation' in index['data']:
        entry=index['data']['retrieval_preparation'];prepared=json.loads((ROOT/entry['report']).read_text())
        assert prepared['retriever']==entry['retriever']
        for key in ['original_question_nonempty','manual_diagnostic_nonempty']:
            assert prepared['summary'][key]==entry[key]
        assert prepared['model_calls']==0 and prepared['summary']['quality_scores'] is None
        assert all(hashlib.sha256((ROOT/name).read_bytes()).hexdigest()==value for name,value in prepared['inputs'].items())
        if 'query_profile' in entry:
            assert prepared['query_profile']==entry['query_profile']
            assert all(hashlib.sha256((ROOT/name).read_bytes()).hexdigest()==value for name,value in prepared['retrieval_implementation'].items())
            historical=json.loads((ROOT/entry['historical_report']).read_text())
            assert historical['summary']['original_question_nonempty']==0
            assert historical['inputs']==prepared['inputs']
            evidence_files.add(entry['historical_report'])
        evidence_files.add(entry['report'])
    if 'version_source_candidate' in index:
        entry=index['version_source_candidate']
        checked=json.loads(command([sys.executable,'scripts/build_version_candidates.py','--check',entry['corpus']]))
        assert checked['read_only_check'] and not checked['active']
        candidate=json.loads((ROOT/entry['corpus']).read_text());manifest=json.loads((ROOT/entry['manifest']).read_text())
        notes=json.loads((ROOT/entry['notes']).read_text())
        assert len(candidate['records'])==entry['records'] and candidate['active_in_workbench']==entry['active_in_workbench']
        assert len(manifest['files'])==entry['source_files_verified']
        candidate_sha=hashlib.sha256((ROOT/entry['corpus']).read_bytes()).hexdigest()
        manifest_sha=hashlib.sha256((ROOT/entry['manifest']).read_bytes()).hexdigest()
        assert notes['candidate_corpus_sha256']==candidate_sha and notes['source_capture_sha256']==manifest_sha
        assert all(r['scores'] is None for r in notes['cases'])
        for path in entry['retrieval_reports']:
            audited=json.loads((ROOT/path).read_text())
            assert audited['base_nonempty']==entry['base_nonempty'] and audited['candidate_nonempty']==entry['candidate_nonempty']
            assert audited['candidate_corpus_sha256']==candidate_sha and audited['capture_manifest_sha256']==manifest_sha
            assert not audited['candidate_is_active'] and audited['real_model_calls']==0 and audited['quality_scores'] is None
            evidence_files.add(path)
        evidence_files.update([entry['corpus'],entry['notes'],entry['manifest']])
    evidence_files.update(perf[k] for k in ['result','summary','analysis','protection'])
    if 'image_snapshot_recovery' in index:
        recovered=index['image_snapshot_recovery']
        snapshot=json.loads((ROOT/recovered['report']).read_text())
        equivalent=json.loads((ROOT/recovered['platform_equivalence']).read_text())
        assert snapshot['passed'] and snapshot['old_app_files_verified']==114
        assert snapshot['exact_old_image_id_restored']==recovered['original_outer_image_id_restored']
        assert all(v['identical'] and v['original']==v['recovered'] for v in equivalent['platform_image'].values())
        evidence_files.update([recovered['report'],recovered['platform_equivalence']])
    evidence_files.update(index['failure_records'])
    for path in evidence_files:assert (ROOT/path).is_file()
    for name in DOCS:
        path=ROOT/name
        for target in re.findall(r'\]\(([^)]+)\)',path.read_text()):
            if '://' in target or target.startswith('#'):continue
            assert (path.parent/target.split('#')[0]).exists(),name+':'+target
    return {'source_integrity':validator,'native_upstream_revision':verified['upstream_revision'],
            'native_upstream_files':verified['verified_files'],'tests':tests,
            'performance':{'requests':perf['requests'],'imports':perf['imports'],'denials':perf['denials']},
            'candidates_human_pending':10,'real_model_calls':0,
            'evidence_sha256':{p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in sorted(evidence_files)}}


def runtime():
    from container_stack import image_record
    from run_postgres_probe import IMAGE as PG_IMAGE
    from support_workbench.parsing import IMAGE as PARSER_IMAGE,LABEL
    assert sys.platform.startswith('linux'),'linux_required'
    for module in ['psycopg','fastapi','playwright']:
        assert importlib.util.find_spec(module),module+'_missing'
    image=image_record()
    index=json.loads((ROOT/'docs/DELIVERY_EVIDENCE.json').read_text())
    if 'image_snapshot_recovery' in index:
        snapshot=json.loads((ROOT/index['image_snapshot_recovery']['report']).read_text())
        for tag,expected in [(snapshot['current_image_retained']['tag'],snapshot['current_image_retained']['image']),
                             (snapshot['recovered_tag'],snapshot['recovered_image'])]:
            assert command(['docker','image','inspect',tag,'--format','{{.Id}}']).strip()==expected,'retained_image_missing'
    for ref in [PG_IMAGE,PARSER_IMAGE]:command(['docker','image','inspect',ref,'--format','{{.Id}}'])
    assert not command(['docker','ps','-aq','--filter','label='+LABEL]).strip(),'parser_not_idle'
    with socket.socket() as stream:
        stream.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);stream.bind(('127.0.0.1',18189))
    available=int(next(x.split()[1] for x in Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:')))
    assert available>=4*1024**2,'insufficient_headroom'
    import playwright
    from playwright.sync_api import sync_playwright
    metadata=Path(playwright.__file__).parent/'driver/package/browsers.json'
    browsers=json.loads(metadata.read_text())['browsers']
    revision=next(x['revision'] for x in browsers if x['name']=='chromium-headless-shell')
    headless=ROOT/'runtime/browser-cache'/('chromium_headless_shell-'+revision)/'chrome-linux/headless_shell'
    with sync_playwright() as pw:
        browser=Path(pw.chromium.executable_path)
        assert browser.is_file() or headless.is_file(),'cached_chromium_missing'
    assert (ROOT/'runtime/browser-fonts/fonts.conf').is_file(),'browser_font_config_missing'
    return {'platform':'linux','image':image['image'],'image_size_bytes':image['size_bytes'],
            'pg_and_parser_images_cached':True,'chromium_cached':True,'parser_idle':True,
            'replay_port_available':18189,'host_available_mib':round(available/1024,1),
            'check_reserves_no_resources':True,'provider_keys_read':False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifacts-only',action='store_true');parser.add_argument('--output',type=Path)
    args=parser.parse_args();report={'passed':False,'read_only':True}
    try:
        report['artifacts']=artifacts()
        if not args.artifacts_only:report['runtime']=runtime()
        report['passed']=True
    except Exception as error:
        # Errors may originate from libraries; do not print raw configuration.
        report['failure_class']=type(error).__name__
        if isinstance(error,AssertionError) and error.args and re.fullmatch(r'[a-z_]+',str(error.args[0])):
            report['reason']=str(error.args[0])
    if args.output:
        path=args.output.resolve()
        if not path.is_relative_to(ROOT/'evidence') or path.exists():raise ValueError('new_evidence_file_required')
        with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w') as stream:json.dump(report,stream,indent=2)
    summary={'passed':report['passed'],'read_only':True,
             'verified_test_groups':len(report.get('artifacts',{}).get('tests',[])),
             'native_upstream_files':report.get('artifacts',{}).get('native_upstream_files'),
             'runtime_checked':not args.artifacts_only,'details_file':str(args.output) if args.output else None}
    if not report['passed']:summary.update(failure_class=report.get('failure_class'),reason=report.get('reason'))
    print(json.dumps(summary,ensure_ascii=False))
    if not report['passed']:raise SystemExit(1)

if __name__=='__main__':main()
