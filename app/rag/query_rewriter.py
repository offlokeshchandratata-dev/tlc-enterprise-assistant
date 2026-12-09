"""Query rewriting for retrieval.

Follow-ups like "how do I restart it?" retrieve nothing useful on their own.
When there is conversation history, a fast model rewrites the question into a
standalone query. Without history the question is used as-is, which saves
one LLM call (latency + cost) on most first turns.
"""

from __future__ import annotations

import json

from app.llm.llm_provider import LLMRequest, LLMTask, LLMUnavailableError
from app.llm.model_router import LLMGateway
from app.llm.usage import UsageTracker
from app.monitoring.logging import get_logger
from app.prompts.query_rewrite_prompt import build_query_rewrite_messages

logger = get_logger(__name__)


class QueryRewriter:
    def __init__(self, gateway: LLMGateway) -> None:
        self._gateway = gateway

    async def rewrite(self, question: str, history: list[str], usage: UsageTracker) -> str:
        if not history:
            return question
        request = LLMRequest(
            task=LLMTask.REWRITE,
            messages=build_query_rewrite_messages(question=question, history=history),
            json_mode=True,
            max_tokens=120,
            hints={"query": question, "history": history},
        )
        try:
            resp = usage.record(LLMTask.REWRITE, await self._gateway.complete(request))
            rewritten = str(json.loads(resp.text)["query"]).strip()
        except (LLMUnavailableError, ValueError, KeyError, TypeError) as exc:
            # Degrade gracefully: the raw question still retrieves something.
            logger.warning("rag.rewrite_failed", error=str(exc)[:200])
            return question
        return rewritten or question
