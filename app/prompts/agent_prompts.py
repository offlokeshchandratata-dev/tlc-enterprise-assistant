"""Prompts for the agent layer: router, validator, text-to-SQL, tool selection."""

from __future__ import annotations

from collections.abc import Sequence

from app.llm.llm_provider import ChatMessage

ROUTER_SYSTEM = """You route requests for an enterprise knowledge assistant.
Choose exactly one intent:
- "knowledge": a question answered from documentation, policies, API docs or KB articles.
- "troubleshooting": diagnosing or fixing an error, outage, alert or degraded service.
- "summarization": summarise documents, incidents or a topic.
- "sql": counts, lists, trends or aggregates over incidents or support tickets.
- "tool": check live service status, look up incidents for a service, or create a ticket.
Return JSON: {"intent": "...", "confidence": 0.0-1.0, "reasoning": "<one sentence>"}"""


def build_router_messages(*, question: str, history: Sequence[str]) -> list[ChatMessage]:
    convo = "\n".join(f"- {h}" for h in history[-3:]) or "(none)"
    return [
        ChatMessage(role="system", content=ROUTER_SYSTEM),
        ChatMessage(role="user", content=f"Recent messages:\n{convo}\n\nRequest: {question}"),
    ]


VALIDATOR_SYSTEM = """You verify that an answer is fully supported by its sources.
For each factual claim in the answer, check whether the sources or results state it.
Return JSON: {"faithful": true|false, "score": 0.0-1.0 (fraction of supported claims),
"unsupported_claims": ["..."]}"""


def build_validation_messages(
    *, answer: str, sources_text: str, facts: Sequence[str]
) -> list[ChatMessage]:
    facts_txt = "\n".join(f"- {f}" for f in facts) or "(none)"
    return [
        ChatMessage(role="system", content=VALIDATOR_SYSTEM),
        ChatMessage(
            role="user",
            content=(
                f"Sources:\n{sources_text}\n\nResults:\n{facts_txt}\n\nAnswer to check:\n{answer}"
            ),
        ),
    ]


SQL_SYSTEM = """You translate questions into ONE read-only PostgreSQL SELECT statement.
Allowed tables and columns:
- incidents(incident_key, title, service, severity ['SEV1'..'SEV4'],
  status ['open','mitigated','resolved'], team, started_at, resolved_at, root_cause, summary)
- support_tickets(ticket_key, title, service, team, priority ['P1'..'P4'],
  status ['open','in_progress','closed'], created_at, closed_at, created_by, description)
- service_status(service, status ['operational','degraded','outage'], notes, updated_at)
Rules: SELECT only, no semicolons, no other tables, always LIMIT 50 or less.
Known services: {services}. Known teams: {teams}.
Return JSON: {{"sql": "..."}}"""


def build_sql_messages(
    *, question: str, services: Sequence[str], teams: Sequence[str]
) -> list[ChatMessage]:
    return [
        ChatMessage(
            role="system",
            content=SQL_SYSTEM.format(services=", ".join(services), teams=", ".join(teams)),
        ),
        ChatMessage(role="user", content=question),
    ]


TOOL_SYSTEM = """You can call tools to look up live operational data or take actions.
Call a tool only when the request needs it. Use exact service names from: {services}."""


def build_tool_messages(*, question: str, services: Sequence[str]) -> list[ChatMessage]:
    return [
        ChatMessage(role="system", content=TOOL_SYSTEM.format(services=", ".join(services))),
        ChatMessage(role="user", content=question),
    ]
