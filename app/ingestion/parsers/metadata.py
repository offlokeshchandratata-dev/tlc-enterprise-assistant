"""Metadata extraction: title, keywords and simple statistics.

Access-control metadata (department, security level) is never inferred from
content — it is supplied explicitly by the uploader and validated, because a
wrong guess there is a data leak.
"""

from __future__ import annotations

from collections import Counter
from pathlib import PurePath

from app.core.text import content_terms, estimate_tokens
from app.ingestion.loaders import ParsedDocument


def infer_title(parsed: ParsedDocument, filename: str, explicit: str | None) -> str:
    if explicit and explicit.strip():
        return explicit.strip()[:512]
    if parsed.title:
        return parsed.title[:512]
    stem = PurePath(filename).stem.replace("_", " ").replace("-", " ").strip()
    return (stem.title() or "Untitled")[:512]


def extract_metadata(parsed: ParsedDocument, top_k: int = 12) -> dict[str, object]:
    text = parsed.text
    terms = [t for t in content_terms(text) if not t.isdigit() and len(t) > 2]
    headings = sorted({b.heading for b in parsed.blocks if b.heading})
    pages = {b.page for b in parsed.blocks if b.page is not None}
    return {
        "keywords": [t for t, _ in Counter(terms).most_common(top_k)],
        "headings": headings[:50],
        "word_count": len(text.split()),
        "token_estimate": estimate_tokens(text),
        "page_count": len(pages) or None,
        **parsed.metadata,
    }
