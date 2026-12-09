"""Kafka producer.

* ``enable_idempotence=True`` + ``acks="all"``: the broker de-duplicates
  producer retries and only acknowledges once all in-sync replicas have the
  record — no lost or duplicated events from the producer side.
* Events are keyed by document id so all events for one document land on the
  same partition and are consumed in order.
"""

from __future__ import annotations

from typing import Protocol

from aiokafka import AIOKafkaProducer

from app.config.settings import KafkaSettings
from app.messaging.events import EventEnvelope
from app.monitoring import metrics
from app.monitoring.logging import get_logger

logger = get_logger(__name__)


class EventPublisher(Protocol):
    async def publish(
        self, topic: str, event: EventEnvelope, *, key: str | None = None
    ) -> None: ...


class KafkaEventProducer:
    name = "kafka"

    def __init__(self, settings: KafkaSettings) -> None:
        self._s = settings
        self._producer: AIOKafkaProducer | None = None

    async def start(self) -> None:
        self._producer = AIOKafkaProducer(
            **self._s.client_kwargs(),
            client_id=self._s.client_id,
            enable_idempotence=True,
            acks="all",
            linger_ms=5,
            request_timeout_ms=10_000,
        )
        await self._producer.start()
        logger.info("kafka.producer_started", bootstrap=self._s.bootstrap_servers)

    async def stop(self) -> None:
        if self._producer is not None:
            await self._producer.stop()  # flushes pending records
            self._producer = None

    async def publish(self, topic: str, event: EventEnvelope, *, key: str | None = None) -> None:
        if self._producer is None:
            raise RuntimeError("producer not started")
        await self._producer.send_and_wait(
            topic, value=event.to_bytes(), key=key.encode() if key else None
        )
        metrics.KAFKA_EVENTS.labels(topic, "published").inc()

    async def ping(self) -> None:
        if self._producer is None:
            raise RuntimeError("producer not started")
        await self._producer.partitions_for(self._s.topic_document_uploaded)
