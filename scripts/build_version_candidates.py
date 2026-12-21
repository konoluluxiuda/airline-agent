"""Build an inactive official-source candidate corpus, never the live v1 file.

Only pinned public documentation and complete referenced code are copied into
text. Python includes are data and are never imported or executed.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from support_workbench.querying import PROFILE

CAPTURE = ROOT / 'evidence/version-source-capture/manifest.json'
BASE = ROOT / 'data/corpus-v1.json'
RELEASES = {'0.115.6': 'bb8c2a64981d3e806575a445115f29eddf014c77',
            '0.110.0': 'e40747f10ae911910e9cb9a9684576f3b21304c9',
            '0.123.2': '3c54a8f07b70cdd40e3d81ea319e9fcccd2481d2'}
SELECTIONS = [
    ('0.115.6', 'docs/en/docs/tutorial/request-files.md', '## Optional File Upload', '## `UploadFile` with Additional Metadata'),
    ('0.110.0', 'docs/en/docs/tutorial/background-tasks.md', '## Create a task function', '## Dependency Injection'),
    ('0.110.0', 'docs/en/docs/tutorial/background-tasks.md', '## Technical Details', '## Recap'),
    ('0.110.0', 'docs/en/docs/async.md', '### Other utility functions', '\n---'),
    ('0.123.2', 'docs/en/docs/tutorial/middleware.md', '## Multiple middleware execution order', '## Other middlewares'),
]


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def git_blob(raw):
    return hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()


def sources(manifest):
    rows = {}
    for row in manifest['files']:
        release = row['release']
        prefix = 'reference/fastapi-versioned/' + release + '/'
        if (release not in RELEASES or row['revision'] != RELEASES[release]
                or not row['path'].startswith(prefix)):
            raise ValueError('source_release_mismatch')
        relative = row['path'].removeprefix(prefix)
        path = (ROOT / row['path']).resolve()
        if not path.is_relative_to(ROOT / 'reference/fastapi-versioned' / release):
            raise ValueError('source_path_escape')
        raw = path.read_bytes()
        if digest(path) != row['sha256'] or git_blob(raw) != row['git_blob']:
            raise ValueError('source_digest_mismatch')
        expected_url = f"https://github.com/fastapi/fastapi/blob/{row['revision']}/{relative}"
        if row['source_url'] != expected_url or (release, relative) in rows:
            raise ValueError('source_identity_mismatch')
        rows[release, relative] = row
    return rows


def section(text, start, end):
    begin = text.index(start)
    stop = text.index(end, begin + len(start))
    return text[begin:stop].strip(), text[:begin].count('\n') + 1, text[:stop].count('\n')


def render(selected, release, verified):
    includes = []

    def expand(match, *, modern):
        relative = match.group(1)
        prefix = '../../' if modern else '../../../'
        if not relative.startswith(prefix + 'docs_src/'):
            raise ValueError('unsupported_include_path')
        relative = relative.removeprefix(prefix)
        if '..' in Path(relative).parts or (release, relative) not in verified:
            raise ValueError('unpinned_include')
        row = verified[release, relative]
        if row['role'] != 'candidate_include':
            raise ValueError('include_role_mismatch')
        raw = (ROOT / row['path']).read_text()
        if relative not in includes:
            includes.append(relative)
        return '\n```python\n' + raw.rstrip() + '\n```\n' if modern else raw.rstrip()

    result = re.sub(r'\{\*\s+(\S+)(?:\s+[^*]*)?\s+\*\}', lambda m: expand(m, modern=True), selected)
    result = re.sub(r'\{!\s*>?\s*(\S+?)\s*!\}', lambda m: expand(m, modern=False), result)
    if '{*' in result or '{!' in result:
        raise ValueError('unexpanded_include')
    return result, includes


def build():
    manifest = json.loads(CAPTURE.read_text())
    verified = sources(manifest)
    base = json.loads(BASE.read_text())
    for record in base['records']:
        for part in record['provenance']['parts']:
            path = (ROOT / 'reference/fastapi' / part['path']).resolve()
            if not path.is_relative_to(ROOT / 'reference/fastapi') or digest(path) != part['sha256']:
                raise ValueError('base_source_mismatch')
    records = copy.deepcopy(base['records'])
    for release, relative, start, end in SELECTIONS:
        row = verified[release, relative]
        selected, first, last = section((ROOT / row['path']).read_text(), start, end)
        body, includes = render(selected, release, verified)
        if len(body) > 6000:
            raise ValueError('selected_evidence_exceeds_tool_projection')
        parts = [{'path': relative, 'sha256': row['sha256'], 'git_blob': row['git_blob'],
                  'line_start': first, 'line_end': last}]
        for include in includes:
            entry = verified[release, include]
            parts.append({'path': include, 'sha256': entry['sha256'], 'git_blob': entry['git_blob']})
        license_path = (f'reference/fastapi-versioned/{release}/LICENSE' if release != '0.123.2'
                        else 'reference/fastapi/LICENSE')
        if release != '0.123.2' and (release, 'LICENSE') not in verified:
            raise ValueError('missing_release_license')
        record = {'source_key': relative.removeprefix('docs/en/docs/') + '#' + start,
                  'version': release, 'title': selected.splitlines()[0].lstrip('# '), 'body': body,
                  'provenance': {'repository': 'fastapi/fastapi', 'revision': row['revision'],
                      'snapshot_id': 'fastapi-' + row['revision'], 'source_release': release,
                      'application_version': release, 'reference_root': f'reference/fastapi-versioned/{release}',
                      'source_observed_at': manifest['captured_at'], 'support_knowledge_as_of': manifest['captured_at'],
                      'parts': parts, 'source_url': row['source_url'] + f'#L{first}-L{last}',
                      'license': 'MIT; ' + license_path, 'license_sha256': digest(ROOT / license_path),
                      'origin': 'official_snapshot',
                      'version_policy': 'exact_source_release_only; retrospective support at capture time; no original-incident chronology claim',
                      'transform': 'selected section; full pinned include code; passive text only; highlighting ignored'}}
        records.append(record)
    return {'schema_version': 1, 'profile': 'versioned-official-candidate-v1',
            'status': 'candidate_not_active_not_human_approved', 'active_in_workbench': False,
            'base_corpus': 'data/corpus-v1.json', 'base_sha256': digest(BASE),
            'capture_manifest': str(CAPTURE.relative_to(ROOT)), 'capture_sha256': digest(CAPTURE),
            'query_profile': PROFILE, 'source_files_verified': len(verified),
            'records': records, 'added_records': len(records) - len(base['records']),
            'knowledge_time_policy': 'captured-now retrospective support, not a reconstruction of evidence available on incident date',
            'scoring_rubric_for_candidate': None, 'human_review': 'pending', 'real_model_calls': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--output', type=Path)
    mode.add_argument('--check', type=Path)
    args = parser.parse_args()
    output = (args.output or args.check).resolve()
    if not output.is_relative_to(ROOT / 'data'):
        raise ValueError('new_candidate_data_path_required')
    value = build()
    if args.check:
        if json.loads(output.read_text()) != value:
            raise ValueError('candidate_corpus_stale_or_modified')
    else:
        with output.open('x') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
    print(json.dumps({'candidate': str(output.relative_to(ROOT)), 'records': len(value['records']),
                      'added': value['added_records'], 'active': False, 'human_review': 'pending',
                      'read_only_check': bool(args.check)}))


if __name__ == '__main__':
    main()
