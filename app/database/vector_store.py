"""pgvector-backed chunk store: semantic (ANN) and keyword (full-text) search.

Both searches apply the caller's ACL and metadata filters in the WHERE clause,
so the database never returns rows the user may not see. Only the columns
needed downstream are selected (never the 384-float embedding).
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field

from sqlalchemy import ColumnElement, Select, func, select, text

from app.core.text import STOPWORDS, tokenize
from app.database.models import Document, DocumentChunk, DocumentStatus
from app.database.postgres import PostgresDatabase
from app.security.rbac import Principal, chunk_acl_clause


@dataclass
class SearchFilters:
    doc_types: list[str] | None = None
    departments: list[str] | None = None
    document_ids: list[uuid.UUID] | None = None

    def cache_key(self) -> str:
        return "|".join(
            ",".join(sorted(str(v) for v in (vals or [])))
            for vals in (self.doc_types, self.departments, self.document_ids)
        )


@dataclass
class RetrievedChunk:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    source: str
    doc_type: str
    department: str
    security_level: int
    section: str | None
    page: int | None
    content: str
    vector_score: float | None = None  # cosine similarity (1 - distance)
    keyword_score: float | None = None  # ts_rank_cd
    fused_score: float = 0.0
    rerank_score: float = 0.0
    signals: dict[str, float] = field(default_factory=dict)


_COLUMNS = (
    DocumentChunk.id,
    DocumentChunk.document_id,
    Document.title,
    Document.source,
    DocumentChunk.doc_type,
    DocumentChunk.department,
    DocumentChunk.security_level,
    DocumentChunk.section,
    DocumentChunk.page,
    DocumentChunk.content,
)

_TSQUERY_TOKEN = re.compile(r"^[a-z0-9]+$")


def build_or_tsquery(query: str) -> str | None:
    """OR-of-terms tsquery. ``websearch_to_tsquery`` ANDs every word, which
    returns nothing for natural-language questions; OR + ts_rank_cd ranks
    chunks matching more (and rarer, closer) terms higher instead."""
    terms: list[str] = []
    for tok in tokenize(query):
        for part in re.split(r"[^a-z0-9]+", tok):
            if (
                (len(part) > 1 or part.isdigit())
                and part not in STOPWORDS
                and _TSQUERY_TOKEN.match(part)
                and part not in terms
            ):
                terms.append(part)
    return " | ".join(terms[:32]) or None


class PgVectorStore:
    def __init__(self, db: PostgresDatabase, *, ef_search: int = 100) -> None:
        self._db = db
        self._ef_search = ef_search

    @staticmethod
    def _filters(principal: Principal, filters: SearchFilters | None) -> list[ColumnElement[bool]]:
        clauses: list[ColumnElement[bool]] = [
            chunk_acl_clause(principal),
            Document.status == DocumentStatus.READY.value,
        ]
        if filters:
            if filters.doc_types:
                clauses.append(DocumentChunk.doc_type.in_(filters.doc_types))
            if filters.departments:
                clauses.append(DocumentChunk.department.in_(filters.departments))
            if filters.document_ids:
                clauses.append(DocumentChunk.document_id.in_(filters.document_ids))
        return clauses

    def _base(self, *extra: object) -> Select[tuple[object, ...]]:
        return select(*_COLUMNS, *extra).join(  # type: ignore[call-overload,no-any-return]
            Document, Document.id == DocumentChunk.document_id
        )

    async def vector_search(
        self,
        embedding: list[float],
        principal: Principal,
        filters: SearchFilters | None,
        k: int,
    ) -> list[RetrievedChunk]:
        distance = DocumentChunk.embedding.cosine_distance(embedding).label("distance")
        stmt = (
            self._base(distance)
            .where(*self._filters(principal, filters))
            .order_by(distance)
            .limit(k)
        )
        async with self._db.session() as session:
            # Higher ef_search = better HNSW recall at some latency cost; with
            # selective ACL filters, a low value can return fewer than k rows.
            await session.execute(text(f"SET LOCAL hnsw.ef_search = {int(self._ef_search)}"))
            rows = (await session.execute(stmt)).all()
        return [self._row(r, vector_score=1.0 - float(r.distance)) for r in rows]

    async def keyword_search(
        self, query: str, principal: Principal, filters: SearchFilters | None, k: int
    ) -> list[RetrievedChunk]:
        tsq_text = build_or_tsquery(query)
        if tsq_text is None:
            return []
        tsq = func.to_tsquery("english", tsq_text)
        rank = func.ts_rank_cd(DocumentChunk.search_vector, tsq, 32).label("rank")
        stmt = (
            self._base(rank)
            .where(DocumentChunk.search_vector.op("@@")(tsq), *self._filters(principal, filters))
            .order_by(rank.desc())
            .limit(k)
        )
        async with self._db.session() as session:
            rows = (await session.execute(stmt)).all()
        return [self._row(r, keyword_score=float(r.rank)) for r in rows]

    @staticmethod
    def _row(
        r: object, *, vector_score: float | None = None, keyword_score: float | None = None
    ) -> RetrievedChunk:
        return RetrievedChunk(
            chunk_id=r.id,  # type: ignore[attr-defined]
            document_id=r.document_id,  # type: ignore[attr-defined]
            document_title=r.title,  # type: ignore[attr-defined]
            source=r.source,  # type: ignore[attr-defined]
            doc_type=r.doc_type,  # type: ignore[attr-defined]
            department=r.department,  # type: ignore[attr-defined]
            security_level=r.security_level,  # type: ignore[attr-defined]
            section=r.section,  # type: ignore[attr-defined]
            page=r.page,  # type: ignore[attr-defined]
            content=r.content,  # type: ignore[attr-defined]
            vector_score=vector_score,
            keyword_score=keyword_score,
        )
