"""Deterministic development fixture, not a real model or production policy."""
import json
from fixture import answer, call
from onyx.llm.models import ToolResultMessage


def policy(request, context):
    results = [m for m in request.messages if isinstance(m, ToolResultMessage)]
    if not results:
        task = json.loads(request.messages[-1].text)
        if len(task['messages']) == 1:
            return answer(json.dumps({'action': 'clarify', 'question': '请补充测试复现方式：是否通过 with TestClient(app) 上下文管理器执行测试，并在上下文内发出请求？'}))
        return call(args={'query': 'TestClient lifespan', 'version': task['version']}, call_id='search')
    response = json.loads(results[-1].text)
    if 'hits' in response:
        if not response['hits']:
            return answer(json.dumps({'action': 'insufficient_evidence', 'reason': '当前资料库没有匹配该版本的证据，暂时无法提出有依据的处理建议。'}))
        return call('read_evidence', {'evidence_id': response['hits'][0]['evidence_id']}, call_id='read')
    return answer(json.dumps({'action': 'draft', 'text': '请使用 with TestClient(app) 上下文管理器执行 lifespan，并在上下文内发出测试请求。',
                              'citations': [response['evidence']['evidence_id']]}))

