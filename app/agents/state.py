"""Shared state passed between LangGraph nodes.

Each node returns a *partial* update; LangGraph merges it into the state.
``steps`` uses an additive reducer so every node appends its own trace entry
(node, duration, decision) — that trace is returned to the client and logged,
which makes agent behaviour debuggable and evaluable.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, TypedDict

from app.database.vector_store import SearchFilters
from app.llm.usage import UsageTracker
from app.memory.session_service import ConversationContext
from app.rag.rag_service import GenerationOutcome, RetrievalOutcome
from app.security.rbac import Principal

Intent = Literal["knowledge", "troubleshooting", "summarization", "sql", "tool"]
INTENTS: tuple[str, ...] = ("knowledge", "troubleshooting", "summarization", "sql", "tool")


class StepTrace(TypedDict, total=False):
    node: str
    ms: float
    detail: dict[str, Any]


class AgentState(TypedDict, total=False):
    # --- input
    question: str
    principal: Principal
    conversation: ConversationContext
    filters: SearchFilters | None
    session_id: str | None
    usage: UsageTracker
    strict: bool  # prompt-injection suspicion → stricter prompts
    contains_pii: bool
    # --- routing
    intent: Intent
    route_confidence: float
    route_reasoning: str
    needs_tools: bool
    # --- work products
    retrieval: RetrievalOutcome | None
    sql: dict[str, Any] | None
    tool_results: list[dict[str, Any]]
    pending_actions: list[dict[str, Any]]
    facts: list[str]
    generation: GenerationOutcome | None
    validation: dict[str, Any] | None
    attempts: int
    # --- output
    final: dict[str, Any]
    steps: Annotated[list[StepTrace], operator.add]
