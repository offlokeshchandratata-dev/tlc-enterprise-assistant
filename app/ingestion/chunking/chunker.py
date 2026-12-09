"""Structure-aware recursive chunking.

Strategy:
1. Never cross a section (heading) or page boundary — a chunk should be about
   one thing, and its citation should point at one place.
2. Inside a section, pack whole paragraphs up to ``chunk_size`` tokens.
3. Paragraphs larger than the budget are split by sentence; sentences larger
   than the budget are hard-split by words (last resort).
4. Consecutive chunks share ``overlap`` tokens of trailing sentences so facts
   spanning a boundary remain retrievable.

Each chunk records its heading path; the pipeline prepends title + heading to
the text that is *embedded* ("contextual chunk headers"), which markedly
improves retrieval for short chunks like "Restart the pods.".
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.text import estimate_tokens, split_sentences
from app.ingestion.loaders import Block


@dataclass(frozen=True)
class Chunk:
    index: int
    text: str
    token_count: int
    section: str | None
    page: int | None


class RecursiveChunker:
    def __init__(self, *, chunk_size: int = 350, overlap: int = 50) -> None:
        if overlap >= chunk_size:
            raise ValueError("overlap must be smaller than chunk_size")
        self.chunk_size = chunk_size
        self.overlap = overlap

    def chunk(self, blocks: list[Block]) -> list[Chunk]:
        chunks: list[Chunk] = []
        for block in blocks:
            for text in self._chunk_block(block.text):
                chunks.append(
                    Chunk(
                        index=len(chunks),
                        text=text,
                        token_count=estimate_tokens(text),
                        section=block.heading,
                        page=block.page,
                    )
                )
        return chunks

    # ------------------------------------------------------------ internals

    def _units(self, text: str) -> list[str]:
        """Paragraphs, or sentences/word-windows for oversized paragraphs."""
        units: list[str] = []
        for para in (p.strip() for p in text.split("\n\n")):
            if not para:
                continue
            if estimate_tokens(para) <= self.chunk_size:
                units.append(para)
                continue
            for sent in split_sentences(para):
                if estimate_tokens(sent) <= self.chunk_size:
                    units.append(sent)
                else:
                    units.extend(self._hard_split(sent))
        return units

    def _hard_split(self, text: str) -> list[str]:
        words = text.split()
        approx_words = max(1, int(self.chunk_size * 0.75))
        return [" ".join(words[i : i + approx_words]) for i in range(0, len(words), approx_words)]

    def _overlap_tail(self, parts: list[str]) -> list[str]:
        if self.overlap <= 0:
            return []
        tail: list[str] = []
        budget = self.overlap
        for sent in reversed(split_sentences("\n\n".join(parts))):
            cost = estimate_tokens(sent)
            if cost > budget:
                break
            tail.insert(0, sent)
            budget -= cost
        return tail

    def _chunk_block(self, text: str) -> list[str]:
        out: list[str] = []
        current: list[str] = []
        size = 0
        for unit in self._units(text):
            cost = estimate_tokens(unit)
            if current and size + cost > self.chunk_size:
                out.append("\n\n".join(current))
                tail = self._overlap_tail(current)
                current = [*tail]
                size = sum(estimate_tokens(t) for t in tail)
            current.append(unit)
            size += cost
        if current:
            final = "\n\n".join(current)
            # Don't emit a chunk that is only overlap from the previous one.
            if not out or final not in out[-1]:
                out.append(final)
        return out
