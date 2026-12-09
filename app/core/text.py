"""Small, dependency-free text utilities shared by chunking, re-ranking,
the offline model and evaluation."""

from __future__ import annotations

import re
from collections.abc import Iterable

STOPWORDS = frozenset(
    (
        "a about above after again against all am an and any are as at be because been before "
        "being below between both but by can could did do does doing down during each few for "
        "from further had has have having he her here hers herself him himself his how i if in "
        "into is it its itself just me more most my myself no nor not now of off on once only or "
        "other our ours ourselves out over own same she should so some such than that the their "
        "theirs them themselves then there these they this those through to too under until up "
        "very was we were what when where which while who whom why will with would you your yours "
        "yourself yourselves please tell show give get also whats what's how's us let i'm can't "
        "don't doesn't"
    ).split()
)

_WORD = re.compile(r"[a-z0-9][a-z0-9_\-./]*[a-z0-9]|[a-z0-9]")
# Split after . ! ? before an uppercase/digit/quote/bracket — but never before a
# citation marker like "[2]", which belongs to the preceding sentence.
_SENTENCE = re.compile(
    r"(?<=[.!?])\s+(?=[A-Z0-9\"'(]|\[(?!\d+\]))|\n{2,}|\n(?=\s*(?:[-*•]|\d+[.)])\s)"
)


def tokenize(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def stem(token: str) -> str:
    """Very light suffix stripping (good enough for lexical overlap scoring).
    Maps e.g. resolved/resolves/resolution → "resolv", items → "item"."""
    if len(token) > 7 and token.endswith("ution"):
        return token[:-5] + "v"  # resolution → resolv
    for suffix in ("ing", "edly", "ed", "ies", "es", "s", "ly"):
        if len(token) > len(suffix) + 3 and token.endswith(suffix):
            return token[: -len(suffix)] + ("y" if suffix == "ies" else "")
    if len(token) > 5 and token.endswith("e"):
        return token[:-1]  # resolve → resolv, update → updat
    return token


def content_terms(text: str) -> list[str]:
    return [stem(t) for t in tokenize(text) if t not in STOPWORDS and len(t) > 1]


def split_sentences(text: str) -> list[str]:
    parts = (p.strip() for p in _SENTENCE.split(text))
    return [p for p in parts if p]


def estimate_tokens(text: str) -> int:
    """~4 characters per token for English; consistent and cheap.
    Swap for tiktoken when exact billing parity matters."""
    return max(1, (len(text) + 3) // 4) if text else 0


def overlap_score(query_terms: Iterable[str], text_terms: Iterable[str]) -> float:
    """Fraction of distinct query terms present in the text (0..1)."""
    q = set(query_terms)
    if not q:
        return 0.0
    return len(q & set(text_terms)) / len(q)
