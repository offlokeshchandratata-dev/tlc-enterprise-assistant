"""Kafka consumer semantics without a broker: retries, idempotency, DLQ."""

from __future__ import annotations

import uuid

from app.config.settings import KafkaSettings
from app.ingestion.pipeline import IngestionResult
from app.messaging.events import EventEnvelope
from app.messaging.kafka_consumer import DocumentEventHandler
from tests.fakes import no_sleep

S = KafkaSettings(max_attempts=3, retry_backoff_s=0)


class Publisher:
    def __init__(self) -> None:
        self.sent: list[tuple[str, EventEnvelope]] = []

    async def publish(self, topic: str, event: EventEnvelope, *, key: str | None = None) -> None:
        self.sent.append((topic, event))

    def topics(self) -> list[str]:
        return [t for t, _ in self.sent]


class Idempotency:
    def __init__(self) -> None:
        self.ids: set[str] = set()

    async def seen(self, event_id: str) -> bool:
        return event_id in self.ids

    async def mark(self, event_id: str, topic: str) -> None:
        self.ids.add(event_id)


def _event(doc: uuid.UUID) -> bytes:
    return EventEnvelope(type="document.uploaded", payload={"document_id": str(doc)}).to_bytes()


def _handler(process: object, pub: Publisher, idem: Idempotency) -> DocumentEventHandler:
    return DocumentEventHandler(
        process=process,  # type: ignore[arg-type]
        publisher=pub,
        idempotency=idem,
        settings=S,
        sleep=no_sleep,
    )


async def test_success_publishes_processed_and_embedding_events() -> None:
    doc = uuid.uuid4()

    async def process(d: uuid.UUID) -> IngestionResult:
        return IngestionResult(d, "ready", 7)

    pub, idem = Publisher(), Idempotency()
    assert (
        await _handler(process, pub, idem).handle(_event(doc), "document.uploaded") == "processed"
    )
    assert pub.topics() == ["document.processed", "embedding.created"]
    assert pub.sent[0][1].payload == {"document_id": str(doc), "chunk_count": 7}


async def test_redelivered_event_is_processed_once() -> None:
    calls = 0

    async def process(d: uuid.UUID) -> IngestionResult:
        nonlocal calls
        calls += 1
        return IngestionResult(d, "ready", 1)

    pub, idem = Publisher(), Idempotency()
    handler = _handler(process, pub, idem)
    raw = _event(uuid.uuid4())
    assert await handler.handle(raw, "t") == "processed"
    assert await handler.handle(raw, "t") == "duplicate"
    assert calls == 1


async def test_transient_failure_is_retried_then_succeeds() -> None:
    attempts = 0

    async def process(d: uuid.UUID) -> IngestionResult:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise ConnectionError("db blip")
        return IngestionResult(d, "ready", 2)

    pub, idem = Publisher(), Idempotency()
    assert await _handler(process, pub, idem).handle(_event(uuid.uuid4()), "t") == "processed"
    assert attempts == 3


async def test_exhausted_retries_go_to_failed_topic_and_dlq() -> None:
    async def process(d: uuid.UUID) -> IngestionResult:
        raise ConnectionError("still down")

    pub, idem = Publisher(), Idempotency()
    assert await _handler(process, pub, idem).handle(_event(uuid.uuid4()), "t") == "failed"
    assert pub.topics() == ["document.failed", "document.dlq"]
    assert "still down" in pub.sent[1][1].payload["reason"]
    assert len(idem.ids) == 1  # not retried forever on redelivery


async def test_poison_message_goes_straight_to_dlq() -> None:
    async def process(d: uuid.UUID) -> IngestionResult:
        raise AssertionError("must not be called")

    pub, idem = Publisher(), Idempotency()
    assert await _handler(process, pub, idem).handle(b"{not json", "t") == "poison"
    assert pub.topics() == ["document.dlq"]
