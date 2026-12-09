"""Query rewriting: turn a conversational follow-up into a standalone,
retrieval-friendly query."""

from __future__ import annotations

from collections.abc import Sequence

from app.llm.llm_provider import ChatMessage

QUERY_REWRITE_SYSTEM = """You rewrite user questions for a search engine over internal
documentation (runbooks, incidents, policies, API docs).
- Resolve pronouns and references using the conversation ("it", "that service").
- Keep service names, error codes and ids exactly as written.
- Add obvious synonyms only if they help retrieval (e.g. "502" -> "502 bad gateway").
- Do not answer the question.
Return JSON: {"query": "<standalone search query>"}"""


def build_query_rewrite_messages(*, question: str, history: Sequence[str]) -> list[ChatMessage]:
    convo = "\n".join(f"- {h}" for h in history[-4:]) or "(none)"
    return [
        ChatMessage(role="system", content=QUERY_REWRITE_SYSTEM),
        ChatMessage(
            role="user",
            content=f"Previous user messages:\n{convo}\n\nCurrent question: {question}",
        ),
    ]
