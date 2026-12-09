"""Chat orchestration around the agent graph.

input guardrails (injection score, PII redaction)
  → session context (summary + recent turns within budget)
  → answer cache (first turns only)
  → LangGraph workflow
  → persist user + assistant messages (Postgres + Redis)
  → cache, audit, metrics
  → background: rolling conversation summary
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from opentelemetry import trace
from pydantic import BaseModel, Field

from app.agents.state import AgentState
from app.core.exceptions import AppError
from app.database.vector_store import SearchFilters
from app.llm.usage import UsageSummary, UsageTracker
from app.memory.session_service import ConversationContext, SessionService
from app.monitoring import metrics
from app.monitoring.logging import get_logger
from app.security.pii_filter import PIIFilter
from app.security.prompt_guard import PromptGuard
from app.security.rbac import Principal
from app.services.audit import AuditService
from app.services.cache import AnswerCache

logger = get_logger(__name__)
tracer = trace.get_tracer(__name__)

CACHEABLE_INTENTS = frozenset({"knowledge", "summarization"})


class PromptRejectedError(AppError):
    status_code = 400
    code = "prompt_rejected"


class ChatResult(BaseModel):
    answer: str
    intent: str
    citations: list[dict[str, Any]]
    model: dict[str, str] | None
    confidence: dict[str, Any]
    validation: dict[str, Any] | None
    needs_human_review: bool
    pending_actions: list[dict[str, Any]] = Field(default_factory=list)
    guardrails: list[str] = Field(default_factory=list)
    retrieval: dict[str, Any] | None
    sql: dict[str, Any] | None
    facts: list[str] = Field(default_factory=list)  # tool/SQL results the answer used
    sensitivity: str
    usage: UsageSummary
    latency_ms: float
    cached: bool = False
    session_id: uuid.UUID | None = None
    message_id: uuid.UUID | None = None
    steps: list[dict[str, Any]] = Field(default_factory=list)


class ChatService:
    def __init__(
        self,
        *,
        graph: Any,
        sessions: SessionService,
        cache: AnswerCache,
        audit: AuditService,
        guard: PromptGuard,
        pii: PIIFilter,
    ) -> None:
        self._graph = graph
        self._sessions = sessions
        self._cache = cache
        self._audit = audit
        self._guard = guard
        self._pii = pii

    async def ask(
        self,
        principal: Principal,
        question: str,
        *,
        session_id: uuid.UUID | None = None,
        filters: SearchFilters | None = None,
        request_id: str | None = None,
    ) -> ChatResult:
        started = time.perf_counter()
        guardrails: list[str] = []

        # ---- input guardrails
        guard = self._guard.score(question)
        if guard.blocked:
            metrics.GUARDRAIL_EVENTS.labels("prompt_injection", "blocked").inc()
            await self._audit.record(
                action="chat.ask",
                outcome="blocked",
                user_id=principal.user_id,
                request_id=request_id,
                details={"guard_score": guard.score, "rules": guard.matched},
            )
            raise PromptRejectedError(
                "This request looks like an attempt to override the assistant's safety rules.",
                details={"rules": guard.matched},
            )
        if guard.suspicious:
            guardrails.append("prompt_injection_suspected:" + ",".join(guard.matched))
            metrics.GUARDRAIL_EVENTS.labels("prompt_injection", "flagged").inc()

        redaction = self._pii.redact(question)
        if redaction.found:
            guardrails.append("input_pii_redacted:" + ",".join(sorted(redaction.findings)))
            metrics.GUARDRAIL_EVENTS.labels("input_pii", "redacted").inc()
        safe_question = redaction.text  # never send raw PII to hosted models or persist it

        # ---- session context
        conversation = ConversationContext()
        session = None
        if session_id is not None:
            session = await self._sessions.get(session_id, principal)
            conversation = await self._sessions.build_context(session)

        # ---- cache (first turn only: follow-ups depend on history)
        use_cache = not conversation.turns and not guard.suspicious
        if use_cache:
            cached = await self._cache.get(safe_question, principal, filters)
            if cached is not None:
                result = ChatResult.model_validate(
                    {
                        **cached,
                        "cached": True,
                        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                        "usage": UsageTracker().summary().model_dump(),
                        "guardrails": guardrails,
                    }
                )
                return await self._persist(principal, session, safe_question, result, request_id)

        # ---- agent graph
        usage = UsageTracker()
        state: AgentState = {
            "question": safe_question,
            "principal": principal,
            "conversation": conversation,
            "filters": filters,
            "session_id": str(session.id) if session else None,
            "usage": usage,
            "strict": guard.suspicious,
            "contains_pii": redaction.found,
            "facts": [],
            "tool_results": [],
            "pending_actions": [],
            "attempts": 0,
            "steps": [],
        }
        with tracer.start_as_current_span("agent.graph") as span:
            try:
                out = await self._graph.ainvoke(state)
            except Exception:
                metrics.AGENT_RUNS.labels("error").inc()
                raise
            span.set_attribute("agent.intent", str(out.get("intent")))
        metrics.AGENT_RUNS.labels("ok").inc()

        final = out["final"]
        result = ChatResult(
            **{
                **final,
                "guardrails": guardrails + list(final.get("guardrails", [])),
                "usage": usage.summary(),
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "steps": [dict(s) for s in out.get("steps", [])],
            }
        )

        if (
            use_cache
            and result.intent in CACHEABLE_INTENTS
            and result.citations
            and not out.get("tool_results")
            and not result.needs_human_review
        ):
            await self._cache.set(
                safe_question,
                principal,
                filters,
                result.model_dump(
                    mode="json",
                    exclude={
                        "usage",
                        "latency_ms",
                        "session_id",
                        "message_id",
                        "cached",
                        "guardrails",
                    },
                ),
            )
        return await self._persist(principal, session, safe_question, result, request_id)

    async def _persist(
        self,
        principal: Principal,
        session: Any,
        question: str,
        result: ChatResult,
        request_id: str | None,
    ) -> ChatResult:
        if session is not None:
            await self._sessions.append(session.id, role="user", content=question)
            msg = await self._sessions.append(
                session.id,
                role="assistant",
                content=result.answer,
                citations=result.citations,
                meta={
                    "intent": result.intent,
                    "model": result.model,
                    "confidence": result.confidence,
                    "tokens": result.usage.total_tokens,
                    "cost_usd": result.usage.cost_usd,
                    "latency_ms": result.latency_ms,
                    "cached": result.cached,
                    "request_id": request_id,
                },
            )
            result.session_id = session.id
            result.message_id = msg.id

        await self._audit.record(
            action="chat.ask",
            outcome="answered" if result.citations or result.sql else "no_answer",
            user_id=principal.user_id,
            resource_type="session" if session else None,
            resource_id=str(session.id) if session else None,
            request_id=request_id,
            details={
                "intent": result.intent,
                "cited_documents": sorted({str(c["document_id"]) for c in result.citations}),
                "model": result.model,
                "confidence": result.confidence.get("label"),
                "guardrails": result.guardrails,
                "pending_actions": [a.get("action_id") for a in result.pending_actions],
                "cached": result.cached,
            },
        )
        logger.info(
            "chat.answered",
            intent=result.intent,
            confidence=result.confidence.get("label"),
            latency_ms=result.latency_ms,
            tokens=result.usage.total_tokens,
            cached=result.cached,
        )
        return result
