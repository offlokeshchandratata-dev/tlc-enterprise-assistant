"""Kafka consumer for asynchronous document ingestion.

Delivery semantics: **at-least-once** delivery + **idempotent processing** =
effectively-once outcome.

Per message:
1. Parse the envelope. Unparseable (poison) → dead-letter topic immediately.
2. Idempotency: if ``event_id`` is already in ``processed_events``, skip.
3. Process with in-process retries (exponential backoff) for transient errors.
4. Success → publish ``document.processed`` + ``embedding.created``.
   Permanent failure (retries exhausted, or the pipeline marked the document
   failed) → publish ``document.failed`` and the original event + error to the
   DLQ for inspection and replay.
5. Record ``event_id`` and commit the offset *after* the work is durable. A
   crash before the commit means redelivery, which step 2 makes harmless.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from aiokafka import AIOKafkaConsumer
from pydantic import ValidationError
from sqlalchemy.dialects.postgresql import insert

from app.config.settings import KafkaSettings
from app.database.models import DocumentStatus, ProcessedEvent
from app.database.postgres import PostgresDatabase
from app.ingestion.pipeline import IngestionResult
from app.messaging.events import (
    DOCUMENT_FAILED,
    DOCUMENT_PROCESSED,
    EMBEDDING_CREATED,
    EventEnvelope,
)
from app.messaging.kafka_producer import EventPublisher
from app.monitoring import metrics
from app.monitoring.logging import get_logger

logger = get_logger(__name__)

ProcessFn = Callable[[uuid.UUID], Awaitable[IngestionResult]]


class IdempotencyStore:
    """Postgres-backed set of processed event ids."""

    def __init__(self, db: PostgresDatabase) -> None:
        self._db = db

    async def seen(self, event_id: str) -> bool:
        async with self._db.session() as s:
            return await s.get(ProcessedEvent, event_id) is not None

    async def mark(self, event_id: str, topic: str) -> None:
        async with self._db.session() as s:
            await s.execute(
                insert(ProcessedEvent)
                .values(event_id=event_id, topic=topic)
                .on_conflict_do_nothing()
            )


class DocumentEventHandler:
    def __init__(
        self,
        *,
        process: ProcessFn,
        publisher: EventPublisher,
        idempotency: Any,
        settings: KafkaSettings,
        on_success: Callable[[], Awaitable[None]] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._process = process
        self._publisher = publisher
        self._idem = idempotency
        self._s = settings
        self._on_success = on_success
        self._sleep = sleep

    async def handle(self, raw: bytes, topic: str) -> str:
        """Returns the outcome label (for logs/metrics/tests)."""
        try:
            event = EventEnvelope.from_bytes(raw)
            document_id = uuid.UUID(str(event.payload["document_id"]))
        except (ValidationError, KeyError, ValueError) as exc:
            await self._dead_letter(raw, topic, f"unparseable event: {exc}")
            metrics.KAFKA_EVENTS.labels(topic, "poison").inc()
            return "poison"

        if await self._idem.seen(event.event_id):
            metrics.KAFKA_EVENTS.labels(topic, "duplicate").inc()
            logger.info("kafka.duplicate_skipped", event_id=event.event_id)
            return "duplicate"

        result: IngestionResult | None = None
        error: str | None = None
        for attempt in range(1, self._s.max_attempts + 1):
            try:
                result = await self._process(document_id)
                break
            except Exception as exc:  # noqa: BLE001 - transient infra errors are retried
                error = f"{type(exc).__name__}: {exc}"[:500]
                logger.warning(
                    "kafka.process_retry",
                    event_id=event.event_id,
                    attempt=attempt,
                    error=error,
                )
                if attempt < self._s.max_attempts:
                    await self._sleep(self._s.retry_backoff_s * 2 ** (attempt - 1))

        key = str(document_id)
        if result is not None and result.status == DocumentStatus.READY.value:
            await self._publisher.publish(
                self._s.topic_document_processed,
                EventEnvelope(
                    type=DOCUMENT_PROCESSED,
                    request_id=event.request_id,
                    payload={"document_id": key, "chunk_count": result.chunk_count},
                ),
                key=key,
            )
            await self._publisher.publish(
                self._s.topic_embedding_created,
                EventEnvelope(
                    type=EMBEDDING_CREATED,
                    request_id=event.request_id,
                    payload={"document_id": key, "vectors": result.chunk_count},
                ),
                key=key,
            )
            outcome = "processed"
            if self._on_success is not None:
                await self._on_success()
        else:
            reason = (result.error if result else error) or "unknown error"
            await self._publisher.publish(
                self._s.topic_document_failed,
                EventEnvelope(
                    type=DOCUMENT_FAILED,
                    request_id=event.request_id,
                    payload={"document_id": key, "error": reason},
                ),
                key=key,
            )
            await self._dead_letter(raw, topic, reason)
            outcome = "failed"

        await self._idem.mark(event.event_id, topic)
        metrics.KAFKA_EVENTS.labels(topic, outcome).inc()
        return outcome

    async def _dead_letter(self, raw: bytes, topic: str, reason: str) -> None:
        await self._publisher.publish(
            self._s.topic_dead_letter,
            EventEnvelope(
                type="dead_letter",
                payload={
                    "source_topic": topic,
                    "reason": reason,
                    "original": raw.decode(errors="replace")[:10_000],
                },
            ),
        )


class KafkaDocumentConsumer:
    def __init__(self, settings: KafkaSettings, handler: DocumentEventHandler) -> None:
        self._s = settings
        self._handler = handler
        self._consumer: AIOKafkaConsumer | None = None
        self._stopping = asyncio.Event()

    async def run(self) -> None:
        self._consumer = AIOKafkaConsumer(
            self._s.topic_document_uploaded,
            **self._s.client_kwargs(),
            group_id=self._s.consumer_group,
            client_id=f"{self._s.client_id}-worker",
            enable_auto_commit=False,  # commit only after processing is durable
            auto_offset_reset="earliest",
            max_poll_records=10,
            max_poll_interval_ms=600_000,  # big documents can take minutes to embed
        )
        await self._consumer.start()
        logger.info("kafka.consumer_started", topic=self._s.topic_document_uploaded)
        try:
            while not self._stopping.is_set():
                batch = await self._consumer.getmany(timeout_ms=1000)
                for _tp, messages in batch.items():
                    for msg in messages:
                        outcome = await self._handler.handle(msg.value, msg.topic)
                        logger.info(
                            "kafka.message_handled",
                            outcome=outcome,
                            partition=msg.partition,
                            offset=msg.offset,
                        )
                        await self._consumer.commit()
        finally:
            await self._consumer.stop()

    def stop(self) -> None:
        self._stopping.set()
