"""Summarisation prompts: documents (cited) and conversation memory."""

from __future__ import annotations

from collections.abc import Sequence

from app.llm.llm_provider import ChatMessage
from app.prompts.rag_prompt import PromptSource, format_sources
from app.prompts.system_prompt import system_prompt


def build_document_summary_messages(
    *, request: str, sources: Sequence[PromptSource], facts: Sequence[str] = ()
) -> list[ChatMessage]:
    body = []
    if facts:
        body.append("Records:\n" + "\n".join(f"- {f}" for f in facts))
    body.append("Sources:\n" + format_sources(sources))
    body.append(
        f"Request: {request}\n\nWrite a concise bullet-point summary of the key facts, "
        "decisions and action items. Cite each bullet like [1]."
    )
    return [
        ChatMessage(role="system", content=system_prompt()),
        ChatMessage(role="user", content="\n\n".join(body)),
    ]


CONVERSATION_SUMMARY_SYSTEM = """You compress chat history for an assistant's memory.
Keep: the user's goals, entities (services, error codes, incident ids), decisions,
and open questions. Drop pleasantries. At most 120 words. Plain text."""


def build_conversation_summary_messages(
    *, previous_summary: str | None, turns: Sequence[tuple[str, str]]
) -> list[ChatMessage]:
    lines = [f"{role}: {content}" for role, content in turns]
    prior = f"Existing summary: {previous_summary}\n\n" if previous_summary else ""
    return [
        ChatMessage(role="system", content=CONVERSATION_SUMMARY_SYSTEM),
        ChatMessage(role="user", content=prior + "New turns:\n" + "\n".join(lines)),
    ]
