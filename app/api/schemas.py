"""Request/response models for the public API (validated at the edge)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.database.models import DocType
from app.database.vector_store import SearchFilters


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - OAuth2 token type, not a secret
    expires_in: int


class MeResponse(BaseModel):
    user_id: uuid.UUID
    username: str
    roles: list[str]
    departments: list[str]
    clearance_level: int


class FiltersIn(BaseModel):
    doc_types: list[DocType] | None = None
    departments: list[str] | None = Field(default=None, max_length=20)
    document_ids: list[uuid.UUID] | None = Field(default=None, max_length=50)

    def to_filters(self) -> SearchFilters:
        return SearchFilters(
            doc_types=[d.value for d in self.doc_types] if self.doc_types else None,
            departments=self.departments,
            document_ids=self.document_ids,
        )


class ChatRequest(BaseModel):
    question: str = Field(min_length=2, max_length=4000)
    session_id: uuid.UUID | None = None
    filters: FiltersIn | None = None

    @field_validator("question")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 2:
            raise ValueError("question is too short")
        return v


class MessageIn(BaseModel):
    content: str = Field(min_length=2, max_length=4000)
    filters: FiltersIn | None = None


class SessionCreate(BaseModel):
    title: str | None = Field(default=None, max_length=256)


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    role: str
    content: str
    citations: list[dict[str, Any]]
    meta: dict[str, Any]
    created_at: datetime


class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    title: str
    summary: str | None
    message_count: int
    created_at: datetime
    updated_at: datetime


class SessionDetail(SessionOut):
    messages: list[MessageOut]


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    title: str
    source: str
    doc_type: str
    department: str
    security_level: int
    filename: str
    mime_type: str
    size_bytes: int
    status: str
    error: str | None
    chunk_count: int
    created_at: datetime
    updated_at: datetime


class DocumentAccepted(BaseModel):
    id: uuid.UUID
    status: str
    processing: Literal["kafka", "background"]


class FeedbackIn(BaseModel):
    message_id: uuid.UUID
    rating: Literal[-1, 1]
    comment: str | None = Field(default=None, max_length=2000)


class FeedbackOut(BaseModel):
    id: uuid.UUID
    message_id: uuid.UUID
    rating: int


class ActionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    tool_name: str
    arguments: dict[str, Any]
    status: str
    result: dict[str, Any] | None
    user_id: uuid.UUID
    created_at: datetime
    decided_at: datetime | None


class ActionDecision(BaseModel):
    comment: str | None = Field(default=None, max_length=1000)
