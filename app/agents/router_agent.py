"""Router Agent: classifies the request and decides the path through the graph.

Uses a fast model with JSON output. Defensive by design: an unparseable or
low-confidence classification falls back to "knowledge" (plain RAG), which is
the safest path — it can only read documents the user is entitled to.
"""

from __future__ import annotations

import json
import time
from typing import Any

from app.agents.state import INTENTS, AgentState
from app.llm.llm_provider import LLMRequest, LLMTask, LLMUnavailableError
from app.llm.model_router import LLMGateway
from app.monitoring import metrics
from app.prompts.agent_prompts import build_router_messages

MIN_CONFIDENCE = 0.5


class RouterAgent:
    def __init__(self, gateway: LLMGateway) -> None:
        self._gateway = gateway

    async def __call__(self, state: AgentState) -> dict[str, Any]:
        started = time.perf_counter()
        question = state["question"]
        history = state["conversation"].user_questions
        intent, confidence, reasoning = "knowledge", 0.0, "default"
        try:
            resp = await self._gateway.complete(
                LLMRequest(
                    task=LLMTask.ROUTE,
                    messages=build_router_messages(question=question, history=history),
                    json_mode=True,
                    max_tokens=120,
                    hints={"query": question},
                )
            )
            state["usage"].record(LLMTask.ROUTE, resp)
            parsed = json.loads(resp.text)
            candidate = str(parsed.get("intent", "")).strip().lower()
            confidence = float(parsed.get("confidence", 0.0))
            reasoning = str(parsed.get("reasoning", ""))[:300]
            if candidate in INTENTS and confidence >= MIN_CONFIDENCE:
                intent = candidate
            else:
                reasoning = f"fallback to knowledge (got {candidate!r} @ {confidence})"
        except (LLMUnavailableError, ValueError, TypeError, AttributeError) as exc:
            reasoning = f"fallback to knowledge ({type(exc).__name__})"

        metrics.AGENT_ROUTES.labels(intent).inc()
        return {
            "intent": intent,
            "route_confidence": confidence,
            "route_reasoning": reasoning,
            "steps": [
                {
                    "node": "router",
                    "ms": round((time.perf_counter() - started) * 1000, 2),
                    "detail": {"intent": intent, "confidence": confidence, "reasoning": reasoning},
                }
            ],
        }


def route_after_classify(state: AgentState) -> str:
    """Conditional edge: which agent handles the request next."""
    return {"sql": "sql_agent", "tool": "tool_agent"}.get(state["intent"], "rag_agent")
