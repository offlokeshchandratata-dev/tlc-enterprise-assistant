"""Async Redis client wrapper (session state, caching, later rate limiting)."""

from __future__ import annotations

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import ExponentialBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.config.settings import RedisSettings
from app.monitoring.logging import get_logger

logger = get_logger(__name__)


class RedisClient:
    name = "redis"

    def __init__(self, settings: RedisSettings) -> None:
        self._settings = settings
        self._client: Redis | None = None

    async def connect(self) -> None:
        if self._client is not None:
            return
        s = self._settings
        self._client = Redis(
            host=s.host,
            port=s.port,
            db=s.db,
            password=s.password.get_secret_value() if s.password else None,
            ssl=s.ssl,
            max_connections=s.max_connections,
            socket_timeout=s.socket_timeout_s,
            socket_connect_timeout=s.connect_timeout_s,
            health_check_interval=s.health_check_interval_s,
            decode_responses=True,
            # Transient network blips are retried with jittered backoff;
            # anything else surfaces immediately.
            retry=Retry(ExponentialBackoff(cap=1.0, base=0.05), retries=3),
            retry_on_error=[RedisConnectionError, RedisTimeoutError],
        )
        logger.info("redis.client_created", host=s.host, port=s.port, db=s.db)

    async def disconnect(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            logger.info("redis.client_closed")
        self._client = None

    @property
    def client(self) -> Redis:
        if self._client is None:
            raise RuntimeError("RedisClient.connect() has not been called")
        return self._client

    @property
    def default_ttl_s(self) -> int:
        return self._settings.default_ttl_s

    async def ping(self) -> None:
        if not await self.client.ping():
            raise RedisConnectionError("PING did not return PONG")
