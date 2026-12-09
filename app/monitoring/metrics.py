"""Prometheus metrics.

Label sets are kept low-cardinality on purpose: never put user ids, query
text or document ids into labels (each unique value creates a new series).
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

_LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30)

HTTP_REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "route", "status_class"])
HTTP_LATENCY = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency",
    ["method", "route"],
    buckets=_LATENCY_BUCKETS,
)

LLM_REQUESTS = Counter(
    "llm_requests_total", "LLM calls by outcome", ["provider", "model", "task", "outcome"]
)
LLM_LATENCY = Histogram(
    "llm_request_duration_seconds",
    "LLM call latency",
    ["provider", "task"],
    buckets=_LATENCY_BUCKETS,
)
LLM_TOKENS = Counter("llm_tokens_total", "Tokens consumed", ["provider", "model", "direction"])
LLM_COST = Counter("llm_cost_usd_total", "Estimated LLM spend (USD)", ["provider", "model"])
LLM_FALLBACKS = Counter("llm_fallbacks_total", "Fallbacks to the next provider", ["from_provider"])
CIRCUIT_STATE = Gauge("llm_circuit_open", "1 when a provider circuit breaker is open", ["provider"])

RETRIEVAL_LATENCY = Histogram(
    "rag_retrieval_duration_seconds", "Hybrid retrieval latency", buckets=_LATENCY_BUCKETS
)
RETRIEVAL_RESULTS = Histogram(
    "rag_retrieved_chunks", "Chunks returned after re-ranking", buckets=(0, 1, 2, 3, 5, 8, 13, 20)
)
ANSWER_CACHE = Counter("rag_answer_cache_total", "Answer cache lookups", ["result"])

AGENT_ROUTES = Counter("agent_routes_total", "Router decisions", ["intent"])
AGENT_RUNS = Counter("agent_runs_total", "Graph executions", ["outcome"])
TOOL_CALLS = Counter("agent_tool_calls_total", "Tool executions", ["tool", "outcome"])
VALIDATION = Counter("agent_validation_total", "Validation verdicts", ["verdict"])

DOCUMENTS_INGESTED = Counter("documents_ingested_total", "Ingestion outcomes", ["outcome"])
CHUNKS_CREATED = Counter("document_chunks_created_total", "Chunks embedded and stored")
KAFKA_EVENTS = Counter("kafka_events_total", "Kafka events handled", ["topic", "outcome"])

GUARDRAIL_EVENTS = Counter("guardrail_events_total", "Guardrail detections", ["kind", "action"])
RATE_LIMITED = Counter("rate_limited_total", "Requests rejected by the rate limiter")
