# Phase 6 — LLM provider abstraction (gateway)

## 1. What we built

One interface (`LLMProvider.complete(LLMRequest, model) -> LLMResponse`) with four
implementations, behind a gateway that chooses the model per request:

| Workload | Candidate chain (first available wins, rest are fallbacks) |
|---|---|
| **Sensitive** (confidential sources or PII) | Llama (self-hosted) → offline. Never a hosted API |
| **Complex** (answer, troubleshoot, summarise, SQL) | Anthropic large → OpenAI small → Llama → offline |
| **Fast** (route, rewrite, validate, tool select, rerank) | OpenAI small → Anthropic small → Llama → offline |

Each attempt: circuit breaker → retries with full-jitter backoff (retryable errors
only) → timeout. Each response carries provider, model, tokens, cost, latency,
attempts and which providers were skipped.

## 2. Files

`app/llm/llm_provider.py` (types, interface, errors), `openai_provider.py`,
`anthropic_provider.py`, `llama_provider.py` (OpenAI-compatible: Ollama/vLLM/TGI),
`offline_provider.py`, `model_router.py` (router, gateway, cost), `usage.py`
(per-request accounting), `app/core/resilience.py` (retry, circuit breaker).

## 3. Key code explained

* **Error classification** — each provider maps SDK errors to `LLMError(retryable=…)`:
  timeouts, connection errors, 429 and 5xx/529 are retryable; auth/validation errors
  are not retried but *do* fall back to the next provider.
* **SDK retries disabled** (`max_retries=0`) so retry policy lives in one place.
* **Anthropic specifics** — system prompt as a top-level field, `tool_use` blocks
  mapped to `ToolCall`, JSON mode requested via instructions.
* **Circuit breaker** — CLOSED → OPEN after N consecutive failures → HALF_OPEN after
  the reset timeout → exactly one trial request → CLOSED/OPEN. While open, the
  provider is skipped instantly (no waiting on a dead dependency).
* **Cost** — `CostCalculator` uses `LLM__PRICES` (USD per 1M tokens). A model with no
  configured price reports `cost_usd: null` — the system never guesses prices.
* **Offline model** — deterministic, rule-based implementation of every task
  (keyword routing, extractive cited answers, lexical validation, template SQL,
  tool selection). It is what makes CI and local demos run with zero keys and zero
  cost; it cannot reason like a real LLM.

## 4. Why production-appropriate

Vendor independence, data-residency routing for sensitive content, graceful
degradation through outages, cost visibility per request and per model, and one
place to change policy.

## 5. Alternatives and trade-offs

| Decision | Alternative | Trade-off |
|---|---|---|
| Own gateway | LiteLLM / Portkey / cloud gateways (Bedrock) | Off-the-shelf adds routing/caching/keys management; own code keeps policy (sensitivity, task routing) explicit and testable |
| Per-process breaker | Redis-shared breaker | Shared state reacts fleet-wide but adds a dependency on the hot path |
| Static task → model policy | Learned/adaptive routing by difficulty | Adaptive routing saves cost but needs evaluation data and monitoring |
| Prices from config | Hardcoded tables | Prices change; config keeps them auditable and current |

## 6. Commands

```bash
pytest tests/unit/test_llm_gateway.py -q
# real providers:
export LLM__ANTHROPIC_API_KEY=... LLM__OPENAI_API_KEY=...
export LLM__PRICES='{"<model-id>": {"input_per_mtok": <usd>, "output_per_mtok": <usd>}}'
curl -s localhost:8000/api/v1/admin/llm/providers -H "Authorization: Bearer $ADMIN_TOKEN"
```

## 7. Expected output (real, unit tests)

```
test_routing_policy                                   PASSED   sensitive → ['llama', 'offline']
test_retry_then_success_on_same_provider              PASSED   attempts == 2
test_fallback_to_next_provider_on_fatal_error         PASSED   fallbacks == ['anthropic:failed']
test_sensitive_request_never_reaches_hosted_provider  PASSED
test_circuit_opens_and_skips_failing_provider         PASSED   'openai:circuit_open' in fallbacks
test_unknown_price_is_reported_as_none_not_guessed    PASSED
```

`GET /api/v1/admin/llm/providers` with no keys: `{"configured": ["offline"], "circuits": {"offline": "closed"}}`.

## 8. Interview questions

1. **How do you avoid vendor lock-in?** A narrow provider interface; prompts and tools in neutral types; per-provider adapters.
2. **Retry vs fallback?** Retry the same provider for transient errors; fall back for persistent or non-retryable ones; circuit-break to stop wasting time.
3. **Why full-jitter backoff?** Prevents synchronised retry storms from many replicas hitting a recovering API.
4. **How do you route sensitive data?** Classify per request (source clearance, PII) and restrict the candidate chain to private deployments.
5. **How do you track token cost?** Provider-reported usage per call → per-request summary → Prometheus counters by model → spend alerts.
6. **How would you cut LLM cost by 50%?** Small models for routing/rewrite/validation, caching, tighter context budgets, skip rewrite on first turns, batch offline work.
7. **How do you handle structured output?** JSON mode where supported, explicit schemas in prompts, defensive parsing with safe fallbacks, validation with Pydantic.
