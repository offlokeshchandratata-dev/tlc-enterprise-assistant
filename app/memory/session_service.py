"""Conversation sessions and context engineering.

Two-tier memory:
* **Redis (short-term)** — the last N turns per session as a capped list with a
  TTL. Every chat turn reads it, so it must be fast.
* **PostgreSQL (long-term)** — every message, citations and metadata, forever
  (audit, analytics, evaluation datasets). Redis is rebuilt from it on a miss.

Context window management for each turn:
  [system prompt] + [rolling summary of old turns] + [recent turns that fit
  the history budget] + [retrieved sources within the context budget]
When a session grows past ``summarize_after_messages``, older turns (outside
the recent window) are folded into a rolling summary by a model call that
runs *after* the response is sent, so it never adds user-facing latency.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import func, select

from app.config.settings import RAGSettings
from app.core.exceptions import NotFoundError
from app.core.text import estimate_tokens
from app.database.models import ChatSession, Message
from app.database.postgres import PostgresDatabase
from app.database.redis import RedisClient
from app.llm.llm_provider import LLMRequest, LLMTask, LLMUnavailableError
from app.llm.model_router import LLMGateway
from app.monitoring.logging import get_logger
from app.prompts.summarization_prompt import build_conversation_summary_messages
from app.security.rbac import Principal

logger = get_logger(__name__)

_RECENT_KEY = "session:{}:recent"
_SESSION_TTL_S = 24 * 3600


@dataclass
class ConversationContext:
    summary: str | None = None
    turns: list[tuple[str, str]] = field(default_factory=list)  # (role, content), oldest first

    @property
    def user_questions(self) -> list[str]:
        return [c for r, c in self.turns if r == "user"]


class SessionService:
    def __init__(
        self,
        db: PostgresDatabase,
        redis: RedisClient,
        gateway: LLMGateway,
        settings: RAGSettings,
    ) -> None:
        self._db = db
        self._redis = redis
        self._gateway = gateway
        self._s = settings

    # ------------------------------------------------------------------ CRUD

    async def create(self, principal: Principal, title: str | None = None) -> ChatSession:
        session = ChatSession(
            id=uuid.uuid4(), user_id=principal.user_id, title=(title or "New conversation")[:256]
        )
        async with self._db.session() as s:
            s.add(session)
        return session

    async def get(self, session_id: uuid.UUID, principal: Principal) -> ChatSession:
        async with self._db.session() as s:
            session = await s.get(ChatSession, session_id)
        # Same 404 for "missing" and "someone else's": never confirm existence.
        if (
            session is None
            or session.deleted_at is not None
            or session.user_id != principal.user_id
        ):
            raise NotFoundError("Session not found")
        return session

    async def list_sessions(self, principal: Principal, *, limit: int = 20) -> list[ChatSession]:
        async with self._db.session() as s:
            rows = await s.scalars(
                select(ChatSession)
                .where(ChatSession.user_id == principal.user_id, ChatSession.deleted_at.is_(None))
                .order_by(ChatSession.updated_at.desc())
                .limit(limit)
            )
            return list(rows)

    async def delete(self, session_id: uuid.UUID, principal: Principal) -> None:
        session = await self.get(session_id, principal)
        async with self._db.session() as s:
            row = await s.get(ChatSession, session.id)
            assert row is not None
            row.deleted_at = datetime.now(UTC)
        await self._redis_call("delete", _RECENT_KEY.format(session_id))

    async def messages(self, session_id: uuid.UUID, *, limit: int = 100) -> list[Message]:
        async with self._db.session() as s:
            rows = await s.scalars(
                select(Message)
                .where(Message.session_id == session_id)
                .order_by(Message.created_at.desc(), Message.id)
                .limit(limit)
            )
            return list(reversed(list(rows)))

    # ------------------------------------------------------------------ writes

    async def append(
        self,
        session_id: uuid.UUID,
        *,
        role: str,
        content: str,
        citations: list[dict[str, Any]] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> Message:
        msg = Message(
            id=uuid.uuid4(),
            session_id=session_id,
            role=role,
            content=content,
            citations=citations or [],
            meta=meta or {},
            token_count=estimate_tokens(content),
        )
        async with self._db.session() as s:
            s.add(msg)
            session = await s.get(ChatSession, session_id, with_for_update=True)
            assert session is not None
            session.message_count += 1
            if (
                role == "user"
                and session.message_count == 1
                and session.title == "New conversation"
            ):
                session.title = content[:80]
        key = _RECENT_KEY.format(session_id)
        payload = json.dumps({"role": role, "content": content})
        await self._redis_call("rpush", key, payload)
        await self._redis_call("ltrim", key, -self._s.history_window_messages, -1)
        await self._redis_call("expire", key, _SESSION_TTL_S)
        return msg

    # ------------------------------------------------------------------ context

    async def recent_turns(self, session: ChatSession) -> list[tuple[str, str]]:
        key = _RECENT_KEY.format(session.id)
        raw = await self._redis_call("lrange", key, 0, -1)
        if raw:
            return [(t["role"], t["content"]) for t in map(json.loads, raw)]
        if session.message_count == 0:
            return []
        # Cache miss (expired / Redis restarted): rebuild from Postgres.
        msgs = await self.messages(session.id, limit=self._s.history_window_messages)
        turns = [(m.role, m.content) for m in msgs]
        if turns:
            await self._redis_call(
                "rpush", key, *[json.dumps({"role": r, "content": c}) for r, c in turns]
            )
            await self._redis_call("expire", key, _SESSION_TTL_S)
        return turns

    async def build_context(self, session: ChatSession) -> ConversationContext:
        """Newest turns first until the history token budget is spent."""
        turns = await self.recent_turns(session)
        kept: list[tuple[str, str]] = []
        budget = self._s.history_token_budget - estimate_tokens(session.summary or "")
        for role, content in reversed(turns):
            cost = estimate_tokens(content) + 4
            if cost > budget:
                break
            kept.insert(0, (role, content))
            budget -= cost
        return ConversationContext(summary=session.summary, turns=kept)

    async def maybe_summarize(self, session_id: uuid.UUID) -> bool:
        """Fold turns older than the recent window into the rolling summary."""
        async with self._db.session() as s:
            session = await s.get(ChatSession, session_id)
            if session is None:
                return False
            unsummarized = session.message_count - session.summarized_message_count
            if unsummarized < self._s.summarize_after_messages:
                return False
            upto = session.message_count - self._s.history_window_messages
            if upto <= session.summarized_message_count:
                return False
            rows = await s.scalars(
                select(Message)
                .where(Message.session_id == session_id)
                .order_by(Message.created_at, Message.id)
                .offset(session.summarized_message_count)
                .limit(upto - session.summarized_message_count)
            )
            turns = [(m.role, m.content) for m in rows]
            previous = session.summary

        try:
            resp = await self._gateway.complete(
                LLMRequest(
                    task=LLMTask.SUMMARIZE,
                    messages=build_conversation_summary_messages(
                        previous_summary=previous, turns=turns
                    ),
                    max_tokens=220,
                    hints={
                        "texts": ([previous] if previous else [])
                        + [c for r, c in turns if r == "user"],
                        "sentences_per_text": 1,
                    },
                )
            )
        except LLMUnavailableError:
            logger.warning("session.summarize_failed", session_id=str(session_id))
            return False

        async with self._db.session() as s:
            row = await s.get(ChatSession, session_id, with_for_update=True)
            if row is None:
                return False
            row.summary = resp.text[:4000]
            row.summarized_message_count = upto
        logger.info("session.summarized", session_id=str(session_id), upto=upto)
        return True

    async def count_messages(self, session_id: uuid.UUID) -> int:
        async with self._db.session() as s:
            return int(
                await s.scalar(
                    select(func.count())
                    .select_from(Message)
                    .where(Message.session_id == session_id)
                )
                or 0
            )

    async def _redis_call(self, method: str, *args: Any) -> Any:
        """Redis is an accelerator here, not a source of truth: on failure,
        log and fall back to Postgres instead of failing the chat."""
        try:
            return await getattr(self._redis.client, method)(*args)
        except (RedisError, OSError) as exc:
            logger.warning("session.redis_unavailable", op=method, error=str(exc)[:200])
            return None
