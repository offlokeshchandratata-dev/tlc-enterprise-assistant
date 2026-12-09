"""Tool Agent: function calling over the tool registry.

Two entry modes:
* intent == "tool": the model chooses tools for the user's request.
* troubleshooting with a named service: deterministic read-only enrichment
  (live status + recent incidents) — no model call needed to decide.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from app.agents.state import AgentState
from app.agents.tools import Catalog, ToolContext, ToolExecutor, summarize_tool_result
from app.database.postgres import PostgresDatabase
from app.llm.llm_provider import LLMRequest, LLMTask, LLMUnavailableError
from app.llm.model_router import LLMGateway
from app.prompts.agent_prompts import build_tool_messages

MAX_TOOL_CALLS = 3


class ToolAgent:
    def __init__(
        self, gateway: LLMGateway, executor: ToolExecutor, catalog: Catalog, db: PostgresDatabase
    ) -> None:
        self._gateway = gateway
        self._executor = executor
        self._catalog = catalog
        self._db = db

    async def __call__(self, state: AgentState) -> dict[str, Any]:
        started = time.perf_counter()
        services, teams = await self._catalog.get()
        question = state["question"]
        session_id = state.get("session_id")
        ctx = ToolContext(
            db=self._db,
            principal=state["principal"],
            session_id=uuid.UUID(session_id) if session_id else None,
        )

        calls: list[tuple[str, dict[str, Any]]] = []
        if state.get("intent") == "troubleshooting":
            q = question.lower()
            svc = next((s for s in services if s in q or s.split("-")[0] in q.split()), None)
            if svc:
                calls = [
                    ("get_service_status", {"service": svc}),
                    ("search_incidents", {"service": svc, "limit": 3}),
                ]
        else:
            try:
                resp = await self._gateway.complete(
                    LLMRequest(
                        task=LLMTask.TOOL_SELECT,
                        messages=build_tool_messages(question=question, services=services),
                        tools=self._executor.specs(),
                        max_tokens=300,
                        hints={
                            "query": question,
                            "services": services,
                            "teams": teams,
                            "default_team": "platform",
                        },
                    )
                )
                state["usage"].record(LLMTask.TOOL_SELECT, resp)
                calls = [(tc.name, tc.arguments) for tc in resp.tool_calls[:MAX_TOOL_CALLS]]
            except LLMUnavailableError:
                calls = []

        results = [await self._executor.run(name, args, ctx) for name, args in calls]
        facts = list(state.get("facts", [])) + [summarize_tool_result(r) for r in results]
        pending = [r for r in results if r.get("pending_approval")]
        update: dict[str, Any] = {
            "tool_results": results,
            "pending_actions": pending,
            "facts": facts,
            "steps": [
                {
                    "node": "tool_agent",
                    "ms": round((time.perf_counter() - started) * 1000, 2),
                    "detail": {
                        "calls": [{"tool": n, "args": a} for n, a in calls],
                        "ok": [r.get("ok") for r in results],
                        "pending_approval": len(pending),
                    },
                }
            ],
        }
        if not calls and state.get("intent") == "tool":
            update["intent"] = "knowledge"  # nothing to call → answer from docs
        return update


def route_after_tools(state: AgentState) -> str:
    if state.get("intent") == "knowledge" and state.get("retrieval") is None:
        return "rag_agent"
    return "response_agent"
