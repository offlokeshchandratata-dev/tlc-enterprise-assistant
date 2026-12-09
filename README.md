# Enterprise GenAI Knowledge Assistant — RAG & Agentic AI Platform

An internal assistant that answers employees' questions from the company's own
runbooks, incident postmortems, policies, KB articles, API and product docs —
**with citations, respecting who may see what** — and performs multi-step work
through agents: troubleshooting with live service status, SQL over incident and
ticket data, and tool calls such as creating tickets (with human approval).

Everything in this repository runs locally, is covered by 140 automated tests,
and ships with Docker, Kubernetes, Terraform (AWS) and a GitHub Actions pipeline.

![Troubleshooting answer with live status, cited runbook steps and the evidence panel](docs/images/ui-troubleshooting.jpg)

---

## 1. Business problem

Engineers and support staff lose hours searching wikis, old tickets and incident
retros. Generic chatbots make things up, ignore access rules and can't act on live
systems. This platform:

* answers **only from documents the user is entitled to read**, and cites them;
* says "I couldn't find this" instead of guessing;
* combines documents with **live data** (service status, incident history, tickets);
* takes actions through tools, with **human approval** for anything that writes;
* is **observable, evaluated and cost-accounted** like any production service.

## 2. Architecture

```mermaid
flowchart TD
    UI[Web UI /ui] --> GW[ALB + WAF · TLS · JWT · rate limits]
    GW --> API[FastAPI · guardrails · sessions · cache]
    API -- document.uploaded --> K[(Kafka / MSK)]
    K --> W[Ingestion workers · parse · chunk · embed · DLQ]
    W --> PG[(PostgreSQL + pgvector)]
    API --> LG[LangGraph workflow]
    LG --> R{Router agent}
    R -->|knowledge · troubleshooting · summarization| RAG[RAG agent]
    R -->|sql| SQL[SQL agent · validated read-only SQL]
    R -->|tool| TOOL[Tool agent · status · incidents · tickets]
    RAG -->|needs live data| TOOL
    RAG & SQL & TOOL --> RESP[Response agent]
    RESP --> V[Validation agent · faithfulness] -->|unfaithful: retry strict| RESP
    V --> F[Finalize · output guardrails · confidence]
    RAG --> RET[Hybrid retrieval · ACL in SQL · RRF · rerank] --> PG
    RESP & R & SQL & TOOL & V --> LLM[LLM gateway · routing · retries · fallback · breaker · cost]
    LLM --> OAI[OpenAI] & ANT[Anthropic] & LL[Llama via Ollama/vLLM] & OFF[Offline model]
    API --> RD[(Redis · sessions · cache · rate limits · token revocation)]
```

Request lifecycle for `POST /api/v1/chat`:
`JWT → rate limit → prompt-injection score → PII redaction → session context →
answer cache → LangGraph (router → agents → draft → validate → finalize) → persist
→ audit log → background conversation summary`.

## 3. Tech stack

| Area | Choices |
|---|---|
| API | Python 3.11+, FastAPI, Pydantic v2, async SQLAlchemy 2 + asyncpg |
| GenAI | LangGraph, OpenAI, Anthropic Claude, Llama (OpenAI-compatible: Ollama/vLLM), offline extractive model |
| RAG | pgvector HNSW + Postgres full-text, Reciprocal Rank Fusion, re-ranking, query rewriting, citation verification |
| Data | PostgreSQL 16 + pgvector, Redis 7, Alembic migrations |
| Messaging | Kafka (KRaft locally, MSK on AWS), idempotent producer, DLQ |
| Security | JWT (scrypt passwords), RBAC + document ACLs, PII redaction, prompt-injection guard, SQL AST validation, audit log |
| Observability | structlog JSON logs, Prometheus metrics, OpenTelemetry traces, Grafana dashboard, alert rules |
| Delivery | Docker, Docker Compose, Kubernetes (Kustomize), Terraform (AWS), GitHub Actions |

## 4. Folder structure

```
app/
  main.py                    app factory + lifespan
  api/                       auth, chat, sessions, documents, feedback, actions (HITL), admin, health
  agents/                    router, rag, sql, tool, validation, response agents + tool registry + state
  graphs/knowledge_graph.py  LangGraph workflow
  rag/                       retriever, query_rewriter, reranker, context_builder, citation_service, rag_service
  ingestion/                 loaders (pdf/docx/md/txt), parsers (cleaner, metadata), chunking, embeddings, pipeline
  llm/                       provider interface, openai/anthropic/llama/offline providers, model_router (gateway), usage
  prompts/                   system, rag, troubleshooting, summarization, query_rewrite, agent prompts
  memory/                    two-tier sessions + context-window management
  database/                  models, postgres, redis, vector_store
  messaging/                 events, kafka producer/consumer, topics
  security/                  auth (JWT), rbac, pii_filter, prompt_guard
  services/                  chat orchestration, cache, rate limiter, audit
  evaluation/                retrieval, response, latency, cost, agent metrics + runner
  monitoring/                logging, metrics, tracing
  workers/                   Kafka ingestion worker
  ui/index.html              web UI
migrations/                  Alembic (async)
data/sample_corpus/          14 sample documents (md, pdf, docx) + ACL manifest
data/eval/                   golden Q&A set + CI quality thresholds
tests/unit | integration | e2e
infra/docker | kubernetes | terraform | observability
.github/workflows/           ci-cd.yml, deploy.yml
docs/                        phase-by-phase design notes and interview prep
```

## 5. Local setup

```bash
python3.11 -m venv .venv && source .venv/bin/activate
make install
cp .env.example .env                       # set passwords
docker compose up -d postgres redis kafka  # or your own Postgres 16 + pgvector and Redis
make migrate && make seed                  # schema, demo users, sample corpus
make run                                   # http://localhost:8000/ui  ·  /docs for OpenAPI
```

Demo users (password from `SEED_DEFAULT_PASSWORD`, default `demo-Passw0rd!`):

| User | Role | Departments | Clearance |
|---|---|---|---|
| alice | editor | engineering | internal (1) |
| bob | viewer | support | internal (1) |
| carol | editor | hr | restricted (3) |
| dave | viewer | security, engineering | confidential (2) |
| admin | admin | all (admin bypass) | restricted (3) |

No API keys? The **offline model** answers by extracting cited sentences from the
retrieved sources. Set `LLM__ANTHROPIC_API_KEY`, `LLM__OPENAI_API_KEY` or
`LLM__LLAMA_BASE_URL` and the gateway routes to real models automatically.

## 6. Environment variables

All settings are typed (`app/config/settings.py`) and documented in
[`.env.example`](.env.example). Nested groups use `__`. Highlights:

| Variable | Purpose |
|---|---|
| `ENVIRONMENT` | `local/test/dev/staging/prod`; non-local refuses weak secrets |
| `POSTGRES__*`, `REDIS__*` | data stores (passwords are `SecretStr`) |
| `AUTH__JWT_SECRET` | ≥32 random chars outside local/test |
| `LLM__OPENAI_API_KEY`, `LLM__ANTHROPIC_API_KEY`, `LLM__LLAMA_BASE_URL` | providers; any subset |
| `LLM__PRICES` | per-model USD/1M tokens for cost accounting (unknown → `null`, never guessed) |
| `EMBEDDINGS__PROVIDER` | `hashing` (local) or `openai` |
| `KAFKA__ENABLED`, `KAFKA__SECURITY_PROTOCOL` | async ingestion; `SASL_SSL` for MSK |
| `SECURITY__*` | PII redaction, injection threshold, rate limit, approval requirement |
| `TELEMETRY__OTLP_ENDPOINT` | trace export |

## 7. Running with Docker

```bash
cp .env.example .env
docker compose up -d --build                     # migrate → api + worker + postgres + redis + kafka
docker compose --profile demo run --rm seed       # demo users + sample corpus
docker compose --profile observability up -d     # Prometheus :9090, Grafana :3000, Jaeger :16686
open http://localhost:8000/ui
```

## 8. API examples

```bash
TOKEN=$(curl -s -X POST localhost:8000/api/v1/auth/token \
  -d 'username=alice&password=demo-Passw0rd!' | jq -r .access_token)

curl -s -X POST localhost:8000/api/v1/chat -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"question":"What was the root cause of INC-2291?"}'
```

Real response (abridged; offline model):

```json
{
  "answer": "Release 4.18 of payments-api introduced a retry wrapper that did not return connections to the gateway pool when a request timed out [1].\nUnder normal traffic the pool of 50 connections per pod was exhausted within 20 minutes of the deploy [1].",
  "intent": "knowledge",
  "citations": [{"number": 1, "title": "Postmortem: INC-2291 Payments API 502 errors",
                 "section": "Postmortem: INC-2291 Payments API 502 errors > Root cause", "score": 1.05}],
  "model": {"provider": "offline", "name": "offline-extractive-v1"},
  "confidence": {"score": 1.0, "label": "high"},
  "validation": {"faithful": true, "score": 1.0, "citation_coverage": 1.0, "invalid_citations": 0},
  "retrieval": {"rewritten_query": "What was the root cause of INC-2291?", "candidates": 21, "selected": 6, "context_tokens": 658},
  "usage": {"input_tokens": 1795, "output_tokens": 98, "total_tokens": 1893, "cost_usd": 0.0},
  "latency_ms": 50.65,
  "steps": [{"node": "router"}, {"node": "rag_agent"}, {"node": "response_agent.draft"},
            {"node": "validation_agent"}, {"node": "response_agent.finalize"}]
}
```

| Endpoint | Purpose |
|---|---|
| `POST /api/v1/auth/token` · `POST /api/v1/auth/logout` · `GET /api/v1/auth/me` | auth |
| `POST /api/v1/chat` | ask (optionally with `session_id`, `filters`) |
| `POST/GET /api/v1/sessions` · `GET/DELETE /api/v1/sessions/{id}` · `POST /api/v1/sessions/{id}/messages` | conversations |
| `POST /api/v1/documents` (multipart) · `GET /api/v1/documents[/{id}]` · `POST /{id}/reprocess` · `DELETE /{id}` | documents |
| `POST /api/v1/feedback` | thumbs up/down |
| `GET /api/v1/actions` · `POST /api/v1/actions/{id}/approve` · `/reject` | human-in-the-loop |
| `GET /api/v1/admin/audit` · `GET /api/v1/admin/llm/providers` | admin |
| `GET /health` · `GET /ready` · `GET /metrics` | ops |

## 9. RAG design

1. **Ingestion** — loaders keep structure (heading path, page); cleaning strips PDF running headers/footers; structure-aware chunking (≤350 tokens, 50 overlap, never across sections); title + heading prepended to the embedded text; content-hash dedupe; idempotent re-processing.
2. **Query rewriting** — follow-ups ("how do I fix it?") are rewritten with conversation history; first turns skip the call.
3. **Hybrid retrieval** — pgvector HNSW cosine + Postgres full-text (OR-query, `ts_rank_cd`), fused with **Reciprocal Rank Fusion**. ACL and metadata filters are **inside the SQL**.
4. **Re-ranking** — lexical coverage, exact-token boosts (error codes, ids), heading match, fused score; per-document diversity cap; LLM re-ranker available.
5. **Context construction** — numbered sources in delimiters, token budget, near-duplicate removal, indirect-injection neutralisation.
6. **Generation** — intent-specific prompts (answer / troubleshoot / summarize); confidential sources force private models.
7. **Grounding** — citation verification strips non-existent `[n]`, measures citation coverage; the validation agent checks faithfulness and triggers one strict regeneration; low confidence is flagged, not hidden.

## 10. LangGraph design

`router → {rag_agent | sql_agent | tool_agent} → (rag_agent → tool_agent when troubleshooting a named service) → response_agent → validation_agent → (retry once) → finalize`.
State is a typed dict with an additive `steps` trace returned to the client. SQL
failures fall back to RAG; tool requests with nothing to call fall back to RAG.
Write tools never run inside the graph: they create `pending_actions` that an
admin approves (four-eyes: requesters cannot approve their own).

## 11. Security

* **AuthN**: JWT (HS256 pinned, iss/aud/exp/jti required), scrypt password hashes, constant-time compare, timing-safe unknown-user path, Redis token revocation.
* **AuthZ**: roles (viewer < editor < admin) + document ACLs (department + clearance) enforced in the retrieval SQL; 404 (not 403) for invisible resources; uploads only into your own departments at or below your clearance; ACL-scoped answer cache keys.
* **LLM safety**: prompt-injection scoring (block/flag), retrieved-text neutralisation, delimited sources, strict mode, system-prompt leak filter, PII/secret redaction on input and output, sensitive data routed to private models only.
* **Agents**: SQL parsed with sqlglot (single SELECT, allowlisted tables, no unknown functions, forced LIMIT) in READ ONLY transactions with a statement timeout; tool arguments re-validated with Pydantic; human approval for writes.
* **Platform**: secrets from AWS Secrets Manager via External Secrets (never in images or Git), IRSA, non-root read-only containers, NetworkPolicies, WAF, KMS everywhere, audit log of logins/questions/uploads/approvals/blocks.

## 12. Evaluation

`python -m app.evaluation.run --gate` runs the 26-case golden set through the real
API and retriever, writes `reports/eval_report.{json,md}` and fails on threshold
violations (`data/eval/thresholds.json`). Latest local run (offline model, hashing
embeddings, sample corpus — **not production metrics**):

| Metric | Value | | Metric | Value |
|---|---|---|---|---|
| retrieval recall@k | 1.0 | | faithfulness | 1.0 |
| retrieval precision@k | 0.463 | | hallucination rate | 0.0 |
| MRR | 0.972 | | refusal accuracy | 1.0 |
| nDCG@k | 0.976 | | intent accuracy | 1.0 |
| ACL leakage | 0 | | agent success rate | 1.0 |
| context relevance | 0.263 | | tool-call success | 1.0 |
| p50 / p95 / p99 latency | 12 / 20 / 50 ms | | tokens per request | ~1,370 (estimated) |

Read these honestly: the offline model is extractive, so faithfulness ≈ 1.0 by
construction; router rules were tuned on this same golden set; latency excludes any
real LLM call. The framework's value is running the same gate against hosted
models, where these numbers move. Precision@k is low by definition here (k=6 chunks,
usually one relevant document).

## 13. Deployment

* **AWS (Terraform, `infra/terraform`)**: VPC (3 AZ, isolated data subnets) · EKS + IRSA · RDS PostgreSQL 16 (pgvector, Multi-AZ in prod, managed master secret) · ElastiCache Redis (TLS + auth) · MSK (SASL/SCRAM over TLS) · S3 + KMS · ECR (immutable, scan on push) · Secrets Manager · WAF · GitHub OIDC deploy role · CloudWatch alarms · Amazon Managed Prometheus · Helm add-ons (ALB controller, External Secrets, KEDA, metrics-server, kube-prometheus-stack, OpenTelemetry collector → X-Ray).
* **Kubernetes (`infra/kubernetes`)**: Kustomize base + dev/staging/prod overlays — API Deployment (startup/readiness/liveness probes, preStop drain, zero-downtime rollout), HPA, PDB, worker Deployment scaled by Kafka lag (KEDA), migration Job, ExternalSecret, ExternalName to RDS, ALB Ingress with WAF, NetworkPolicy, ServiceMonitor; dev adds in-cluster Redis and a seed Job.

## 14. CI/CD

`lint → unit tests → integration tests (+ offline GenAI eval gate) → security scan (pip-audit, gitleaks, trivy fs/IaC, kubeconform, terraform validate, tflint) → build + trivy image scan + SBOM → push to ECR → deploy dev (migrate, rollout, seed, smoke) → GenAI evaluation job in the dev cluster → deploy staging → manual approval → deploy prod`.
Production approval uses a GitHub **Environment** named `production` with required
reviewers and a wait timer; the deploy role's trust policy only accepts OIDC tokens
from that environment, so the gate cannot be bypassed from another workflow. See
[docs/phase-10-production.md](docs/phase-10-production.md).

## 15. Production considerations

* Stateless API pods; all state in Postgres/Redis/Kafka → horizontal scaling.
* Every external call bounded: DB statement/pool timeouts, Redis socket timeouts, LLM timeouts + retries + circuit breakers + fallbacks, readiness timeouts.
* Graceful degradation: Redis down → sessions served from Postgres, rate limiting fails open; LLM down → fallback chain → offline model; SQL failure → RAG.
* Pool sizing: `(pool_size + max_overflow) × pods` must stay below RDS `max_connections` (use RDS Proxy/PgBouncer beyond that).
* Cost control: per-user rate limits, answer cache, cheap models for routing/rewrite/validation, token budgets, spend alerts.
* Re-embedding on model change: embeddings are tagged with the embedder name in document metadata; switching models requires reprocessing.

## Known limitations

* **Offline model ≠ LLM.** Without API keys, answers are extracted sentences, not
  synthesis. It handles lookups, procedures and follow-ups that name a section
  ("what action items came out of it?"), but e.g. "how was it resolved?" after a
  root-cause question returns the root cause again. Hosted models don't have this limit.
* **Hashing embeddings are lexical.** Paraphrases with no shared words retrieve
  poorly; switch `EMBEDDINGS__PROVIDER=openai` (or add a sentence-transformer
  embedder) for semantic recall, then re-run the evaluation.
* **Not exercised live here:** Docker image build and the Compose/Kafka stack (no
  Docker daemon in the build environment), `terraform validate/plan` (provider
  downloads blocked), and real OpenAI/Anthropic calls (no keys). These run in CI.
* Router rules were tuned on the golden set; keep a held-out set when you extend it.

## 16. Future improvements

* Cross-encoder re-ranker (bge-reranker / Cohere Rerank) and late-interaction retrieval.
* Token streaming (SSE) end to end; the middleware is already streaming-safe.
* OIDC SSO (Okta/Azure AD) instead of local passwords; SCIM-driven groups → departments.
* Row-level security in Postgres as a second ACL layer; per-team SQL data scoping.
* Canary releases with Argo Rollouts gated on live faithfulness/latency metrics.
* Online evaluation: sample production traffic into an LLM-judge pipeline; feedback-driven regression sets.
* Connectors (Confluence, Jira, ServiceNow, Slack) with incremental sync and deletion propagation.

---

Phase-by-phase design notes, trade-offs and interview questions: [`docs/`](docs/).
