"""RAG Agent: retrieves ACL-filtered knowledge, then decides whether live
tools are also needed (e.g. troubleshooting a named service → check its
current status and recent incidents before answering)."""

from __future__ import annotations

import re
import time
from typing import Any

from app.agents.state import AgentState
from app.agents.tools import Catalog
from app.rag.rag_service import RAGService


class RAGAgent:
    def __init__(self, rag: RAGService, catalog: Catalog) -> None:
        self._rag = rag
        self._catalog = catalog

    async def __call__(self, state: AgentState) -> dict[str, Any]:
        started = time.perf_counter()
        outcome = await self._rag.retrieve(
            state["question"],
            state["principal"],
            history=state["conversation"].user_questions,
            usage=state["usage"],
            filters=state.get("filters"),
            focus_documents=state.get("intent") == "summarization",
        )
        needs_tools = False
        if state.get("intent") == "troubleshooting":
            services, _ = await self._catalog.get()
            q = state["question"].lower()
            needs_tools = any(
                re.search(rf"\b{re.escape(s)}\b", q) or s.split("-")[0] in q.split()
                for s in services
            )
        return {
            "retrieval": outcome,
            "needs_tools": needs_tools,
            "steps": [
                {
                    "node": "rag_agent",
                    "ms": round((time.perf_counter() - started) * 1000, 2),
                    "detail": {
                        "rewritten_query": outcome.rewritten_query,
                        "candidates": outcome.candidates,
                        "selected": len(outcome.chunks),
                        "context_tokens": outcome.context.token_count,
                        "injection_flags": outcome.context.injection_flags,
                        "needs_tools": needs_tools,
                    },
                }
            ],
        }


def route_after_retrieve(state: AgentState) -> str:
    return "tool_agent" if state.get("needs_tools") else "response_agent"
