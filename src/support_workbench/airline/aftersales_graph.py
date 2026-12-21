"""Run the common callback graph with the read-only aftersales tool set."""

from copy import deepcopy
from importlib.metadata import version

from langchain.agents import create_agent
from langchain_core.tools import StructuredTool
from langgraph.errors import GraphRecursionError
from langsmith import tracing_context

from . import agent_graph as base
from .aftersales_model import tool_definitions


def run_aftersales_graph(initial_messages, model_call, tool_call, *, definitions=None):
    base._require(all(version(name) == expected for name, expected in base.FRAMEWORK_VERSIONS.items()),
                  "framework_version_mismatch")
    definitions = tool_definitions() if definitions is None else definitions
    names = {item["name"] for item in definitions}
    messages = base._initial_messages(initial_messages, names)
    model = base._HostModel(model_call, definitions)
    tools = [StructuredTool.from_function(base._unreachable_tool, name=item["name"],
                                         description=item["description"], args_schema=item["parameters"])
             for item in definitions]
    try:
        with tracing_context(enabled=False, parent=False, replicas=[]):
            graph = create_agent(model, tools, middleware=[base._HostTools(tool_call, names)],
                                 checkpointer=None, store=None, cache=None, response_format=None,
                                 name="airline-aftersales-read-only")
            result = graph.invoke({"messages": messages}, config={
                "recursion_limit": base.MAX_GRAPH_STEPS, "callbacks": [], "max_concurrency": 1,
            })
    except base._CallbackAbort as error:
        raise error.original from None
    except GraphRecursionError:
        raise base.GraphProtocolError("graph_step_limit") from None
    base._require(model._final_action is not None, "graph_missing_final_action")
    return {"action": deepcopy(model._final_action), "transcript": base._transcript(result["messages"])}
