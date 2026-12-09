# Phase 7 — Kafka and asynchronous processing

## 1. What we built

```
API ── document.uploaded ─► [document.uploaded] ─► worker (consumer group "ingestion-workers")
                                                      │ idempotency check (processed_events)
                                                      │ process with retries + backoff
                                     ┌────────────────┴───────────────┐
                              success│                                │permanent failure / poison
                [document.processed] + [embedding.created]   [document.failed] + [document.dlq]
                                     │
                          bump corpus version (invalidates answer cache)
```

## 2. Files

`app/messaging/events.py` (envelope), `kafka_producer.py`, `kafka_consumer.py`
(`DocumentEventHandler` + `KafkaDocumentConsumer`), `topics.py`,
`app/workers/ingestion_worker.py`, `app/database/models.py` (`ProcessedEvent`).

## 3. Key code explained

* **Envelope** — `event_id`, `type`, `version`, `occurred_at`, `attempt`,
  `request_id` (HTTP → worker log correlation), `payload`.
* **Producer** — `enable_idempotence=True`, `acks="all"`, keyed by document id
  (per-document ordering on one partition).
* **Consumer** — `enable_auto_commit=False`; the offset is committed only after the
  outcome is durable. A crash before commit → redelivery → idempotency check skips it.
* **Handler** (broker-independent, unit-tested):
  1. unparseable → DLQ immediately (poison message);
  2. `event_id` already processed → skip;
  3. up to `max_attempts` with exponential backoff for transient errors;
  4. success → `document.processed` + `embedding.created`;
  5. exhausted retries or document failure → `document.failed` + DLQ (original + reason);
  6. record `event_id` either way, so a poison/failed event isn't retried forever.
* **Topics** are created explicitly (`auto.create.topics.enable=false`); the DLQ
  keeps 14 days for investigation and replay.
* **Security** — `KafkaSettings.client_kwargs()` supports `SASL_SSL` + SCRAM for MSK.
* **Graceful shutdown** — SIGTERM sets a stop flag; the current message finishes
  and commits; Kubernetes gives workers 120s.
* **Local fallback** — with `KAFKA__ENABLED=false` the API processes uploads as a
  background task, so development needs no broker.

## 4. Why production-appropriate

Uploads return in milliseconds regardless of document size; ingestion scales
independently (KEDA on consumer lag); at-least-once delivery + idempotent
processing yields effectively-once results; failures are visible and replayable.

## 5. Alternatives and trade-offs

| Decision | Alternative | Trade-off |
|---|---|---|
| Kafka/MSK | SQS + Lambda, Redis Streams, RabbitMQ, Celery | SQS is simpler/cheaper for one queue; Kafka adds replay, fan-out, ordering and multiple consumer groups (eval, analytics) |
| In-process retries then DLQ | Retry topics with delays (retry-5m, retry-1h) | Retry topics avoid blocking a partition during long backoffs; more topics to operate |
| Idempotency table | Kafka transactions (exactly-once) | EOS covers Kafka-to-Kafka; our side effects are in Postgres, so DB-side idempotency is what matters |
| Key by document id | Round-robin | Keys preserve per-document order; hot keys can skew partitions |

## 6. Commands

```bash
docker compose up -d kafka && KAFKA__ENABLED=true make run   # API publishes
KAFKA__ENABLED=true make worker                              # consumer
pytest tests/unit/test_kafka_handler.py -q
```

## 7. Expected output (real, unit tests)

```
test_success_publishes_processed_and_embedding_events  PASSED  ['document.processed', 'embedding.created']
test_redelivered_event_is_processed_once               PASSED  'processed' then 'duplicate', 1 call
test_transient_failure_is_retried_then_succeeds        PASSED  3 attempts
test_exhausted_retries_go_to_failed_topic_and_dlq      PASSED  ['document.failed', 'document.dlq']
test_poison_message_goes_straight_to_dlq               PASSED  ['document.dlq']
```

Note: the handler is tested without a broker; the Docker Compose stack runs a real
single-node Kafka for end-to-end use. This workspace had no Docker daemon, so the
live broker path was not exercised here — run `docker compose up` to do so.

## 8. Interview questions

1. **At-least-once vs exactly-once?** Kafka gives at-least-once to consumers in practice; make processing idempotent (event ids, deterministic upserts) for effectively-once.
2. **When do you commit offsets?** After the side effects are durable; never before.
3. **What's a poison message and how do you handle it?** A message that always fails; detect (parse failure or retries exhausted), send to DLQ with context, keep the partition moving.
4. **How do you scale consumers?** Up to one per partition; scale on lag (KEDA); choose partition count for peak parallelism.
5. **How do you guarantee ordering?** Per key within a partition; key by the entity whose order matters.
6. **How do you evolve event schemas?** Versioned envelopes, backward-compatible changes, schema registry for strict contracts.
7. **What does `acks=all` + idempotent producer give you?** No loss on leader failover (with min.insync.replicas ≥ 2) and no duplicates from producer retries.
