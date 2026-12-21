"""Explicit fixture replay, using real corpus/storage and the original runtime.

Run through run_workflow_demo.sh for network isolation. This trusted local setup
does not represent HTTP authentication or real model intelligence.
"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'integration/onyx_probe'),
               str(ROOT / 'integration/workflow_probe')]
from fixture import FakeLLM
from business_policy import policy
from support_workbench.knowledge import Principal
from support_workbench.workflow import Workflow
from support_workbench.workflow_runtime import WorkflowRuntime


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('directory', help='A new directory strictly inside this project/runtime')
    args = parser.parse_args()
    output = Path(args.directory).resolve()
    runtime_root = (ROOT / 'runtime').resolve()
    if not output.is_relative_to(runtime_root) or output == runtime_root:
        parser.error('Demo output must be a new child directory of this project/runtime')
    output.mkdir(parents=True, exist_ok=False)
    db = output / 'workbench.sqlite'
    workflow = Workflow(db)
    support, reviewer, editor = map(Principal, ['fixture-support', 'fixture-reviewer', 'fixture-editor'])
    for principal, role in [(support, 'support'), (reviewer, 'reviewer')]:
        workflow.knowledge.provision(principal.user_id, 'fixture-workspace')
        workflow.provision_role(principal, role)
    workflow.knowledge.provision(editor.user_id, 'fixture-workspace', 'editor')
    corpus = json.loads((ROOT / 'data/corpus-v1.json').read_text())
    for record in corpus['records']:
        workflow.knowledge.ingest(editor, **record)
    engine = WorkflowRuntime(workflow, lambda: FakeLLM(policy))
    created = workflow.create(support, 'My application state is missing during tests.', '0.123.2')
    request_id = created['id']
    clarification = engine.execute(support, request_id, 1)
    if clarification['state'] != 'needs_info':
        raise RuntimeError('Fixture did not reach clarification')
    workflow.supplement(support, request_id, 1, 'FastAPI 0.123.2, TestClient lifespan.')
    generated = engine.execute(support, request_id, 2)
    if generated['state'] != 'draft':
        raise RuntimeError('Fixture did not reach draft')
    edited = workflow.edit_draft(support, request_id, 2, generated['draft']['number'],
        {'text': '人工复核演示：使用 with TestClient(app) 上下文管理器运行 lifespan，再执行测试请求。',
         'citations': generated['draft']['citations']})
    draft = edited['draft']
    first = workflow.confirm(reviewer, request_id, 2, draft['number'], draft['digest'], 'demo-confirmation')
    second = workflow.confirm(reviewer, request_id, 2, draft['number'], draft['digest'], 'demo-confirmation')
    if first != second:
        raise RuntimeError('Duplicate confirmation changed ticket')
    restored = Workflow(db).get(reviewer, request_id)
    result = {'fixture_only': True, 'real_model_calls': 0, 'database': str(db.relative_to(ROOT)),
              'clarification': clarification, 'generated': generated, 'restored': restored,
              'confirmation_retry_same_ticket': first == second}
    (output / 'replay.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps({'fixture_only': True, 'real_model_calls': 0, 'database': str(db.relative_to(ROOT)),
        'request_id': request_id, 'state': restored['state'], 'ticket_id': first['ticket_id'],
        'draft_number': restored['draft']['number'], 'model_dispatches': restored['models'],
        'tool_dispatches': restored['tools'], 'confirmation_retry_same_ticket': True}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
