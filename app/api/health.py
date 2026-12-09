"""Liveness (/health) and readiness (/ready) probes.

* /health answers "is the process alive?" — it never touches dependencies,
  so a database outage does not make Kubernetes restart healthy pods.
* /ready answers "can this pod serve traffic?" — it probes every dependency
  and returns 503 if any is down, so the pod is removed from the Service.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Response, status
from pydantic import BaseModel

from app import __version__
from app.api.deps import ReadinessChecksDep, SettingsDep
from app.core.health import ComponentHealth, ComponentStatus, run_health_checks

router = APIRouter(tags=["health"])


class LivenessResponse(BaseModel):
    status: str
    service: str
    version: str
    environment: str
    timestamp: datetime


class ReadinessResponse(BaseModel):
    status: str
    checks: list[ComponentHealth]


@router.get("/health", response_model=LivenessResponse)
async def health(settings: SettingsDep) -> LivenessResponse:
    return LivenessResponse(
        status="ok",
        service=settings.app_name,
        version=__version__,
        environment=settings.environment.value,
        timestamp=datetime.now(UTC),
    )


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadinessResponse}},
)
async def ready(
    response: Response, settings: SettingsDep, checks: ReadinessChecksDep
) -> ReadinessResponse:
    results = await run_health_checks(checks, timeout_s=settings.readiness_timeout_s)
    all_up = all(r.status is ComponentStatus.UP for r in results)
    if not all_up:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(status="ready" if all_up else "not_ready", checks=results)
