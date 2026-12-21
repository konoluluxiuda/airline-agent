"""Build a small official-source corpus. No discussions, answer keys or test data."""
import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / 'reference/fastapi'
REVISION = '3c54a8f07b70cdd40e3d81ea319e9fcccd2481d2'
SELECTIONS = [
    ('advanced/testing-events.md', None, None),
    ('tutorial/response-model.md', '## Add an output model', '## Return Type and Data Filtering'),
    ('tutorial/cors.md', None, None),
    ('tutorial/background-tasks.md', '## Caveat', '## Recap'),
]


def build():
    manifest = {r['path']: r for r in json.loads((ROOT / 'evidence/source-manifest.json').read_text())}

    def verified(path):
        key = str(path.relative_to(ROOT))
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != manifest[key]['sha256']:
            raise ValueError('snapshot_digest_mismatch: ' + key)
        return content.decode()

    records = []
    for relative, start, end in SELECTIONS:
        path = BASE / 'docs/en/docs' / relative
        raw = verified(path)
        begin = raw.index(start) if start else 0
        stop = raw.index(end, begin + len(start)) if end else len(raw)
        selected = raw[begin:stop].strip()
        parts = [{'path': str(path.relative_to(BASE)), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                  'line_start': raw[:begin].count('\n') + 1, 'line_end': raw[:stop].count('\n') + 1}]

        def include(match):
            # The upstream site expands docs_src from repository root, not docs/en/.
            rel = match.group(1)
            if not rel.startswith('../../docs_src/') or '..' in rel[len('../../'):].split('/'):
                raise ValueError('unsupported_include')
            target = (BASE / rel[len('../../'):]).resolve()
            if not target.is_relative_to((BASE / 'docs_src').resolve()):
                raise ValueError('include_outside_source_root')
            code = verified(target)
            part = {'path': str(target.relative_to(BASE)), 'sha256': hashlib.sha256(target.read_bytes()).hexdigest()}
            if part not in parts:
                parts.append(part)
            return '\n```python\n' + code.rstrip() + '\n```\n'

        expanded = re.sub(r'\{\*\s+(\S+)(?:\s+[^*]*)?\s+\*\}', include, selected)
        if '{*' in expanded:
            raise ValueError('unexpanded_include')
        records.append({'source_key': relative + '#' + (start or 'whole-document'),
            'version': '0.123.2', 'title': selected.splitlines()[0].lstrip('# '), 'body': expanded,
            'provenance': {'repository': 'fastapi/fastapi', 'revision': REVISION,
                'snapshot_id': 'fastapi-' + REVISION, 'parts': parts,
                'source_url': f'https://github.com/fastapi/fastapi/blob/{REVISION}/docs/en/docs/{relative}',
                'license': 'MIT; reference/fastapi/LICENSE', 'origin': 'official_snapshot',
                'version_policy': 'exact_snapshot_version_only; not a claim about all earlier releases',
                'transform': 'selected-section; full referenced code included; highlight-only directives ignored'}})
    result = {'schema_version': 1, 'retriever': 'sqlite-fts5-and-stable-id-v1', 'records': records}
    out = ROOT / 'data/corpus-v1.json'
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(f'{len(records)} official sections; includes expanded; no community answers or case keys')


if __name__ == '__main__':
    build()
