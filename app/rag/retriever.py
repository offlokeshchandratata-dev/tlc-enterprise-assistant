"""Hybrid retrieval: dense (pgvector) + sparse (Postgres full-text), fused
with Reciprocal Rank Fusion.

Why hybrid: embeddings capture paraphrase ("can't sign in" ≈ "login fails")
but are weak on exact tokens such as error codes (``AUTH-503``), ids
(``INC-2291``) and command names; full-text search is the opposite. RRF fuses
*ranks* rather than raw scores, so the two incomparable score scales never
need calibrating.
"""

from __future__ import annotations

import asyncio
import time
import uuid

from opentelemetry import trace

from app.database.vector_store import PgVectorStore, RetrievedChunk, SearchFilters
from app.ingestion.embeddings.embedder import Embedder
from app.monitoring import metrics
from app.security.rbac import Principal

tracer = trace.get_tracer(__name__)


def reciprocal_rank_fusion(
    result_lists: list[list[RetrievedChunk]], *, k: int = 60
) -> list[RetrievedChunk]:
    fused: dict[uuid.UUID, RetrievedChunk] = {}
    for results in result_lists:
        for rank, chunk in enumerate(results, start=1):
            existing = fused.get(chunk.chunk_id)
            if existing is None:
                existing = chunk
                fused[chunk.chunk_id] = chunk
            else:  # merge the scores seen by each retriever
                existing.vector_score = existing.vector_score or chunk.vector_score
                existing.keyword_score = existing.keyword_score or chunk.keyword_score
            existing.fused_score += 1.0 / (k + rank)
    return sorted(fused.values(), key=lambda c: c.fused_score, reverse=True)


class HybridRetriever:
    def __init__(
        self, store: PgVectorStore, embedder: Embedder, *, candidate_k: int, rrf_k: int
    ) -> None:
        self._store = store
        self._embedder = embedder
        self._candidate_k = candidate_k
        self._rrf_k = rrf_k

    async def retrieve(
        self, query: str, principal: Principal, filters: SearchFilters | None = None
    ) -> list[RetrievedChunk]:
        started = time.perf_counter()
        with tracer.start_as_current_span("rag.retrieve") as span:
            embedding = await self._embedder.embed_query(query)
            dense, sparse = await asyncio.gather(
                self._store.vector_search(embedding, principal, filters, self._candidate_k),
                self._store.keyword_search(query, principal, filters, self._candidate_k),
            )
            fused = reciprocal_rank_fusion([dense, sparse], k=self._rrf_k)
            span.set_attribute("rag.dense_hits", len(dense))
            span.set_attribute("rag.sparse_hits", len(sparse))
            span.set_attribute("rag.fused", len(fused))
        metrics.RETRIEVAL_LATENCY.observe(time.perf_counter() - started)
        return fused
