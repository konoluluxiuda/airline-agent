"""Loopback-only launcher. No real provider adapter is configured here."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from support_workbench.knowledge import Principal
from support_workbench.workflow import Workflow
from support_workbench.workflow_api import create_app


def prepare(directory):
    directory = directory.resolve()
    if directory == ROOT / 'runtime' or not directory.is_relative_to((ROOT / 'runtime').resolve()):
        raise ValueError('State must be in a dedicated child directory of this project/runtime')
    credentials = directory / 'access.json'
    database = directory / 'workbench.sqlite'
    if not directory.exists():
        directory.mkdir(parents=True, mode=0o700)
        workflow = Workflow(database)
        workflow.knowledge.provision('demo-support', 'support-demo')
        workflow.knowledge.provision('demo-reviewer', 'support-demo')
        workflow.provision_role(Principal('demo-support'), 'support')
        workflow.provision_role(Principal('demo-reviewer'), 'reviewer')
        workflow.knowledge.provision('demo-editor', 'support-demo', 'editor')
        corpus = json.loads((ROOT / 'data/corpus-v1.json').read_text())
        for record in corpus['records']:
            workflow.knowledge.ingest(Principal('demo-editor'), **record)
        workflow.create(Principal('demo-support'), 'TestClient 中找不到 lifespan 初始化的状态。请协助核对测试的执行方式。', '0.123.2')
        tokens = {user: secrets.token_urlsafe(32) for user in ('demo-support', 'demo-reviewer')}
        with os.fdopen(os.open(credentials, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as file:
            json.dump(tokens, file, indent=2)
    else:
        if not credentials.is_file() or not database.is_file():
            raise ValueError('Incomplete/existing state directory; choose a new directory, never overwrite it')
        if credentials.stat().st_mode & 0o077:
            raise ValueError('Local access.json must have mode 600')
        tokens = json.loads(credentials.read_text())
        workflow = Workflow(database)
    return workflow, {hashlib.sha256(token.encode()).hexdigest(): user for user, token in tokens.items()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--state', default='runtime/web-demo')
    parser.add_argument('--port', type=int, default=18180)
    parser.add_argument('--fixture', action='store_true', help='Explicit deterministic TestClient/lifespan fixture; no real model')
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535 or args.port in {7896, 7934, 3037, 3038}:
        parser.error('Choose an unprivileged port outside the frozen first project')
    workflow, hashes = prepare(Path(args.state))
    runtime = None
    if args.fixture:
        sys.path[:0] = [str(ROOT / 'integration/onyx_probe'), str(ROOT / 'integration/workflow_probe')]
        from fixture import FakeLLM
        from business_policy import policy
        from support_workbench.workflow_runtime import WorkflowRuntime
        runtime = WorkflowRuntime(workflow, lambda: FakeLLM(policy))
    app = create_app(workflow, hashes, runtime, runtime_mode='fixture' if args.fixture else 'disabled')
    print(f'Local workbench: http://127.0.0.1:{args.port} | mode: {"fixture" if args.fixture else "disabled"}', flush=True)
    print(f'Local credentials (not printed): {Path(args.state) / "access.json"}', flush=True)
    import uvicorn
    uvicorn.run(app, host='127.0.0.1', port=args.port, access_log=False, log_level='warning')


if __name__ == '__main__':
    main()
