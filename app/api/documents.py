"""Document upload and management (Phase 2 + Phase 7).

Upload is validated synchronously, stored, and returns ``202 Accepted``;
parsing/chunking/embedding happens asynchronously — via Kafka when enabled
(durable, retried, horizontally scalable workers), otherwise as an
in-process background task (local development).
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Request, UploadFile, status
from sqlalchemy import select

from app.api.deps import ContainerDep
from app.api.schemas import DocumentAccepted, DocumentOut
from app.core.container import Container
from app.core.exceptions import NotFoundError
from app.database.models import Document, DocumentStatus, Role
from app.ingestion.pipeline import UploadRequest
from app.messaging.events import DOCUMENT_UPLOADED, EventEnvelope
from app.security.auth import CurrentPrincipal, require_role
from app.security.rbac import Principal

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])


async def _process_in_background(container: Container, document_id: uuid.UUID) -> None:
    result = await container.pipeline.process(document_id)
    if result.status == DocumentStatus.READY.value:
        await container.cache.bump_corpus_version()


async def _dispatch(
    container: Container,
    document_id: uuid.UUID,
    background: BackgroundTasks,
    request_id: str | None,
) -> str:
    if container.producer is not None:
        await container.producer.publish(
            container.settings.kafka.topic_document_uploaded,
            EventEnvelope(
                type=DOCUMENT_UPLOADED,
                request_id=request_id,
                payload={"document_id": str(document_id)},
            ),
            key=str(document_id),
        )
        return "kafka"
    background.add_task(_process_in_background, container, document_id)
    return "background"


@router.post("", response_model=DocumentAccepted, status_code=status.HTTP_202_ACCEPTED)
async def upload_document(
    request: Request,
    container: ContainerDep,
    background: BackgroundTasks,
    principal: Annotated[Principal, Depends(require_role(Role.EDITOR))],
    file: Annotated[UploadFile, File(description="PDF, TXT, Markdown or DOCX")],
    department: Annotated[str, Form(max_length=64)],
    security_level: Annotated[int, Form(ge=0, le=3)],
    doc_type: Annotated[str, Form(max_length=32)],
    title: Annotated[str | None, Form(max_length=512)] = None,
    source: Annotated[str | None, Form(max_length=1024)] = None,
) -> DocumentAccepted:
    max_bytes = container.settings.rag.max_upload_mb * 1024 * 1024
    data = await file.read(max_bytes + 1)  # never read more than the limit into memory
    doc = await container.pipeline.register_upload(
        UploadRequest(
            filename=file.filename or "upload.txt",
            data=data,
            department=department,
            security_level=security_level,
            doc_type=doc_type,
            title=title,
            source=source,
        ),
        principal,
    )
    request_id = getattr(request.state, "request_id", None)
    mode = await _dispatch(container, doc.id, background, request_id)
    await container.audit.record(
        action="document.upload",
        outcome="accepted",
        user_id=principal.user_id,
        resource_type="document",
        resource_id=str(doc.id),
        request_id=request_id,
        details={"department": department, "security_level": security_level, "mode": mode},
    )
    return DocumentAccepted(id=doc.id, status=doc.status, processing=mode)


async def _get_visible(container: Container, document_id: uuid.UUID, p: Principal) -> Document:
    async with container.db.session() as s:
        doc = await s.get(Document, document_id)
    # 404 (not 403) for documents the user may not see: don't confirm existence.
    if doc is None or not p.can_access(doc.department, doc.security_level):
        raise NotFoundError("Document not found")
    return doc


@router.get("/{document_id}", response_model=DocumentOut)
async def get_document(
    document_id: uuid.UUID, principal: CurrentPrincipal, container: ContainerDep
) -> DocumentOut:
    return DocumentOut.model_validate(await _get_visible(container, document_id, principal))


@router.get("", response_model=list[DocumentOut])
async def list_documents(
    principal: CurrentPrincipal, container: ContainerDep, limit: int = 50
) -> list[DocumentOut]:
    async with container.db.session() as s:
        docs = await s.scalars(select(Document).order_by(Document.created_at.desc()).limit(500))
        visible = [d for d in docs if principal.can_access(d.department, d.security_level)]
    return [DocumentOut.model_validate(d) for d in visible[: max(1, min(limit, 200))]]


@router.post(
    "/{document_id}/reprocess",
    response_model=DocumentAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reprocess_document(
    document_id: uuid.UUID,
    request: Request,
    container: ContainerDep,
    background: BackgroundTasks,
    principal: Annotated[Principal, Depends(require_role(Role.ADMIN))],
) -> DocumentAccepted:
    doc = await _get_visible(container, document_id, principal)
    mode = await _dispatch(
        container, doc.id, background, getattr(request.state, "request_id", None)
    )
    return DocumentAccepted(id=doc.id, status=doc.status, processing=mode)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: uuid.UUID,
    request: Request,
    container: ContainerDep,
    principal: Annotated[Principal, Depends(require_role(Role.ADMIN))],
) -> None:
    doc = await _get_visible(container, document_id, principal)
    async with container.db.session() as s:
        row = await s.get(Document, doc.id)
        if row is not None:
            await s.delete(row)  # chunks cascade
    await container.cache.bump_corpus_version()
    await container.audit.record(
        action="document.delete",
        outcome="success",
        user_id=principal.user_id,
        resource_type="document",
        resource_id=str(document_id),
        request_id=getattr(request.state, "request_id", None),
    )
