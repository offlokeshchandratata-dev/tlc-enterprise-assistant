"""Event envelope shared by producers and consumers.

Every event carries a unique ``event_id`` (consumer idempotency key), a
``type``, a schema ``version`` (so consumers can evolve), the ``attempt``
number (retry accounting) and the originating ``request_id`` (trace
correlation from the HTTP request into the worker's logs).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field


class EventEnvelope(BaseModel):
    event_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    type: str
    version: int = 1
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    attempt: int = 1
    request_id: str | None = None
    payload: dict[str, Any]

    def to_bytes(self) -> bytes:
        return self.model_dump_json().encode()

    @classmethod
    def from_bytes(cls, raw: bytes) -> EventEnvelope:
        return cls.model_validate_json(raw)


DOCUMENT_UPLOADED = "document.uploaded"
DOCUMENT_PROCESSED = "document.processed"
DOCUMENT_FAILED = "document.failed"
EMBEDDING_CREATED = "embedding.created"
