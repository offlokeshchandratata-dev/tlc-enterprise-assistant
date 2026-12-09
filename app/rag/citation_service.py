"""Citation extraction and verification.

The model cites sources as ``[n]``. This service:
* keeps only citations that refer to sources actually provided (a model
  citing ``[7]`` when there were 4 sources is a hallucinated citation and is
  stripped from the text),
* builds structured citation objects for the API (document, section, page,
  snippet) in first-mention order,
* measures *citation coverage*: the share of factual sentences that carry at
  least one valid citation — a cheap, useful grounding signal.
"""

from __future__ import annotations

import re
import uuid

from pydantic import BaseModel

from app.core.text import content_terms, split_sentences
from app.rag.context_builder import ContextSource

_CITE = re.compile(r"\[(\d{1,3})\]")


class Citation(BaseModel):
    number: int
    document_id: uuid.UUID
    chunk_id: uuid.UUID
    title: str
    source: str
    section: str | None
    page: int | None
    snippet: str
    score: float


class CitationResult(BaseModel):
    text: str
    citations: list[Citation]
    coverage: float
    invalid_citations: int


class CitationService:
    def process(self, answer: str, sources: list[ContextSource]) -> CitationResult:
        by_number = {s.number: s for s in sources}
        invalid = 0

        def _check(m: re.Match[str]) -> str:
            nonlocal invalid
            if int(m.group(1)) in by_number:
                return m.group(0)
            invalid += 1
            return ""

        text = _CITE.sub(_check, answer)
        text = re.sub(r"[ \t]+([.,;:])", r"\1", text).strip()

        order: list[int] = []
        for m in _CITE.finditer(text):
            n = int(m.group(1))
            if n not in order:
                order.append(n)

        citations = [
            Citation(
                number=n,
                document_id=by_number[n].chunk.document_id,
                chunk_id=by_number[n].chunk.chunk_id,
                title=by_number[n].title,
                source=by_number[n].chunk.source,
                section=by_number[n].section,
                page=by_number[n].chunk.page,
                snippet=by_number[n].text[:280],
                score=round(by_number[n].chunk.rerank_score, 4),
            )
            for n in order
        ]

        claims = [s for s in split_sentences(text) if len(content_terms(s)) >= 3]
        cited = [s for s in claims if _CITE.search(s)]
        coverage = round(len(cited) / len(claims), 3) if claims else 0.0
        return CitationResult(
            text=text, citations=citations, coverage=coverage, invalid_citations=invalid
        )
