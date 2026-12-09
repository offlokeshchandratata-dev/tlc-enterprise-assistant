"""Response Agent.

Two nodes:
* ``draft`` — generates the grounded answer from retrieved sources plus SQL /
  tool facts, using the prompt for the routed intent.
* ``finalize`` — output guardrails (PII/secret redaction, system-prompt leak
  check), confidence scoring, and the response payload.
"""

from __future__ import annotations

import time
from typing import Any

from app.agents.state import AgentState
from app.llm.offline_provider import NOT_FOUND_ANSWER
from app.monitoring import metrics
from app.prompts.system_prompt import BASE_SYSTEM_PROMPT
from app.rag.context_builder import ContextBundle
from app.rag.rag_service import RAGService
from app.security.pii_filter import PIIFilter

_LEAK_MARKERS = [line.strip() for line in BASE_SYSTEM_PROMPT.splitlines() if len(line.strip()) > 40]


class ResponseDraftAgent:
    def __init__(self, rag: RAGService) -> None:
        self._rag = rag

    async def __call__(self, state: AgentState) -> dict[str, Any]:
        started = time.perf_counter()
        retrieval = state.get("retrieval")
        context = retrieval.context if retrieval else ContextBundle()
        attempts = int(state.get("attempts", 0))
        strict = bool(state.get("strict")) or attempts > 0  # retry → stricter grounding
        conv = state["conversation"]
        generation = await self._rag.generate(
            state["question"],
            context,
            intent=str(state.get("intent", "knowledge")),
            usage=state["usage"],
            history=conv.turns[-6:],
            summary=conv.summary,
            facts=list(state.get("facts", [])),
            strict=strict,
            contains_pii=bool(state.get("contains_pii")),
            retrieval_query=retrieval.rewritten_query if retrieval else None,
        )
        return {
            "generation": generation,
            "attempts": attempts + 1,
            "steps": [
                {
                    "node": "response_agent.draft",
                    "ms": round((time.perf_counter() - started) * 1000, 2),
                    "detail": {
                        "attempt": attempts + 1,
                        "provider": generation.provider,
                        "model": generation.model,
                        "sensitivity": generation.sensitivity.value,
                        "citations": len(generation.citations.citations),
                        "strict": strict,
                    },
                }
            ],
        }


def confidence_score(state: AgentState) -> tuple[float, str]:
    gen = state.get("generation")
    if gen is None or gen.text == NOT_FOUND_ANSWER:
        return 0.0, "none"
    val = state.get("validation") or {}
    faith = float(val.get("score", 1.0 if state.get("facts") else 0.5))
    coverage = (
        gen.citations.coverage if gen.citations.citations else (1.0 if state.get("facts") else 0.0)
    )
    retrieval = state.get("retrieval")
    top = max((c.rerank_score for c in retrieval.chunks), default=0.0) if retrieval else 0.0
    evidence = (
        min(1.0, top) if retrieval and retrieval.chunks else (1.0 if state.get("facts") else 0.0)
    )
    score = round(0.5 * faith + 0.3 * coverage + 0.2 * evidence, 3)
    label = "high" if score >= 0.75 else "medium" if score >= 0.5 else "low"
    return score, label


class ResponseFinalizer:
    def __init__(self, pii: PIIFilter) -> None:
        self._pii = pii

    async def __call__(self, state: AgentState) -> dict[str, Any]:
        started = time.perf_counter()
        gen = state.get("generation")
        text = gen.text if gen else NOT_FOUND_ANSWER
        guardrails: list[str] = []

        if any(marker in text for marker in _LEAK_MARKERS):
            text = (
                "I can't share my internal instructions. "
                "Please ask about our documentation or systems."
            )
            guardrails.append("system_prompt_leak_blocked")
            metrics.GUARDRAIL_EVENTS.labels("prompt_leak", "blocked").inc()

        redacted = self._pii.redact(text)
        if redacted.found:
            text = redacted.text
            guardrails.append("output_pii_redacted:" + ",".join(sorted(redacted.findings)))
            metrics.GUARDRAIL_EVENTS.labels("output_pii", "redacted").inc()

        score, label = confidence_score(state)
        validation = state.get("validation") or {}
        needs_review = bool(validation) and not validation.get("faithful", True)
        if needs_review:
            text += (
                "\n\nNote: parts of this answer could not be fully verified against the sources. "
                "Please check the cited documents."
            )

        retrieval = state.get("retrieval")
        final = {
            "answer": text,
            "intent": state.get("intent", "knowledge"),
            "citations": [c.model_dump(mode="json") for c in gen.citations.citations]
            if gen
            else [],
            "model": {"provider": gen.provider, "name": gen.model} if gen else None,
            "confidence": {"score": score, "label": label},
            "validation": validation or None,
            "needs_human_review": needs_review,
            "pending_actions": state.get("pending_actions", []),
            "sql": state.get("sql"),
            "facts": list(state.get("facts", [])),
            "guardrails": guardrails,
            "retrieval": {
                "rewritten_query": retrieval.rewritten_query,
                "candidates": retrieval.candidates,
                "selected": len(retrieval.chunks),
                "context_tokens": retrieval.context.token_count,
                "injection_flags": retrieval.context.injection_flags,
            }
            if retrieval
            else None,
            "sensitivity": gen.sensitivity.value if gen else "standard",
        }
        return {
            "final": final,
            "steps": [
                {
                    "node": "response_agent.finalize",
                    "ms": round((time.perf_counter() - started) * 1000, 2),
                    "detail": {"confidence": label, "guardrails": guardrails},
                }
            ],
        }
