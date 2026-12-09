"""Answer cache (Redis).

Keyed by (normalised question, the user's ACL fingerprint, filters, corpus
version). Including the ACL fingerprint means two users share a cached answer
only if they can see exactly the same documents — a cache must never become a
side channel around access control. Bumping the corpus version on every
ingestion invalidates all cached answers at once, without scanning keys.

Only first-turn, document-grounded answers are cached; answers built from live
tool/SQL data or conversation history are not.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from redis.exceptions import RedisError

from app.database.redis import RedisClient
from app.database.vector_store import SearchFilters
from app.monitoring import metrics
from app.monitoring.logging import get_logger
from app.security.rbac import Principal

logger = get_logger(__name__)
_VERSION_KEY = "rag:corpus_version"


def normalise_question(q: str) -> str:
    return re.sub(r"\s+", " ", q.strip().lower()).rstrip("?!. ")


class AnswerCache:
    def __init__(self, redis: RedisClient, ttl_s: int) -> None:
        self._redis = redis
        self._ttl = ttl_s

    async def _key(self, question: str, principal: Principal, filters: SearchFilters | None) -> str:
        version = await self._redis.client.get(_VERSION_KEY) or "0"
        raw = "|".join(
            [
                normalise_question(question),
                principal.acl_fingerprint(),
                filters.cache_key() if filters else "",
                str(version),
            ]
        )
        return "rag:answer:" + hashlib.sha256(raw.encode()).hexdigest()

    async def get(
        self, question: str, principal: Principal, filters: SearchFilters | None
    ) -> dict[str, Any] | None:
        if self._ttl <= 0:
            return None
        try:
            raw = await self._redis.client.get(await self._key(question, principal, filters))
        except (RedisError, OSError):
            return None
        metrics.ANSWER_CACHE.labels("hit" if raw else "miss").inc()
        return json.loads(raw) if raw else None

    async def set(
        self,
        question: str,
        principal: Principal,
        filters: SearchFilters | None,
        value: dict[str, Any],
    ) -> None:
        if self._ttl <= 0:
            return
        try:
            key = await self._key(question, principal, filters)
            await self._redis.client.set(key, json.dumps(value, default=str), ex=self._ttl)
        except (RedisError, OSError) as exc:
            logger.warning("cache.set_failed", error=str(exc)[:200])

    async def bump_corpus_version(self) -> None:
        try:
            await self._redis.client.incr(_VERSION_KEY)
        except (RedisError, OSError) as exc:
            logger.warning("cache.invalidate_failed", error=str(exc)[:200])
