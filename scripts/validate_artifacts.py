"""Offline evidence and dataset integrity check. No model/service calls."""
import hashlib,json,pathlib
root=pathlib.Path(__file__).resolve().parents[1]
manifest=json.loads((root/'evidence/source-manifest.json').read_text())
for row in manifest:
 p=root/row['path']
 assert p.is_relative_to(root/'reference')
 assert hashlib.sha256(p.read_bytes()).hexdigest()==row['sha256'], row['path']
cases=json.loads((root/'data/development.json').read_text())
assert len(cases)==10 and len({x['case_id'] for x in cases})==10
assert len({x['case_family'] for x in cases})==10
for row in cases:
 assert row['split']=='development' and row['review_status']=='human_pending'
 assert row['origin_kind'] in ('public_discussion','synthetic')
 for ref in row['evidence_refs']:
  assert hashlib.sha256((root/ref['path']).read_bytes()).hexdigest()==ref['sha256']
assert sum(r['origin_kind']=='public_discussion' for r in cases)==6
assert sum(r['eligibility']=='candidate' for r in cases)==9
for version,status in [('0.115.6',422),('0.123.2',200)]:
 r=json.loads((root/f'evidence/upload-{version}.json').read_text())
 assert r['fastapi']==version and r['cases']['empty_text']['status']==status
print(f'PASS: {len(manifest)} source hashes, 10 candidates, two upload-version observations')
