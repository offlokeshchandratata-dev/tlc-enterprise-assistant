"""Audit logging to a dedicated, append-only table.

Records who did what, to which resource, with what outcome — logins,
questions (with intent and the documents cited, never the full answer),
uploads, approvals, denials and guardrail blocks. Writes are best-effort so an
audit-store hiccup does not take down chat, but failures are logged loudly
(in regulated environments you would fail closed or buffer to Kafka).
"""

from __future__ import annotations

import uuid
from typing import Any

from app.database.models import AuditLog
from app.database.postgres import PostgresDatabase
from app.monitoring.logging import get_logger

logger = get_logger(__name__)


class AuditService:
    def __init__(self, db: PostgresDatabase) -> None:
        self._db = db

    async def record(
        self,
        *,
        action: str,
        outcome: str,
        user_id: uuid.UUID | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        request_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        try:
            async with self._db.session() as s:
                s.add(
                    AuditLog(
                        user_id=user_id,
                        action=action,
                        outcome=outcome,
                        resource_type=resource_type,
                        resource_id=resource_id,
                        request_id=request_id,
                        details=details or {},
                    )
                )
        except Exception as exc:  # noqa: BLE001 - never break the request on audit failure
            logger.error("audit.write_failed", action=action, error=str(exc)[:300])
