"""The LangGraph workflow.

    START
      └─► router ──(conditional)──┬─► rag_agent ──(needs tools?)──┬─► tool_agent ─┐
                                  ├─► sql_agent ──(ok?)───────────┼─► rag_agent   │
                                  └─► tool_agent ─────────────────┘               │
                                                                                  ▼
                                   response_agent (draft) ◄─────────── (all paths)
                                          │
                                   validation_agent ──(unfaithful & retries left)──► response_agent
                                          │
                                       finalize ─► END

Human-in-the-loop: write tools never execute inside the graph; they produce
pending actions that a person approves via the API, after which they run.
"""

from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph

from app.agents.rag_agent import RAGAgent, route_after_retrieve
from app.agents.response_agent import ResponseDraftAgent, ResponseFinalizer
from app.agents.router_agent import RouterAgent, route_after_classify
from app.agents.sql_agent import SQLAgent, route_after_sql
from app.agents.state import AgentState
from app.agents.tool_agent import ToolAgent, route_after_tools
from app.agents.validation_agent import ValidationAgent, route_after_validation


def build_knowledge_graph(
    *,
    router: RouterAgent,
    rag_agent: RAGAgent,
    sql_agent: SQLAgent,
    tool_agent: ToolAgent,
    response_agent: ResponseDraftAgent,
    validation_agent: ValidationAgent,
    finalizer: ResponseFinalizer,
) -> Any:
    graph = StateGraph(AgentState)
    graph.add_node("router", router)
    graph.add_node("rag_agent", rag_agent)
    graph.add_node("sql_agent", sql_agent)
    graph.add_node("tool_agent", tool_agent)
    graph.add_node("response_agent", response_agent)
    graph.add_node("validation_agent", validation_agent)
    graph.add_node("finalize", finalizer)

    graph.add_edge(START, "router")
    graph.add_conditional_edges(
        "router",
        route_after_classify,
        {"rag_agent": "rag_agent", "sql_agent": "sql_agent", "tool_agent": "tool_agent"},
    )
    graph.add_conditional_edges(
        "rag_agent",
        route_after_retrieve,
        {"tool_agent": "tool_agent", "response_agent": "response_agent"},
    )
    graph.add_conditional_edges(
        "sql_agent",
        route_after_sql,
        {"rag_agent": "rag_agent", "response_agent": "response_agent"},
    )
    graph.add_conditional_edges(
        "tool_agent",
        route_after_tools,
        {"rag_agent": "rag_agent", "response_agent": "response_agent"},
    )
    graph.add_edge("response_agent", "validation_agent")
    graph.add_conditional_edges(
        "validation_agent",
        route_after_validation,
        {"response_agent": "response_agent", "finalize": "finalize"},
    )
    graph.add_edge("finalize", END)
    return graph.compile()
