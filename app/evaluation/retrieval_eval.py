"""Retrieval metrics at document granularity.

A retrieved chunk is "relevant" if it belongs to one of the case's labelled
relevant documents. Definitions (k = number of chunks retrieved):

* precision@k  — relevant chunks / retrieved chunks
* recall@k     — relevant documents found / relevant documents labelled
* MRR          — 1 / rank of the first relevant chunk (0 if none)
* nDCG@k       — binary-relevance DCG, normalised by the ideal ordering
* context relevance — mean lexical relevance of the retrieved context to the
  question (0..1); a cheap proxy that needs no labels
* ACL leakage  — retrieved chunks from documents the user must NOT see
  (labelled ``forbidden_docs``). Must always be zero.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from pydantic import BaseModel

from app.core.text import content_terms, overlap_score


class RetrievalScores(BaseModel):
    precision_at_k: float
    recall_at_k: float
    mrr: float
    ndcg_at_k: float
    context_relevance: float
    acl_leaks: int


def score_retrieval(
    *,
    question: str,
    retrieved_titles: Sequence[str],
    retrieved_texts: Sequence[str],
    relevant_docs: Sequence[str],
    forbidden_docs: Sequence[str] = (),
) -> RetrievalScores:
    relevant = set(relevant_docs)
    flags = [t in relevant for t in retrieved_titles]
    k = len(retrieved_titles)

    precision = sum(flags) / k if k else 0.0
    recall = len(relevant & set(retrieved_titles)) / len(relevant) if relevant else 1.0
    first = next((i for i, f in enumerate(flags, 1) if f), None)
    mrr = 1.0 / first if first else 0.0

    dcg = sum(1.0 / math.log2(i + 1) for i, f in enumerate(flags, 1) if f)
    ideal_hits = min(k, sum(flags)) if relevant else 0
    idcg = sum(1.0 / math.log2(i + 1) for i in range(1, ideal_hits + 1))
    ndcg = dcg / idcg if idcg else (1.0 if not relevant else 0.0)

    q_terms = content_terms(question)
    ctx_rel = (
        sum(overlap_score(q_terms, content_terms(t)) for t in retrieved_texts)
        / len(retrieved_texts)
        if retrieved_texts
        else 0.0
    )
    leaks = sum(1 for t in retrieved_titles if t in set(forbidden_docs))
    return RetrievalScores(
        precision_at_k=round(precision, 4),
        recall_at_k=round(recall, 4),
        mrr=round(mrr, 4),
        ndcg_at_k=round(ndcg, 4),
        context_relevance=round(ctx_rel, 4),
        acl_leaks=leaks,
    )
