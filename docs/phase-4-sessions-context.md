# Phase 4 — Sessions and context engineering

## 1. What we built

Conversations with two-tier memory and an explicit token budget per turn:

```
context window = system prompt
               + rolling summary of old turns            (Postgres: chat_sessions.summary)
               + recent turns within history budget       (Redis list, rebuilt from Postgres)
               + retrieved sources within context budget  (Phase 3)
               + tool / SQL facts
```

APIs: `POST /api/v1/sessions`, `GET /api/v1/sessions`, `GET /api/v1/sessions/{id}`,
`POST /api/v1/sessions/{id}/messages`, `DELETE /api/v1/sessions/{id}`.

## 2. Files

`app/memory/session_service.py`, `app/api/sessions.py`, `app/database/models.py`
(`ChatSession`, `Message`), `app/prompts/summarization_prompt.py`.

## 3. Key code explained

* **`append`** writes the message to Postgres (source of truth, with citations and
  metadata: model, intent, tokens, cost, latency, request id), increments the
  session counter under a row lock, then `RPUSH` + `LTRIM` + `EXPIRE` in Redis so the
  hot list never exceeds the window.
* **`recent_turns`** reads Redis; on a miss (TTL expiry, Redis restart) it rebuilds
  from Postgres and re-populates Redis — cache-aside.
* **`build_context`** walks turns newest → oldest, keeping them while they fit
  `history_token_budget` minus the summary's size.
* **`maybe_summarize`** runs as a FastAPI background task *after* the response. When
  unsummarised messages exceed `summarize_after_messages`, turns older than the
  recent window are folded into the rolling summary by a model call.
* **Query rewriting** (Phase 3) uses the recent user turns, so "how do I fix it?"
  becomes "how do I fix it? (vpn error vpn-812 every morning)".
* **Isolation**: `get` returns the same 404 for missing and other users' sessions;
  delete is a soft delete plus Redis eviction.
* **Resilience**: `_redis_call` logs and falls back on Redis errors — memory
  degrades to Postgres instead of failing the chat.

## 4. Why production-appropriate

Bounded prompt size (cost and latency stay flat as conversations grow), no
user-facing latency for summarisation, durable history for audit/eval, fast hot
path, and no cross-user leakage.

## 5. Alternatives and trade-offs

| Decision | Alternative | Trade-off |
|---|---|---|
| Recent window + rolling summary | Full history; vector memory of past turns | Full history grows cost linearly; vector memory recalls distant facts but adds retrieval complexity |
| Summarise in background | Summarise inline | Inline adds a model call to the user's latency |
| Redis list per session | Redis Streams; Postgres only | Postgres-only is simpler but slower per turn at scale |
| Token estimate (chars/4) | tiktoken per model | Exact counts need per-provider tokenizers; the estimate is consistent and cheap, with headroom in budgets |

## 6. Commands

```bash
SID=$(curl -s -X POST localhost:8000/api/v1/sessions -H "Authorization: Bearer $TOKEN" \
      -H 'Content-Type: application/json' -d '{}' | jq -r .id)
curl -s -X POST localhost:8000/api/v1/sessions/$SID/messages -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"content":"I get VPN error VPN-812"}'
curl -s -X POST localhost:8000/api/v1/sessions/$SID/messages -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"content":"how do I fix it?"}' | jq .retrieval.rewritten_query
```

## 7. Expected output (real, from the e2e test)

```
"how do I fix it? (vpn error vpn-812)"      ← follow-up resolved from history
GET /sessions/{id} → message_count: 4, 4 messages with citations and meta
GET /sessions/{id} as another user → 404
```

Integration test: 8 messages with a 4-message window → Redis holds 4; after deleting
the Redis key the turns are rebuilt from Postgres; summarisation sets
`summarized_message_count = 4`.

**Limitation (offline model):** follow-ups that name a section work ("What action
items came out of it?" → the postmortem's action items). Follow-ups that need
synthesis ("how was it resolved?") return the closest extracted sentences instead.
Retrieval is correct in both cases; a hosted LLM produces the right answer.

## 8. Interview questions

1. **How do you keep long conversations within the context window?** Token budgets per section, recent-window + rolling summary, retrieval instead of stuffing.
2. **Why two tiers of memory?** Redis for latency on every turn; Postgres for durability, audit and analytics.
3. **What do you summarise and what do you keep verbatim?** Recent turns verbatim (coreference), older turns summarised (goals, entities, decisions).
4. **How do you avoid adding latency for summarisation?** Background task after the response; idempotent with row locks.
5. **What breaks if Redis dies?** Nothing user-visible: reads fall back to Postgres, writes still persist.
6. **How do you prioritise retrieved context vs history?** Separate budgets; sources are the evidence and get the larger share; history only resolves references.
7. **How do you prevent session hijacking/IDOR?** Ownership check on every access; 404 for foreign ids; UUIDv4 ids.
