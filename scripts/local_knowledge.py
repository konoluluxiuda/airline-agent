"""Developer CLI for the independent local corpus, without model calls.

This CLI is a trusted local database operator, not an HTTP authentication path.
The HTTP identity boundary is tested separately in knowledge_api.create_app.
"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from support_workbench.knowledge import KnowledgeStore, Principal


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('operation', choices=['init', 'search'])
    parser.add_argument('--query', default='TestClient lifespan')
    parser.add_argument('--version', default='0.123.2')
    args = parser.parse_args()
    db = ROOT / 'runtime/knowledge.sqlite'
    db.parent.mkdir(parents=True, exist_ok=True)
    if args.operation == 'init':
        if db.exists():
            parser.error('Database already exists; initialization never overwrites local state.')
        corpus = json.loads((ROOT / 'data/corpus-v1.json').read_text())
        store = KnowledgeStore(db)
        store.provision('corpus-loader', 'support-demo', 'editor')
        store.provision('demo-reader', 'support-demo', 'reader')
        ids = [store.ingest(Principal('corpus-loader'), **row) for row in corpus['records']]
        print(json.dumps({'database': str(db.relative_to(ROOT)), 'documents': len(ids),
            'evidence_ids': ids, 'real_model_calls': 0}, indent=2))
    else:
        if not db.exists():
            parser.error('Run init first.')
        result = KnowledgeStore(db).search(Principal('demo-reader'), query=args.query, version=args.version)
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
