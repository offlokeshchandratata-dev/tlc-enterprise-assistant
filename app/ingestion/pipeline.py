"""Ingestion pipeline:

    upload → validate → dedupe (content hash) → store raw → [async] →
    parse → clean → metadata → chunk → embed (batched) → store vectors → ready

``register_upload`` runs in the request (fast, synchronous validation).
``process`` runs out of band: in a Kafka worker in production, or as a FastAPI
background task when Kafka is disabled. ``process`` is idempotent: re-running
it for the same document replaces its chunks, so a redelivered event is safe.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, select

from app.config.settings import RAGSettings
from app.core.exceptions import AppError
from app.database.models import (
    ALL_DEPARTMENTS,
    DocType,
    Document,
    DocumentChunk,
    DocumentStatus,
    SecurityLevel,
)
from app.database.postgres import PostgresDatabase
from app.ingestion.chunking.chunker import RecursiveChunker
from app.ingestion.embeddings.embedder import Embedder
from app.ingestion.loaders import (
    SUPPORTED_EXTENSIONS,
    UnsupportedDocumentError,
    guess_mime,
    load_document,
    sniff_matches_extension,
)
from app.ingestion.parsers.cleaner import clean_blocks
from app.ingestion.parsers.metadata import extract_metadata, infer_title
from app.monitoring import metrics
from app.monitoring.logging import get_logger
from app.security.rbac import Principal

logger = get_logger(__name__)


class UploadRejectedError(AppError):
    status_code = 400
    code = "upload_rejected"


class DuplicateDocumentError(AppError):
    status_code = 409
    code = "duplicate_document"


@dataclass(frozen=True)
class UploadRequest:
    filename: str
    data: bytes
    department: str
    security_level: int
    doc_type: str
    title: str | None = None
    source: str | None = None


@dataclass(frozen=True)
class IngestionResult:
    document_id: uuid.UUID
    status: str
    chunk_count: int
    error: str | None = None


class IngestionPipeline:
    def __init__(self, db: PostgresDatabase, embedder: Embedder, settings: RAGSettings) -> None:
        self._db = db
        self._embedder = embedder
        self._settings = settings
        self._chunker = RecursiveChunker(
            chunk_size=settings.chunk_size_tokens, overlap=settings.chunk_overlap_tokens
        )

    # ------------------------------------------------------------ upload (sync path)

    def validate(self, req: UploadRequest, uploader: Principal) -> None:
        max_bytes = self._settings.max_upload_mb * 1024 * 1024
        if not req.data:
            raise UploadRejectedError("Empty file")
        if len(req.data) > max_bytes:
            raise UploadRejectedError(f"File exceeds {self._settings.max_upload_mb} MB limit")
        ext = "." + req.filename.rsplit(".", 1)[-1].lower() if "." in req.filename else ""
        if ext not in SUPPORTED_EXTENSIONS:
            raise UnsupportedDocumentError(f"Unsupported file type '{ext or 'none'}'")
        if not sniff_matches_extension(req.filename, req.data):
            raise UploadRejectedError("File content does not match its extension")
        if req.doc_type not in DocType._value2member_map_:
            raise UploadRejectedError(
                f"doc_type must be one of {sorted(DocType._value2member_map_)}"
            )
        if req.security_level not in SecurityLevel._value2member_map_:
            raise UploadRejectedError("security_level must be 0..3")
        # You cannot publish a document you would not be allowed to read,
        # nor into a department you do not belong to (prevents data planting).
        if not uploader.can_access(req.department, req.security_level):
            raise UploadRejectedError(
                "You may only upload to your own departments at or below your clearance"
            )
        if req.department != ALL_DEPARTMENTS and not req.department.replace("-", "").isalnum():
            raise UploadRejectedError("Invalid department name")

    async def register_upload(self, req: UploadRequest, uploader: Principal) -> Document:
        self.validate(req, uploader)
        content_hash = hashlib.sha256(req.data).hexdigest()
        async with self._db.session() as session:
            existing = await session.scalar(
                select(Document).where(Document.content_hash == content_hash)
            )
            if existing is not None:
                raise DuplicateDocumentError(
                    "An identical document already exists",
                    details={"document_id": str(existing.id), "status": existing.status},
                )
            doc = Document(
                id=uuid.uuid4(),
                title=(req.title or req.filename)[:512],
                source=req.source or f"upload://{req.filename}",
                doc_type=req.doc_type,
                department=req.department,
                security_level=req.security_level,
                filename=req.filename,
                mime_type=guess_mime(req.filename),
                content_hash=content_hash,
                size_bytes=len(req.data),
                raw_content=req.data,
                status=DocumentStatus.PENDING.value,
                uploaded_by=uploader.user_id,
                extra={"title_explicit": bool(req.title)},
            )
            session.add(doc)
        logger.info(
            "ingestion.registered",
            document_id=str(doc.id),
            filename=req.filename,
            size_bytes=len(req.data),
            department=req.department,
            security_level=req.security_level,
        )
        return doc

    # ------------------------------------------------------------ processing (async path)

    async def process(self, document_id: uuid.UUID) -> IngestionResult:
        async with self._db.session() as session:
            doc = await session.get(Document, document_id, with_for_update=True)
            if doc is None:
                raise AppError(f"document {document_id} not found")
            await session.refresh(doc, attribute_names=["raw_content"])
            if doc.raw_content is None:
                raise AppError(f"document {document_id} has no stored content")
            data, filename = doc.raw_content, doc.filename
            title_explicit = bool(doc.extra.get("title_explicit"))
            explicit_title = doc.title if title_explicit else None
            doc.status = DocumentStatus.PROCESSING.value
            doc.error = None
            meta = {
                "department": doc.department,
                "security_level": doc.security_level,
                "doc_type": doc.doc_type,
            }

        try:
            parsed = load_document(filename, data)
            parsed.blocks = clean_blocks(parsed.blocks)
            if not parsed.blocks:
                raise AppError("Document contains no text after cleaning")
            title = infer_title(parsed, filename, explicit_title)
            extracted: dict[str, Any] = extract_metadata(parsed)
            chunks = self._chunker.chunk(parsed.blocks)
            embed_inputs = ["\n".join(p for p in (title, c.section, c.text) if p) for c in chunks]
            vectors = await self._embedder.embed_documents(embed_inputs)
        except Exception as exc:  # noqa: BLE001 - any parse/embed failure marks the doc failed
            await self._mark_failed(document_id, exc)
            metrics.DOCUMENTS_INGESTED.labels("failed").inc()
            return IngestionResult(document_id, DocumentStatus.FAILED.value, 0, str(exc)[:500])

        async with self._db.session() as session:
            # Idempotent replace: safe under Kafka redelivery / manual reprocess.
            await session.execute(
                delete(DocumentChunk).where(DocumentChunk.document_id == document_id)
            )
            session.add_all(
                DocumentChunk(
                    document_id=document_id,
                    chunk_index=c.index,
                    content=c.text,
                    token_count=c.token_count,
                    section=c.section[:512] if c.section else None,
                    page=c.page,
                    embedding=vec,
                    department=meta["department"],
                    security_level=meta["security_level"],
                    doc_type=meta["doc_type"],
                )
                for c, vec in zip(chunks, vectors, strict=True)
            )
            doc = await session.get(Document, document_id)
            assert doc is not None
            doc.title = title
            doc.status = DocumentStatus.READY.value
            doc.chunk_count = len(chunks)
            doc.extra = {**doc.extra, **extracted, "embedder": self._embedder.name}

        metrics.DOCUMENTS_INGESTED.labels("ready").inc()
        metrics.CHUNKS_CREATED.inc(len(chunks))
        logger.info(
            "ingestion.completed",
            document_id=str(document_id),
            chunks=len(chunks),
            embedder=self._embedder.name,
        )
        return IngestionResult(document_id, DocumentStatus.READY.value, len(chunks))

    async def _mark_failed(self, document_id: uuid.UUID, exc: Exception) -> None:
        logger.warning("ingestion.failed", document_id=str(document_id), error=str(exc)[:500])
        async with self._db.session() as session:
            doc = await session.get(Document, document_id)
            if doc is not None:
                doc.status = DocumentStatus.FAILED.value
                doc.error = str(exc)[:2000]
