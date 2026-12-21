"""Verify source coverage and exact-version visibility, not answer quality."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from support_workbench.knowledge import KnowledgeStore, Principal


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT / 'evidence'):
        raise ValueError('output must be in this project evidence directory')
    output.mkdir(parents=True, exist_ok=False)
    cases = json.loads((ROOT / 'data/development.json').read_text())
    rubric = json.loads((ROOT / 'data/development-rubric-v1.json').read_text())
    records = json.loads((ROOT / 'data/corpus-v1.json').read_text())['records']
    assert len(cases) == len(rubric['cases']) == 10
    by_id = {r['case_id']: r for r in rubric['cases']}
    assert set(by_id) == {c['case_id'] for c in cases}
    for record in records:
        for part in record['provenance']['parts']:
            assert digest(ROOT / 'reference/fastapi' / part['path']) == part['sha256']
    rows = []
    with tempfile.TemporaryDirectory(prefix='support-data-audit-') as tmp:
        store = KnowledgeStore(Path(tmp) / 'audit.sqlite')
        store.provision('audit-editor', 'audit-workspace', 'editor')
        store.provision('audit-reader', 'audit-workspace')
        ids = {r['source_key']: store.ingest(Principal('audit-editor'), **r) for r in records}
        for case in cases:
            rule = by_id[case['case_id']]
            assert rule['human_review']['status'] == case['review_status'] == 'human_pending'
            assert rule['scores'] is None
            for ref in case['evidence_refs']:
                assert digest(ROOT / ref['path']) == ref['sha256']
            ref_paths = {r['path'].removeprefix('reference/fastapi/') for r in case['evidence_refs']}
            covered = [r for r in records if any(p['path'] in ref_paths for p in r['provenance']['parts'])]
            exact = [r for r in covered if r['version'] == case['environment']['version']]
            result = store.search(Principal('audit-reader'), query=rule['diagnostic_query'],
                                  version=case['environment']['version'], expected_workspace='audit-workspace')
            hit_ids = {h['evidence_id'] for h in result['hits']}
            expected_ids = {ids[r['source_key']] for r in exact}
            # This checks manually specified English diagnostic terms and version gates,
            # not recall on the Chinese question or semantic support of every claim.
            assert expected_ids <= hit_ids, case['case_id']
            answer_candidate = 'answer' in rule['acceptable_actions']
            assert not answer_candidate or expected_ids
            rows.append({'case_id': case['case_id'], 'original_expected_action': case['expected_action'],
                         'profile_acceptable_actions': rule['acceptable_actions'],
                         'reference_hashes_valid': True, 'reference_count': len(ref_paths),
                         'source_path_present_in_corpus': [r['source_key'] for r in covered],
                         'exact_version_source_keys': [r['source_key'] for r in exact],
                         'diagnostic_query': rule['diagnostic_query'], 'diagnostic_hits': len(hit_ids),
                         'positive_answer_candidate_under_profile': answer_candidate,
                         'human_approved': False, 'scores': None})
    report = {'scope': 'offline source and exact-version feasibility; no model evaluation',
              'dataset_sha256': digest(ROOT / 'data/development.json'),
              'rubric_sha256': digest(ROOT / 'data/development-rubric-v1.json'),
              'corpus_sha256': digest(ROOT / 'data/corpus-v1.json'),
              'candidate_count': len(rows), 'human_approved_count': 0,
              'positive_answer_candidate_count': sum(r['positive_answer_candidate_under_profile'] for r in rows),
              'excluded_from_unique_answer_scoring': ['DEV-004'],
              'model_calls': 0, 'quality_scores': None, 'cases': rows}
    (output / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({k: v for k, v in report.items() if k != 'cases'}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
