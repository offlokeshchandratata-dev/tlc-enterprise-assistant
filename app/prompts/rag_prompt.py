"""Grounded-answer prompt: numbered, delimited sources + the question."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from app.llm.llm_provider import ChatMessage
from app.prompts.system_prompt import system_prompt


class PromptSource(Protocol):
    @property
    def number(self) -> int: ...
    @property
    def title(self) -> str: ...
    @property
    def section(self) -> str | None: ...
    @property
    def text(self) -> str: ...


def format_sources(sources: Sequence[PromptSource]) -> str:
    """Each source is wrapped in tags so the model can tell data from instructions."""
    parts = []
    for s in sources:
        label = f"{s.title} — {s.section}" if s.section else s.title
        parts.append(f'<source id="{s.number}" title="{label}">\n{s.text}\n</source>')
    return "\n\n".join(parts)


def format_history(history: Sequence[tuple[str, str]], summary: str | None) -> str:
    lines = []
    if summary:
        lines.append(f"Summary of earlier conversation: {summary}")
    lines += [f"{role.capitalize()}: {content}" for role, content in history]
    return "\n".join(lines)


def build_rag_messages(
    *,
    question: str,
    sources: Sequence[PromptSource],
    history: Sequence[tuple[str, str]] = (),
    summary: str | None = None,
    facts: Sequence[str] = (),
    strict: bool = False,
) -> list[ChatMessage]:
    blocks = []
    convo = format_history(history, summary)
    if convo:
        blocks.append(f"Conversation so far (for context only):\n{convo}")
    if facts:
        blocks.append("Results from databases and tools:\n" + "\n".join(f"- {f}" for f in facts))
    blocks.append(
        "Sources:\n" + (format_sources(sources) if sources else "(no sources were retrieved)")
    )
    blocks.append(
        f"Question: {question}\n\n"
        "Answer using only the sources and results above, citing sources like [1]. "
        "If they do not contain the answer, say so."
    )
    return [
        ChatMessage(role="system", content=system_prompt(strict=strict)),
        ChatMessage(role="user", content="\n\n".join(blocks)),
    ]
