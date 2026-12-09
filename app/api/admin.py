"""Admin endpoints: audit log and LLM provider health."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy import select

from app.api.deps import ContainerDep
from app.database.models import AuditLog, Role
from app.security.auth import require_role
from app.security.rbac import Principal

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])
AdminDep = Annotated[Principal, Depends(require_role(Role.ADMIN))]


@router.get("/audit")
async def audit_log(
    _: AdminDep, container: ContainerDep, limit: int = 50, action: str | None = None
) -> list[dict[str, Any]]:
    stmt = select(AuditLog).order_by(AuditLog.ts.desc()).limit(max(1, min(limit, 500)))
    if action:
        stmt = stmt.where(AuditLog.action == action)
    async with container.db.session() as s:
        rows = await s.scalars(stmt)
        return [
            {
                "ts": r.ts.isoformat(),
                "user_id": str(r.user_id) if r.user_id else None,
                "action": r.action,
                "outcome": r.outcome,
                "resource_type": r.resource_type,
                "resource_id": r.resource_id,
                "request_id": r.request_id,
                "details": r.details,
            }
            for r in rows
        ]


@router.get("/llm/providers")
async def llm_providers(_: AdminDep, container: ContainerDep) -> dict[str, Any]:
    gw = container.gateway
    return {
        "configured": gw.configured_providers(),
        "circuits": {name: gw.breaker(name).state.value for name in gw.configured_providers()},
    }
