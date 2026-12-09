"""Context assembly under a token budget.

Responsibilities:
* number sources [1..n] in relevance order (citations refer to these numbers),
* drop near-duplicate chunks (overlapping windows, copied paragraphs),
* neutralise instruction-like text inside retrieved content (indirect prompt
  injection), recording that it happened,
* stop adding sources when the token budget is reached; a chunk that does not
  fit is truncated only if a meaningful part fits, otherwise skipped.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.core.text import content_terms, estimate_tokens
from app.database.vector_store import RetrievedChunk
from app.security.prompt_guard import PromptGuard


@dataclass(frozen=True)
class ContextSource:
    number: int
    chunk: RetrievedChunk
    text: str

    @property
    def title(self) -> str:
        return self.chunk.document_title

    @property
    def section(self) -> str | None:
        return self.chunk.section


@dataclass
class ContextBundle:
    sources: list[ContextSource] = field(default_factory=list)
    token_count: int = 0
    truncated: bool = False
    injection_flags: int = 0
    dropped_duplicates: int = 0

    def as_hints(self) -> list[dict[str, object]]:
        return [
            {"id": s.number, "title": s.title, "section": s.section, "text": s.text}
            for s in self.sources
        ]

    def as_text(self) -> str:
        return "\n\n".join(f"[{s.number}] {s.text}" for s in self.sources)


def _jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


class ContextBuilder:
    def __init__(self, guard: PromptGuard, *, dedupe_threshold: float = 0.85) -> None:
        self._guard = guard
        self._dedupe_threshold = dedupe_threshold

    def build(self, chunks: list[RetrievedChunk], *, token_budget: int) -> ContextBundle:
        bundle = ContextBundle()
        seen_terms: list[set[str]] = []
        for chunk in chunks:
            terms = set(content_terms(chunk.content))
            if any(_jaccard(terms, prev) >= self._dedupe_threshold for prev in seen_terms):
                bundle.dropped_duplicates += 1
                continue

            text, flagged = self._guard.neutralise_document_text(chunk.content)
            if flagged:
                bundle.injection_flags += 1

            cost = estimate_tokens(text) + 20  # + wrapper tags / title
            remaining = token_budget - bundle.token_count
            if cost > remaining:
                bundle.truncated = True
                if remaining < 120:
                    break
                # ~4 chars/token; leave headroom for the ellipsis and rounding.
                text = text[: (remaining - 22) * 4].rsplit(" ", 1)[0] + " …"
                cost = estimate_tokens(text) + 20

            bundle.sources.append(
                ContextSource(number=len(bundle.sources) + 1, chunk=chunk, text=text)
            )
            bundle.token_count += cost
            seen_terms.append(terms)
        return bundle
