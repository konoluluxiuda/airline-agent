"""Fresh-interpreter checkpoint restoration probe. Inherits network isolation."""
import json,os,sys
from pathlib import Path
from onyx.agents.models import ExecutionCheckpoint,RunStatus
from onyx.agents.tools import HumanToolAnswer,InputDecision
from onyx.llm.models import ToolResult,ToolResultMessage
from fixture import FakeLLM,agent,answer,tool,save_trace
cp=ExecutionCheckpoint.model_validate_json(Path(sys.argv[1]).read_text())
reexecutions=[]
def forbidden(inv):
    reexecutions.append(inv.call_id); raise AssertionError('Completed/pending tool was replayed')
def policy(request,_):
    receipts=[m.text for m in request.messages if isinstance(m,ToolResultMessage)]
    assert 'saved evidence' in receipts and '0.123.2' in receipts
    return answer('version=0.123.2; saved evidence')
llm=FakeLLM(policy)
a=agent(llm,agent_id='restore-me',state=cp.agent_state,tools=[tool(execute=forbidden),tool('clarify',forbidden)])
r=a.resume(cp.run_state)
try:
    assert r.wait_until_settled(5).status==RunStatus.SUSPENDED
    assert len(llm.requests)==0
    r.submit(HumanToolAnswer(request_id='version',decision=InputDecision.RESULT,result=ToolResult(content='0.123.2')))
    result=r.result(5); assert r.wait_for_idle(5)
    out=Path(os.environ['PROBE_OUTPUT'])
    save_trace(out/'resume-trace.json',r,llm)
    (out/'resumed.json').write_text(json.dumps({'output':result.output.text,'tool_reexecutions':len(reexecutions),'model_substitute_calls':len(llm.requests)}))
finally:
    r.cancel(); assert r.wait_for_idle(5)
