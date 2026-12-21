import json,os,subprocess,sys,tempfile,threading,unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from onyx.agents.models import ExecutionCheckpoint,RunStatus,AgentState
from onyx.agents.runtime import RunFailed
from onyx.agents.tools import PendingToolInput,HumanToolAnswer,InputMode,InputDecision
from onyx.llm.cancellation import AgentCancelled
from onyx.llm.exceptions import LLMContextLimitError
from onyx.llm.models import ToolResult,ToolResultMessage,UserMessage,AssistantMessage,ToolCall
from support_workbench.guard import Ledger,Rejected,validate_tool
from fixture import FakeLLM,agent,answer,call,tool,save_trace

OUT=Path(os.environ['PROBE_OUTPUT'])

class OriginalRuntime(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.models=[]; self.runs=[]
    def tearDown(self):
        for run,llm in self.runs:
            run.cancel(); self.assertTrue(run.wait_for_idle(5))
            save_trace(OUT/(self._testMethodName+'.json'),run,llm)
    def start(self,llm,*,steps=4,**kwargs):
        run=agent(llm,**kwargs).start(max_steps=steps,messages=[UserMessage(content='support request')])
        self.runs.append((run,llm)); return run
    def ledger(self):
        db=Ledger(Path(self.tmp.name)/'ledger.db'); db.create('request','alpha')
        db.start('request','alpha','host-run',1); return db
    def test_direct_finish(self):
        llm=FakeLLM(lambda *_:answer()); run=self.start(llm)
        self.assertEqual(run.result(5).output.text,'done'); self.assertEqual(len(llm.requests),1)
    def test_feedback_changes_query(self):
        queries=[]
        def search(inv):
            queries.append(inv.arguments['query'])
            return ToolResult(content=json.dumps({'hits':[] if inv.arguments['query']=='first' else ['doc-1232']}))
        def policy(request,_):
            receipts=[m for m in request.messages if isinstance(m,ToolResultMessage)]
            if not receipts:return call()
            data=json.loads(receipts[-1].text)
            return answer('doc-1232') if data['hits'] else call(args={'query':'optional file','version':'0.123.2'},call_id='retry')
        llm=FakeLLM(policy); run=self.start(llm,tools=[tool(execute=search)])
        self.assertEqual(run.result(5).output.text,'doc-1232')
        self.assertEqual(queries,['first','optional file']); self.assertEqual(len(llm.requests),3)
    def test_illegal_tool_never_executes(self):
        invoked=[]
        def policy(request,_):
            results=[m for m in request.messages if isinstance(m,ToolResultMessage)]
            if not results:return call('shell',{'command':'touch prohibited'})
            self.assertTrue(results[-1].is_error); return answer('denied')
        llm=FakeLLM(policy); run=self.start(llm,tools=[tool(execute=lambda x:invoked.append(x))])
        self.assertEqual(run.result(5).output.text,'denied'); self.assertEqual(invoked,[])
    def test_host_rejects_workspace_argument(self):
        invoked=[]
        def gate(ctx):
            try:validate_tool(ctx.call.name,ctx.call.arguments)
            except Rejected:return ToolResult(content='invalid_fields',is_error=True,terminate=True)
        llm=FakeLLM(lambda *_:call(args={'query':'x','version':'v','workspace':'beta'}))
        run=self.start(llm,tools=[tool(execute=lambda x:invoked.append(x))],before_tool_call=gate)
        run.result(5); self.assertEqual(invoked,[])
    def test_model_budget_counts_actual_dispatch(self):
        ledger=self.ledger(); llm=FakeLLM(lambda *_:call(call_id=str(len(llm.requests))),ledger)
        run=self.start(llm,steps=9,tools=[tool()])
        with self.assertRaises(RunFailed):run.result(5)
        self.assertEqual(len(llm.requests),4); self.assertEqual(llm.denials,['budget'])
    def test_context_retry_and_summary_count_three_in_one_step(self):
        ledger=self.ledger()
        def policy(*_):
            if len(llm.requests)==1:raise LLMContextLimitError('injected')
            return answer()
        llm=FakeLLM(policy,ledger)
        history=AgentState(messages=[UserMessage(content='previous request'),answer('previous answer')])
        run=self.start(llm,steps=1,state=history)
        self.assertEqual(run.result(5).steps,1); self.assertEqual(len(llm.requests),3)
        with ledger.transaction() as db:
            self.assertEqual(db.execute('SELECT models FROM run').fetchone()[0],3)
    def test_context_error_without_history_stops(self):
        def fail(*_):raise LLMContextLimitError('injected')
        llm=FakeLLM(fail); run=self.start(llm,steps=1)
        with self.assertRaises(RunFailed):run.result(5)
        self.assertEqual(len(llm.requests),1)
        self.assertEqual(run.status,RunStatus.ERROR)
    def test_parallel_tool_budget(self):
        ledger=self.ledger(); executed=[]
        def guarded(inv):
            try:ledger.reserve('host-run','alpha',inv.call_id,'tools')
            except Rejected:return ToolResult(content='tool_budget',is_error=True,terminate=True)
            executed.append(inv.call_id); return ToolResult(content='ok')
        calls=AssistantMessage(content=[ToolCall(id=str(i),name='search_knowledge',arguments={}) for i in range(9)])
        llm=FakeLLM(lambda request,_:answer() if len(llm.requests)>1 else calls)
        run=self.start(llm,tools=[tool(execute=guarded)])
        run.result(5); self.assertEqual(len(executed),6)
    def test_step_limit(self):
        llm=FakeLLM(lambda *_:call()); run=self.start(llm,steps=2,tools=[tool()])
        self.assertEqual(run.result(5).stop_reason,RunStatus.LIMIT)
        self.assertEqual(len(llm.requests),2)
    def test_cancel_discards_late_result(self):
        entered=threading.Event(); release=threading.Event()
        def blocked(*_):
            entered.set(); release.wait(3); return answer('late result')
        llm=FakeLLM(blocked); run=self.start(llm)
        try:
            self.assertTrue(entered.wait(3)); run.cancel(); release.set()
            with self.assertRaises(AgentCancelled):run.result(5)
            self.assertEqual(run.status,RunStatus.CANCELLED)
            self.assertIsNone(run.snapshot().answer_step_index)
        finally:release.set()
    def test_deadline(self):
        llm=FakeLLM(lambda *_:answer())
        run=agent(llm).start(max_steps=4,deadline_at=datetime.now(timezone.utc)-timedelta(seconds=1))
        self.runs.append((run,llm))
        with self.assertRaises(AgentCancelled):run.result(5)
        self.assertNotEqual(run.status,RunStatus.COMPLETE); self.assertEqual(len(llm.requests),0)
    def test_tool_failure_feedback(self):
        def fail(_):raise RuntimeError('injected retrieval outage')
        def policy(request,_):
            receipts=[m for m in request.messages if isinstance(m,ToolResultMessage)]
            if not receipts:return call()
            self.assertTrue(receipts[-1].is_error); return answer('cannot verify')
        llm=FakeLLM(policy); run=self.start(llm,tools=[tool(execute=fail)])
        self.assertEqual(run.result(5).output.text,'cannot verify')
    def test_checkpoint_fresh_process_no_tool_replay(self):
        completed=[]
        def policy(request,_):
            return AssistantMessage(content=[ToolCall(id='read',name='search_knowledge',arguments={}),
                ToolCall(id='clarify',name='clarify',arguments={})])
        llm=FakeLLM(policy)
        run=self.start(llm,agent_id='restore-me',tools=[
            tool(execute=lambda _: (completed.append('read') or ToolResult(content='saved evidence'))),
            tool('clarify',lambda _:PendingToolInput(request_id='version',prompt='Which version?',mode=InputMode.RESULT))])
        self.assertEqual(run.wait_until_settled(5).status,RunStatus.SUSPENDED)
        self.assertTrue(run.wait_for_idle(5)); self.assertEqual(completed,['read'])
        self.assertEqual(len(llm.requests),1)
        checkpoint=OUT/'checkpoint.json'
        run.handoff(save=lambda cp:checkpoint.write_text(cp.model_dump_json()))
        # A separate interpreter reconstructs actual upstream state from JSON.
        result=subprocess.run([sys.executable,str(Path(__file__).with_name('resume.py')),str(checkpoint)],
            capture_output=True,text=True,timeout=15,check=False)
        (OUT/'resume-child.log').write_text(result.stdout+result.stderr)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        resumed=json.loads((OUT/'resumed.json').read_text())
        self.assertEqual(resumed['output'],'version=0.123.2; saved evidence')
        self.assertEqual(resumed['tool_reexecutions'],0)

if __name__=='__main__':unittest.main()
