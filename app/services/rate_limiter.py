"""Per-user rate limiting in Redis (shared across all API replicas).

Sliding-window approximation with two fixed windows: the previous minute's
count is weighted by how much of it still overlaps the sliding window. This
avoids the burst-at-the-boundary problem of a plain fixed window while using
only two counters per user (O(1) memory, one round trip via a pipeline).

LLM calls are expensive, so protecting them per user matters more than
classic per-IP limits. If Redis is unavailable the limiter fails open: rate
limiting is a cost/abuse control, not a security boundary.
"""

from __future__ import annotations

import time

from redis.exceptions import RedisError

from app.core.exceptions import AppError
from app.database.redis import RedisClient
from app.monitoring import metrics
from app.monitoring.logging import get_logger

logger = get_logger(__name__)


class RateLimitExceededError(AppError):
    status_code = 429
    code = "rate_limited"


class RateLimiter:
    def __init__(self, redis: RedisClient, *, limit_per_minute: int) -> None:
        self._redis = redis
        self._limit = limit_per_minute

    async def check(self, subject: str, *, now: float | None = None) -> int:
        """Count this request; raise if over the limit. Returns remaining."""
        now = now if now is not None else time.time()
        window = int(now // 60)
        elapsed_fraction = (now % 60) / 60
        cur_key, prev_key = f"rl:{subject}:{window}", f"rl:{subject}:{window - 1}"
        try:
            pipe = self._redis.client.pipeline(transaction=False)
            pipe.incr(cur_key)
            pipe.expire(cur_key, 120)
            pipe.get(prev_key)
            current, _, previous = await pipe.execute()
        except (RedisError, OSError) as exc:
            logger.warning("ratelimit.redis_unavailable", error=str(exc)[:200])
            return self._limit
        estimated = int(previous or 0) * (1 - elapsed_fraction) + int(current)
        if estimated > self._limit:
            metrics.RATE_LIMITED.inc()
            raise RateLimitExceededError(
                f"Rate limit of {self._limit} requests/minute exceeded",
                details={"retry_after_s": int(60 - now % 60) + 1},
            )
        return max(0, int(self._limit - estimated))
