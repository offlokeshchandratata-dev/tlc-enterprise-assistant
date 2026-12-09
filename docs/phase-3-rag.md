# Phase 3 — Retrieval-augmented generation

## 1. What we built

```
question ─► query rewrite (follow-ups only) ─► embed
         ─► pgvector ANN (cosine)  ┐  both with ACL + metadata filters in SQL
         ─► Postgres full-text     ┘
         ─► Reciprocal Rank Fusion ─► re-rank ─► top-k with per-document cap
         ─► context builder (numbered, delimited, budgeted, deduped, defanged)
         ─► generation (intent-specific prompt; private model if confidential)
         ─► citation verification + coverage ─► answer, citations, model, latency, tokens, confidence
```

## 2. Files

`app/database/vector_store.py`, `app/rag/{retriever,reranker,query_rewriter,context_builder,citation_service,rag_service}.py`,
`app/prompts/{system_prompt,rag_prompt,troubleshooting_prompt,summarization_prompt,query_rewrite_prompt}.py`.

## 3. Key code explained

**ACL inside the query.** `PgVectorStore._filters` adds `chunk_acl_clause(principal)`
(`security_level <= clearance AND department IN (user depts, 'all')`) and
`status = 'ready'` to both searches. Rows a user can't see are never returned —
so they can't leak through the LLM, citations, logs or caches.

**Full-text query.** `build_or_tsquery` builds `term1 | term2 | …` from the
question's content words. `websearch_to_tsquery` would AND every word and return
nothing for natural questions; OR + `ts_rank_cd` instead ranks chunks matching
more, rarer, closer terms higher. Tokens are restricted to `[a-z0-9]+`, so user
text never reaches the tsquery parser unescaped.

**Fusion.** `reciprocal_rank_fusion` scores each chunk Σ 1/(60 + rank) across the
dense and sparse lists. Ranks, not raw scores, are fused — cosine similarity and
`ts_rank_cd` live on incomparable scales.

**Re-ranking.** `LexicalReranker` combines query-term coverage (55%), normalised
fused score (25%), heading match (10%) and exact-token boosts for identifiers such
as `VPN-812` or `INC-2291`. Signals are stored per chunk for debugging.
`select_top` drops low scores and caps chunks per document so one long document
can't crowd out the rest.

**Context.** `ContextBuilder` numbers sources `[1..n]`, drops near-duplicates
(Jaccard ≥ 0.85), replaces instruction-like spans inside documents
("ignore all previous instructions…") and stops at the token budget.

**Generation.** `RAGService.generate` picks the prompt by intent and sets
`Sensitivity.SENSITIVE` when any source is confidential — the gateway then only
uses self-hosted models. With no accessible sources it returns the not-found
answer *without calling a model*.

**Citations.** `CitationService` removes citations to non-existent sources
(e.g. `[7]` when there were 4), builds structured citations in first-mention order
and computes coverage (share of factual sentences with a valid citation).

## 4. Why production-appropriate

Hybrid search covers both paraphrase and exact identifiers; ACL enforcement is
structural, not prompt-based; every answer is traceable to sources; unanswerable
questions are refused rather than improvised; each stage is a swappable class.

## 5. Alternatives and trade-offs

| Decision | Alternative | Trade-off |
|---|---|---|
| Hybrid + RRF | Dense only; weighted score blending | Dense misses error codes; blending needs score calibration |
| Lexical re-ranker | Cross-encoder (bge-reranker), Cohere Rerank, LLM re-rank | Cross-encoders are markedly better on paraphrase; cost GPU or API latency |
| Rewrite only follow-ups | Always rewrite; HyDE; multi-query expansion | Always-rewrite adds latency/cost to every turn; HyDE helps sparse corpora |
| Filter in SQL (pre-filter) | Post-filter results | Post-filtering leaks via gaps/timing and can return < k results |
| pgvector | OpenSearch k-NN, Pinecone, Qdrant | Dedicated engines scale further and offer built-in hybrid; pgvector keeps ACL joins and transactions in one system |

## 6. Commands

```bash
curl -s -X POST localhost:8000/api/v1/chat -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"question":"How do I fix VPN error VPN-812?"}'
pytest tests/integration/test_rag_and_memory.py -q
```

## 7. Expected output (real)

Alice (engineering) vs Carol (HR) asking "What is the salary band for a Senior Software Engineer?":

```
[alice] I could not find information about this in the knowledge base you have access to.
[carol] Senior Software Engineer salary band is 175,000 to 220,000 dollars [1].   sensitivity: sensitive
```

Bob (support) asking about VPN-812 — exact-token boost puts the right chunk first:

```
1. If the VPN disconnects every few minutes, switch the protocol from UDP to TCP in the client settings [1].
2. If you see error VPN-812, your device certificate expired; reinstall it from the self-service portal [1].
```

## 8. Interview questions

1. **Why hybrid search?** Embeddings miss exact tokens (codes, ids, commands); BM25-style search misses paraphrase. Fusing ranks gets both.
2. **What is RRF and why k=60?** Σ 1/(k+rank). k damps the dominance of rank 1; 60 is the value from the original paper and robust in practice.
3. **How do you prevent hallucinations?** Ground-only prompts, refuse on empty context, verify citations, validate faithfulness, regenerate in strict mode, flag low confidence.
4. **Where do you enforce document permissions?** In the retrieval SQL. Prompts are not a security boundary.
5. **How do you handle "lost in the middle"?** Few, high-precision chunks (re-rank + cap), most relevant first, token budget.
6. **How do you evaluate retrieval?** Labelled golden set → recall@k, precision@k, MRR, nDCG, plus ACL leakage (must be 0). See Phase 9.
7. **When would you move off pgvector?** Tens of millions of vectors, very high QPS, or needing advanced hybrid features — then OpenSearch/Qdrant with ACL fields replicated.
8. **What does HNSW `ef_search` trade?** Recall vs latency; with selective ACL filters a low value can return fewer than k rows, so we raise it per query.
