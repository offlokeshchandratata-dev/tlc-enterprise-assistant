"""Re-ranking: precise scoring of the ~20 fused candidates down to top-k.

* ``LexicalReranker`` (default): query-term coverage, exact-token matches
  (error codes, ids, numbers), heading matches and the fused retrieval
  score. Cheap, deterministic, explainable (signals are recorded per chunk).
* ``LLMReranker``: asks the gateway (fast model) to score relevance. Better
  on paraphrase; costs one extra LLM call.

A cross-encoder (e.g. bge-reranker / Cohere Rerank) is the usual production
upgrade and slots in behind the same ``Reranker`` interface.

After scoring: drop below ``min_score``, cap chunks per document (diversity),
keep ``top_k``.
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod

from app.core.text import content_terms, overlap_score
from app.database.vector_store import RetrievedChunk
from app.llm.llm_provider import ChatMessage, LLMRequest, LLMTask
from app.llm.model_router import LLMGateway

_EXACT_TOKEN = re.compile(r"\b(?=[a-z0-9-]*\d)[a-z0-9]+(?:-[a-z0-9]+)*\b", re.I)


class Reranker(ABC):
    @abstractmethod
    async def rerank(self, query: str, chunks: list[RetrievedChunk]) -> list[RetrievedChunk]: ...


def select_top(
    chunks: list[RetrievedChunk], *, top_k: int, min_score: float, max_per_document: int = 3
) -> list[RetrievedChunk]:
    out: list[RetrievedChunk] = []
    per_doc: dict[object, int] = {}
    for c in sorted(chunks, key=lambda c: c.rerank_score, reverse=True):
        if c.rerank_score < min_score:
            break
        if per_doc.get(c.document_id, 0) >= max_per_document:
            continue
        per_doc[c.document_id] = per_doc.get(c.document_id, 0) + 1
        out.append(c)
        if len(out) >= top_k:
            break
    return out


class LexicalReranker(Reranker):
    async def rerank(self, query: str, chunks: list[RetrievedChunk]) -> list[RetrievedChunk]:
        if not chunks:
            return []
        q_terms = content_terms(query)
        exact = {m.lower() for m in _EXACT_TOKEN.findall(query)}
        max_fused = max(c.fused_score for c in chunks) or 1.0
        for c in chunks:
            haystack = f"{c.document_title} {c.section or ''} {c.content}"
            coverage = overlap_score(q_terms, content_terms(haystack))
            heading = overlap_score(q_terms, content_terms(f"{c.document_title} {c.section or ''}"))
            exact_hits = sum(1 for t in exact if t in haystack.lower())
            exact_bonus = min(0.3, 0.15 * exact_hits)
            fused = c.fused_score / max_fused
            c.rerank_score = round(0.55 * coverage + 0.25 * fused + 0.1 * heading + exact_bonus, 4)
            c.signals = {
                "coverage": round(coverage, 3),
                "fused": round(fused, 3),
                "heading": round(heading, 3),
                "exact_hits": exact_hits,
            }
        return sorted(chunks, key=lambda c: c.rerank_score, reverse=True)


class LLMReranker(Reranker):
    def __init__(self, gateway: LLMGateway, *, max_chars: int = 600) -> None:
        self._gateway = gateway
        self._max_chars = max_chars

    async def rerank(self, query: str, chunks: list[RetrievedChunk]) -> list[RetrievedChunk]:
        if not chunks:
            return []
        candidates = [
            {
                "id": str(i),
                "text": f"{c.section or c.document_title}: {c.content[: self._max_chars]}",
            }
            for i, c in enumerate(chunks)
        ]
        listing = "\n\n".join(f"[{c['id']}] {c['text']}" for c in candidates)
        resp = await self._gateway.complete(
            LLMRequest(
                task=LLMTask.RERANK,
                json_mode=True,
                max_tokens=400,
                messages=[
                    ChatMessage(
                        role="system",
                        content="Score each passage 0-1 for how well it answers the query. "
                        'Return JSON {"scores": {"<id>": <score>}}.',
                    ),
                    ChatMessage(role="user", content=f"Query: {query}\n\nPassages:\n{listing}"),
                ],
                hints={"query": query, "candidates": candidates},
            )
        )
        try:
            scores = {str(k): float(v) for k, v in json.loads(resp.text)["scores"].items()}
        except (ValueError, KeyError, TypeError):
            scores = {}
        for i, c in enumerate(chunks):
            c.rerank_score = scores.get(str(i), 0.0)
        return sorted(chunks, key=lambda c: c.rerank_score, reverse=True)
