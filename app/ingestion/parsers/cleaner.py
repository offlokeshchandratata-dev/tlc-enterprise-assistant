"""Text normalisation applied after parsing and before chunking."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter

from app.ingestion.loaders import Block

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HYPHEN_BREAK = re.compile(r"(\w)-\n(\w)")
_SPACES = re.compile(r"[ \t\u00a0]+")
_BLANK_LINES = re.compile(r"\n{3,}")
_PAGE_NUMBER = re.compile(r"^\s*(page\s+)?\d+(\s*(of|/)\s*\d+)?\s*$", re.I)


def clean_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = _CONTROL.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _HYPHEN_BREAK.sub(r"\1\2", text)  # "infra-\nstructure" -> "infrastructure"
    text = "\n".join(_SPACES.sub(" ", line).rstrip() for line in text.split("\n"))
    text = _BLANK_LINES.sub("\n\n", text)
    return text.strip()


def remove_repeated_page_lines(blocks: list[Block], min_pages: int = 3) -> list[Block]:
    """Strip running headers/footers: short lines repeated on most PDF pages."""
    paged = [b for b in blocks if b.page is not None]
    if len(paged) < min_pages:
        return blocks
    counts: Counter[str] = Counter()
    for b in paged:
        counts.update({ln.strip() for ln in b.text.splitlines() if 0 < len(ln.strip()) <= 80})
    threshold = max(min_pages, int(len(paged) * 0.6))
    boilerplate = {ln for ln, c in counts.items() if c >= threshold}
    out = []
    for b in blocks:
        lines = [
            ln
            for ln in b.text.splitlines()
            if ln.strip() not in boilerplate and not _PAGE_NUMBER.match(ln)
        ]
        out.append(Block(text="\n".join(lines), heading=b.heading, page=b.page))
    return out


def clean_blocks(blocks: list[Block]) -> list[Block]:
    blocks = remove_repeated_page_lines(blocks)
    cleaned = [Block(text=clean_text(b.text), heading=b.heading, page=b.page) for b in blocks]
    return [b for b in cleaned if b.text]
