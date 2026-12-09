"""FastAPI dependency providers.

Route handlers ask for what they need through these functions. Tests swap
implementations with ``app.dependency_overrides`` instead of monkey-patching.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request, Response

from app.config.settings import Settings
from app.core.container import Container
from app.core.health import HealthCheckable
from app.database.postgres import PostgresDatabase
from app.database.redis import RedisClient
from app.security.auth import CurrentPrincipal


def get_app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_postgres(request: Request) -> PostgresDatabase:
    db: PostgresDatabase = request.app.state.postgres
    return db


def get_redis(request: Request) -> RedisClient:
    redis: RedisClient = request.app.state.redis
    return redis


def get_container(request: Request) -> Container:
    container: Container = request.app.state.container
    return container


def get_readiness_checks(
    request: Request,
    postgres: Annotated[PostgresDatabase, Depends(get_postgres)],
    redis: Annotated[RedisClient, Depends(get_redis)],
) -> list[HealthCheckable]:
    checks: list[HealthCheckable] = [postgres, redis]
    container: Container | None = getattr(request.app.state, "container", None)
    if container is not None and container.producer is not None:
        checks.append(container.producer)
    return checks


SettingsDep = Annotated[Settings, Depends(get_app_settings)]
ReadinessChecksDep = Annotated[list[HealthCheckable], Depends(get_readiness_checks)]
ContainerDep = Annotated[Container, Depends(get_container)]


async def rate_limited(
    principal: CurrentPrincipal, container: ContainerDep, response: Response
) -> None:
    """Per-user limit on expensive (LLM-backed) endpoints."""
    remaining = await container.rate_limiter.check(str(principal.user_id))
    response.headers["X-RateLimit-Remaining"] = str(remaining)
