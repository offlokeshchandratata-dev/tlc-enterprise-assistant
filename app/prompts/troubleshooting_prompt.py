"""Troubleshooting prompt: diagnosis-first, numbered steps, runbook-grounded."""

from __future__ import annotations

from collections.abc import Sequence

from app.llm.llm_provider import ChatMessage
from app.prompts.rag_prompt import PromptSource, format_history, format_sources
from app.prompts.system_prompt import system_prompt

TROUBLESHOOTING_INSTRUCTIONS = """You are helping an engineer troubleshoot a live problem.
Structure the answer as:
1. Most likely cause (one or two sentences, cited).
2. Numbered diagnostic and remediation steps, in the order to perform them, each cited.
   Include exact commands only if they appear in the sources.
3. When to escalate, if the sources say.
Mention related past incidents from the sources if relevant. Do not guess commands."""


def build_troubleshooting_messages(
    *,
    question: str,
    sources: Sequence[PromptSource],
    history: Sequence[tuple[str, str]] = (),
    summary: str | None = None,
    facts: Sequence[str] = (),
    strict: bool = False,
) -> list[ChatMessage]:
    parts = []
    convo = format_history(history, summary)
    if convo:
        parts.append(f"Conversation so far:\n{convo}")
    if facts:
        parts.append("Live data from tools and databases:\n" + "\n".join(f"- {f}" for f in facts))
    parts.append("Sources:\n" + (format_sources(sources) if sources else "(none retrieved)"))
    parts.append(f"Problem: {question}")
    return [
        ChatMessage(
            role="system",
            content=system_prompt(strict=strict) + "\n" + TROUBLESHOOTING_INSTRUCTIONS,
        ),
        ChatMessage(role="user", content="\n\n".join(parts)),
    ]
