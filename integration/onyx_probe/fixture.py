"""Deterministic LLM substitute around the unchanged upstream Onyx runtime.

Only transport is replaced. These policies prove feedback wiring, not language
model intelligence. No provider keys or production model adapter are present.
"""
import json
from uuid import uuid4
from onyx.agents.runtime import Agent
from onyx.agents.tools import AgentTool
from onyx.llm.interfaces import LLM,LLMConfig,GenerationContext
from onyx.llm.models import (AssistantMessage,TextContent,ToolCall,ToolDefinition,
 ToolResult,GenerationStartEvent,TextDeltaEvent,ToolCallStartEvent,ToolCallEndEvent,
 GenerationDoneEvent)
from onyx.tracing.flows import LLMFlow
from support_workbench.guard import Rejected


def answer(text='done'):
    return AssistantMessage(content=[TextContent(text=text)])


def call(name='search_knowledge',args=None,call_id='call'):
    return AssistantMessage(content=[ToolCall(id=call_id,name=name,
        arguments=args or {'query':'first','version':'0.123.2'})])


class FakeLLM(LLM):
    def __init__(self,policy,ledger=None):
        self.policy=policy
        self.ledger=ledger
        self.requests=[]
        self.denials=[]

    @property
    def config(self):
        return LLMConfig(model_provider='ollama',model_name='support-fixture',
            max_input_tokens=8192,temperature=0)

    def redact_error(self,text):
        return text

    def invoke(self,request,context=None):
        if context and context.cancellation:
            context.cancellation.check()
        dispatch_id=str(uuid4())
        if self.ledger:
            try:
                self.ledger.reserve('host-run','alpha',dispatch_id,'models')
            except Rejected as exc:
                self.denials.append(str(exc))
                raise
        self.requests.append(request.model_dump(mode='json'))
        message=self.policy(request,context)
        if self.ledger:
            self.ledger.receipt('host-run','alpha',dispatch_id,{'status':'fixture_response'})
        return message

    def stream(self,request,context=None):
        message=self.invoke(request,context)
        yield GenerationStartEvent()
        for index,block in enumerate(message.content):
            if isinstance(block,TextContent):
                yield TextDeltaEvent(content_index=index,text=block.text)
            else:
                yield ToolCallStartEvent(content_index=index,tool_call_id=block.id,tool_name=block.name)
                yield ToolCallEndEvent(content_index=index,tool_call=block)
        yield GenerationDoneEvent(stop_reason=message.stop_reason)


def tool(name='search_knowledge',execute=None):
    return AgentTool(definition=ToolDefinition(name=name,description='Offline probe tool',
        parameters={'type':'object'}),execute=execute or (lambda _:ToolResult(content='[]')))


def agent(llm,**kwargs):
    return Agent(llm,generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),**kwargs)


def save_trace(path,run,llm,**extra):
    path.write_text(json.dumps({'snapshot':run.snapshot().model_dump(mode='json'),
        'model_substitute_requests':llm.requests,'dispatch_denials':llm.denials,
        'real_model_calls':0,**extra},ensure_ascii=False,indent=2)+'\n')
