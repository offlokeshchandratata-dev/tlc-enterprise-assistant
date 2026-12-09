"""Validation Agent: checks the draft answer against its evidence.

Checks, cheapest first:
1. Hallucinated citations (numbers that do not exist) — already stripped by the
   citation service; counted here.
2. Citation coverage — share of factual sentences carrying a citation.
3. Faithfulness — a fast model judges whether each claim is supported by the
   sources/facts (LLM-as-judge; the offline model uses lexical support).

If the answer is unfaithful, the graph regenerates once in strict mode; if it
still fails, the response is flagged for human review instead of being
silently returned as trustworthy.
"""

from __future__ import annotations

import json
import time
from typing import Any

from app.agents.state import AgentState
from app.llm.llm_provider import LLMRequest, LLMTask, LLMUnavailableError
from app.llm.model_router import LLMGateway
from app.llm.offline_provider import NOT_FOUND_ANSWER
from app.monitoring import metrics
from app.prompts.agent_prompts import build_validation_messages

MAX_ATTEMPTS = 2
FAITHFULNESS_THRESHOLD = 0.8


class ValidationAgent:
    def __init__(self, gateway: LLMGateway) -> None:
        self._gateway = gateway

    async def __call__(self, state: AgentState) -> dict[str, Any]:
        started = time.perf_counter()
        gen = state.get("generation")
        retrieval = state.get("retrieval")
        facts = list(state.get("facts", []))

        if gen is None or gen.text == NOT_FOUND_ANSWER or not gen.grounded:
            verdict: dict[str, Any] = {"skipped": True, "reason": "no grounded answer to validate"}
        else:
            sources = retrieval.context.as_hints() if retrieval else []
            sources_text = retrieval.context.as_text() if retrieval else ""
            try:
                resp = await self._gateway.complete(
                    LLMRequest(
                        task=LLMTask.VALIDATE,
                        messages=build_validation_messages(
                            answer=gen.text, sources_text=sources_text, facts=facts
                        ),
                        json_mode=True,
                        max_tokens=300,
                        hints={"answer": gen.text, "sources": sources, "facts": facts},
                    )
                )
                state["usage"].record(LLMTask.VALIDATE, resp)
                parsed = json.loads(resp.text)
                score = float(parsed.get("score", 0.0))
                verdict = {
                    "faithful": bool(parsed.get("faithful", score >= FAITHFULNESS_THRESHOLD))
                    and score >= FAITHFULNESS_THRESHOLD,
                    "score": round(score, 3),
                    "unsupported_claims": list(parsed.get("unsupported_claims", []))[:5],
                    "citation_coverage": gen.citations.coverage,
                    "invalid_citations": gen.citations.invalid_citations,
                    "judge": f"{resp.provider}:{resp.model}",
                }
            except (LLMUnavailableError, ValueError, TypeError) as exc:
                verdict = {
                    "skipped": True,
                    "reason": f"validator unavailable ({type(exc).__name__})",
                }

        outcome = (
            "skipped" if verdict.get("skipped") else ("pass" if verdict["faithful"] else "fail")
        )
        metrics.VALIDATION.labels(outcome).inc()
        return {
            "validation": verdict,
            "steps": [
                {
                    "node": "validation_agent",
                    "ms": round((time.perf_counter() - started) * 1000, 2),
                    "detail": {
                        "outcome": outcome,
                        **{k: v for k, v in verdict.items() if k != "unsupported_claims"},
                    },
                }
            ],
        }


def route_after_validation(state: AgentState) -> str:
    v = state.get("validation") or {}
    if v.get("skipped") or v.get("faithful", True):
        return "finalize"
    if int(state.get("attempts", 0)) < MAX_ATTEMPTS:
        return "response_agent"  # regenerate in strict mode
    return "finalize"  # give up gracefully; finalize flags for human review
