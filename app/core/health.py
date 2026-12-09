"""Dependency health-check primitives.

Anything that can be probed (Postgres, Redis, later Kafka and LLM providers)
implements the tiny ``HealthCheckable`` protocol. Readiness runs all checks
concurrently, each bounded by a timeout, so one hung dependency can never
make the probe itself hang.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import BaseModel

from app.monitoring.logging import get_logger

logger = get_logger(__name__)


@runtime_checkable
class HealthCheckable(Protocol):
    @property
    def name(self) -> str: ...

    async def ping(self) -> None:
        """Return normally if healthy; raise on any problem."""
        ...


class ComponentStatus(StrEnum):
    UP = "up"
    DOWN = "down"


class ComponentHealth(BaseModel):
    name: str
    status: ComponentStatus
    latency_ms: float
    error: str | None = None


async def _probe(check: HealthCheckable, timeout_s: float) -> ComponentHealth:
    started = time.perf_counter()
    try:
        await asyncio.wait_for(check.ping(), timeout=timeout_s)
        status, error = ComponentStatus.UP, None
    except TimeoutError:
        status, error = ComponentStatus.DOWN, f"timeout after {timeout_s}s"
    except Exception as exc:  # noqa: BLE001 - any failure means "down"
        # Expose only the exception type; full detail goes to logs, not clients.
        status, error = ComponentStatus.DOWN, type(exc).__name__
        logger.warning("health.check_failed", component=check.name, error=repr(exc))
    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    return ComponentHealth(name=check.name, status=status, latency_ms=latency_ms, error=error)


async def run_health_checks(
    checks: Sequence[HealthCheckable], timeout_s: float
) -> list[ComponentHealth]:
    return list(await asyncio.gather(*(_probe(c, timeout_s) for c in checks)))
