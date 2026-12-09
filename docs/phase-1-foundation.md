# Phase 1 — Foundation

Architecture, repository structure, configuration, FastAPI foundation,
PostgreSQL (+pgvector), Redis, structured logging, Docker and health checks.

---

## 1. What we are building

A production-shaped FastAPI service that every later phase plugs into:

- **Typed configuration** from environment variables, with fail-fast rules per environment.
- **Async PostgreSQL** (SQLAlchemy 2 + asyncpg) with a tuned pool, statement timeout and a pgvector check.
- **Async Redis** with timeouts and retry-with-backoff.
- **Structured JSON logging** with a per-request correlation ID on every line, including third-party logs.
- **Liveness (`/health`) and readiness (`/ready`)** probes with bounded, concurrent dependency checks.
- **Consistent error envelope** that never leaks internals.
- **Docker image + Compose stack** (API, pgvector Postgres, Redis, Kafka).
- **Tests**: hermetic unit tests and real-dependency integration tests.

## 2. How the target architecture maps to the GenAI Engineer role

| Component | Job requirement it demonstrates | Phase |
|---|---|---|
| FastAPI app factory, Pydantic, async I/O, DI | Python, FastAPI, async programming, REST, clean architecture | 1 |
| Postgres + pgvector, Redis | Vector search, databases, caching, session state | 1–4 |
| Ingestion pipeline (parse → chunk → embed → store) | Document processing, embeddings, metadata | 2 |
| Retrieval layer: hybrid search, metadata filter, rerank, query rewrite | RAG, semantic + keyword search, hallucination reduction | 3 |
| Session memory, token budgeting, summarisation | Context engineering | 4 |
| LangGraph router + RAG/SQL/Tool/Validation/Response agents | Agentic AI, multi-agent workflows, tool calling, HITL | 5 |
| LLM gateway: provider interface, routing, retries, fallback, cost | OpenAI, Anthropic, Llama, provider abstraction, structured output | 6 |
| Kafka topics, retries, idempotency, DLQ | Distributed systems, event-driven architecture | 7 |
| JWT, RBAC, document-level ACLs, PII filter, prompt guard, audit | Security for GenAI | 8 |
| Retrieval/faithfulness/latency/cost evaluation | LLM evaluation, quality gates | 9 |
| OpenTelemetry, Prometheus, Grafana, K8s, Terraform, GitHub Actions | Observability, cloud deployment, CI/CD | 10 |

## 3. Request flow in Phase 1

```
client ──► uvicorn ──► RequestContextMiddleware ──► (CORS) ──► router ──► handler
              │              │ assigns/propagates X-Request-ID           │
              │              │ binds request_id/method/path to logs      ├─ /health: static info
              │              │ logs status + latency on the way out      └─ /ready: probes Postgres
              │                                                              and Redis concurrently,
   lifespan: create Postgres engine + Redis client on startup;               each bounded by a timeout
             dispose both on shutdown (SIGTERM)                              → 200 or 503
```

## 4. File-by-file walkthrough

### `app/config/settings.py`
- `PostgresSettings` / `RedisSettings` are nested Pydantic models; `env_nested_delimiter="__"` maps `POSTGRES__HOST` onto them. Grouping keeps the settings object navigable as it grows (LLM, Kafka, auth arrive later).
- `password: SecretStr` — the value is masked in `repr`, logs and tracebacks. You must call `.get_secret_value()` deliberately.
- `async_url()` uses `URL.create(...)` instead of an f-string so a password like `p@ss:w/rd` is escaped correctly (a classic production outage cause; covered by a test).
- `_enforce_environment_rules` is a `model_validator`: outside `local`/`test` it refuses to boot without a DB password, and in `staging`/`prod` it rejects `DEBUG=true` and wildcard CORS. Misconfiguration fails at startup, not at 2 a.m.
- `get_settings()` is `lru_cache`d — env parsed once per process — but the app factory accepts an explicit `Settings`, so tests never touch the cache.

### `app/monitoring/logging.py`
- One `ProcessorFormatter` handles both structlog loggers and stdlib loggers (uvicorn, SQLAlchemy). `foreign_pre_chain` gives stdlib records the same fields, so every line is uniform JSON.
- `merge_contextvars` pulls in `request_id`, `method`, `path` bound by the middleware. Contextvars are per-asyncio-task, so concurrent requests never mix context.
- `_redact_sensitive` masks keys like `password`, `token`, `authorization` — defence in depth on top of `SecretStr`.
- uvicorn's access logger is disabled; the middleware emits a richer access line (request ID, latency, status).

### `app/core/middleware.py`
- Written as **pure ASGI** rather than `BaseHTTPMiddleware`, which buffers responses and breaks streaming — we will stream LLM tokens over SSE later.
- `_resolve_request_id` accepts an upstream `X-Request-ID` only if it matches `[A-Za-z0-9._-]{1,128}`; otherwise mints a UUID. This blocks log injection (newlines in headers).
- The ID is stored in `scope["state"]` so handlers and error responses can read `request.state.request_id`.
- `send_with_request_id` wraps `send` to capture the status code and set the response header. It *sets* rather than appends — a test caught a duplicate header when an error handler had already added it.
- `/health` and `/ready` are not access-logged unless they fail, so K8s probes every few seconds don't drown the logs.

### `app/core/exceptions.py`
- `AppError` subclasses carry `status_code` and a machine-readable `code`; handlers turn them into `{"error": {code, message, request_id, details}}`.
- Validation errors strip the submitted `input` values before echoing them — user input can contain PII.
- The catch-all handler returns a generic 500. Because Starlette runs it in `ServerErrorMiddleware` (outside our middleware), it re-attaches the request ID header itself.

### `app/core/health.py`
- `HealthCheckable` is a `Protocol`: anything with `name` and `async ping()` qualifies. Postgres and Redis implement it today; Kafka and LLM providers will later — open/closed principle.
- `_probe` wraps each `ping` in `asyncio.wait_for`; `run_health_checks` uses `asyncio.gather`, so total probe time ≈ the slowest dependency, capped at the timeout.
- Failures return only the exception **type** (`ConnectionError`), never the message (which may contain hostnames); the full error is logged server-side.

### `app/database/postgres.py`
- One engine per process, created in the lifespan. `connect()` does not open a connection — the pool is lazy — so the API can start while Postgres is still booting and simply report not-ready.
- Pool settings: `pool_pre_ping` discards dead connections after DB failover; `pool_recycle` avoids idle timeouts from NAT/RDS proxies; `pool_timeout` bounds waiting for a free connection.
- `server_settings` sets `application_name` (visible in `pg_stat_activity` — invaluable when debugging) and a server-side `statement_timeout` so runaway queries (e.g. a bad SQL-agent query in Phase 5) are killed by Postgres itself.
- `session()` is a unit-of-work context manager: commit on success, rollback on any exception (tested against a real DB).
- `ping()` runs one query that proves both connectivity and that the `vector` extension exists.

### `app/database/redis.py`
- Explicit `socket_timeout` / `socket_connect_timeout` — the redis client has no timeout by default, which turns a network partition into hung requests.
- `Retry(ExponentialBackoff(...), retries=3)` limited to connection/timeout errors: transient blips are absorbed, logic errors surface immediately.
- `aclose()` on shutdown returns pooled connections cleanly.

### `app/database/models.py`
- The declarative `Base` with a **naming convention** so Alembic generates stable, deterministic constraint names, plus a `TimestampMixin`. Tables arrive with their phases.

### `app/api/deps.py` and `app/api/health.py`
- Handlers depend on `get_readiness_checks`, not on concrete clients. Tests replace it via `app.dependency_overrides` with fakes that succeed, fail or hang.
- `/health` = liveness: never touches dependencies. If it did, a database outage would make Kubernetes restart every healthy pod — turning a partial outage into a total one.
- `/ready` = readiness: 503 when any dependency is down, so the pod is removed from load-balancing but not killed.

### `app/main.py`
- `create_app(settings)` factory + `uvicorn --factory`: no import-time side effects, multiple app instances in tests.
- `lifespan` owns resource lifetimes and tears down in reverse order inside nested `try/finally`, so a failure closing Redis still disposes the Postgres pool.
- Docs/OpenAPI are disabled in `prod`.
- Middleware order matters: Starlette wraps in reverse registration order, so `RequestContextMiddleware` (added last) is outermost and sees every request, including CORS preflights.

### `infra/docker/Dockerfile`
- Multi-stage: dependencies installed into a venv in the builder; runtime image gets only the venv and `app/` — no compilers, smaller attack surface.
- `requirements.txt` copied before source so the dependency layer stays cached across code changes.
- Runs as UID 10001 (non-root); exec-form `CMD` so uvicorn is PID 1 and receives SIGTERM; `--timeout-graceful-shutdown 20` lets in-flight requests finish within the K8s termination grace period.

### `docker-compose.yml`
- `pgvector/pgvector:pg16` with an init script enabling `vector` and `pg_trgm` (trigram matching for hybrid search later).
- `${VAR:?message}` makes Compose refuse to start without passwords — no silently password-less Redis.
- `depends_on: condition: service_healthy` waits for real health, not just container start.
- Kafka runs in **KRaft** mode (no ZooKeeper) with separate internal/external listeners so both containers (`kafka:29092`) and your laptop (`localhost:9092`) can connect. Auto topic creation is off: topics are created explicitly in Phase 7.

## 5. Why this is production-appropriate

- **Fail fast on bad config, fail soft on missing dependencies**: invalid settings stop boot; unavailable DB/Redis only mark the pod not-ready.
- **Every I/O path is bounded** by a timeout (connect, statement, socket, pool wait, readiness probe).
- **Observability from day one**: correlation IDs, structured logs, uniform format — ready to plug into OpenTelemetry in Phase 10.
- **Security hygiene**: secrets as `SecretStr`, log redaction, no internal error leakage, non-root container, required secrets in Compose.
- **Testability via DI**: no globals; dependencies are swapped per test.

## 6. Alternatives and trade-offs

| Decision | Alternative | Why this choice |
|---|---|---|
| pgvector in Postgres | Pinecone, Weaviate, Qdrant, OpenSearch | One system for metadata, ACL filters and vectors; transactional consistency; SQL joins for document-level RBAC. Dedicated vector DBs win at ~50M+ vectors or very high QPS. |
| SQLAlchemy 2 async + asyncpg | Raw asyncpg, SQLModel, Tortoise | Mature ORM + Alembic migrations, while still allowing raw SQL for vector queries. Raw asyncpg is faster but loses the unit-of-work and migration tooling. |
| structlog | stdlib `logging` + JSON formatter, loguru | Contextvar binding and processor pipelines are first-class; integrates with stdlib loggers. |
| Pure ASGI middleware | `BaseHTTPMiddleware` | Supports streaming responses and avoids per-request task overhead; slightly more code. |
| Lazy pool + readiness | Fail startup if DB unreachable | Avoids CrashLoopBackOff storms during DB maintenance; K8s handles traffic via readiness. |
| Kafka (KRaft) | Redis Streams, RabbitMQ, SQS | Durable replayable log, consumer groups, DLQ patterns at scale; on AWS maps to MSK. Heavier to operate than SQS. |
| `requirements.txt` pins | Poetry / uv lockfiles | Simplest for Docker layer caching; `uv` is a good upgrade later for speed and hashes. |

## 7. Commands

```bash
# setup
python3.11 -m venv .venv && source .venv/bin/activate
make install
cp .env.example .env

# dependencies
docker compose up -d postgres redis

# quality gates
make lint          # ruff check + format check
make typecheck     # mypy --strict
make test-unit     # hermetic, no services needed
make test-integration   # real Postgres + pgvector + Redis

# run
make run           # local reload
docker compose up -d --build   # full stack in containers
```

## 8. Expected output (captured from a real run of this code)

Tests:

```
20 passed in 0.81s        # 16 unit + 4 integration
All checks passed!        # ruff
Success: no issues found in 17 source files   # mypy --strict
```

`curl -i localhost:8000/health -H 'X-Request-ID: demo-001'`

```
HTTP/1.1 200 OK
x-request-id: demo-001
{"status":"ok","service":"enterprise-genai-assistant","version":"0.1.0","environment":"local","timestamp":"..."}
```

`curl localhost:8000/ready` — all up:

```json
{"status":"ready","checks":[
  {"name":"postgres","status":"up","latency_ms":10.31,"error":null},
  {"name":"redis","status":"up","latency_ms":1.83,"error":null}]}
```

After stopping Redis (HTTP 503):

```json
{"status":"not_ready","checks":[
  {"name":"postgres","status":"up","latency_ms":3.08,"error":null},
  {"name":"redis","status":"down","latency_ms":705.2,"error":"ConnectionError"}]}
```

Restarting Redis returns `/ready` to 200 without restarting the API.

A log line for that failed probe:

```json
{"status_code": 503, "duration_ms": 707.56, "event": "request.completed", "path": "/ready",
 "request_id": "caf0e372...", "method": "GET", "level": "info", "logger": "app.http",
 "timestamp": "2026-10-06T02:53:40.397718Z", "service": "enterprise-genai-assistant",
 "env": "local", "version": "0.1.0"}
```

## 9. Interview questions from this phase

1. **What's the difference between liveness and readiness probes? Why shouldn't liveness check the database?** Liveness restarts the container; readiness removes it from the Service. Checking the DB in liveness turns a DB blip into a fleet-wide restart storm.
2. **Why `async` everywhere — and when does it *not* help?** Async helps I/O-bound work (DB, Redis, LLM calls). CPU-bound work (PDF parsing, local embeddings) blocks the event loop and belongs in a thread/process pool or a Kafka worker.
3. **How do you size a SQLAlchemy pool?** `(pool_size + max_overflow) × replicas × workers` must stay under Postgres `max_connections`; beyond that, add PgBouncer/RDS Proxy.
4. **What does `pool_pre_ping` cost and why use it?** One lightweight round-trip on checkout; it prevents errors from stale connections after failover or idle timeouts.
5. **How do you propagate a correlation ID across async code?** `contextvars` (task-local), bound in middleware, merged into every log line; later replaced/augmented by OpenTelemetry trace IDs and propagated to Kafka headers.
6. **Why validate an incoming `X-Request-ID`?** Untrusted header values in logs enable log injection and log-forging.
7. **Why is `BaseHTTPMiddleware` a problem for an LLM streaming API?** It buffers/wraps the response stream and has known issues with streaming and contextvars; pure ASGI middleware doesn't.
8. **How do you keep secrets out of code and logs?** Env vars sourced from Secrets Manager/K8s Secrets, `SecretStr`, log redaction processors, no secrets in images, required-var checks.
9. **Why pgvector instead of a dedicated vector database?** Co-located metadata and ACL filtering, transactions, operational simplicity; discuss the scale point where you'd move.
10. **How does graceful shutdown work in Kubernetes for this app?** SIGTERM → uvicorn stops accepting, finishes in-flight requests within the timeout → lifespan closes pools; readiness should fail first so the load balancer drains.
11. **Why an app factory instead of a module-level `app`?** No import-time side effects; per-test configuration; multiple instances.
12. **How would you make config errors impossible to deploy?** Typed settings with validators that fail at boot, plus a CI step that instantiates settings for each environment.

## Next: Phase 2 — Document ingestion

Loaders and parsers (PDF, TXT, Markdown, DOCX), cleaning, structure-aware chunking,
metadata extraction (department, security level), embeddings and pgvector storage,
with Alembic migrations for `documents` and `document_chunks`.
