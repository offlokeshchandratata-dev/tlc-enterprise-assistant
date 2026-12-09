"""Ingestion worker process (Kafka consumer).

    python -m app.workers.ingestion_worker

Runs as its own Deployment in Kubernetes, scaled independently of the API
(e.g. by consumer lag with KEDA). Handles SIGTERM gracefully: finishes the
current message, commits, and exits.
"""

from __future__ import annotations

import asyncio
import signal

from app import __version__
from app.config.settings import get_settings
from app.database.postgres import PostgresDatabase
from app.database.redis import RedisClient
from app.ingestion.embeddings.embedder import build_embedder
from app.ingestion.pipeline import IngestionPipeline
from app.messaging.kafka_consumer import (
    DocumentEventHandler,
    IdempotencyStore,
    KafkaDocumentConsumer,
)
from app.messaging.kafka_producer import KafkaEventProducer
from app.messaging.topics import ensure_topics
from app.monitoring.logging import configure_logging, get_logger
from app.services.cache import AnswerCache

logger = get_logger("worker")


async def main() -> None:
    settings = get_settings()
    configure_logging(
        level=settings.log_level,
        json_logs=settings.log_json,
        service=f"{settings.app_name}-worker",
        environment=settings.environment.value,
        version=__version__,
    )
    db = PostgresDatabase(settings.postgres, application_name=f"{settings.app_name}-worker")
    redis = RedisClient(settings.redis)
    await db.connect()
    await redis.connect()
    embedder = build_embedder(settings.embeddings, settings.llm)
    pipeline = IngestionPipeline(db, embedder, settings.rag)
    producer = KafkaEventProducer(settings.kafka)
    cache = AnswerCache(redis, settings.rag.answer_cache_ttl_s)

    await ensure_topics(settings.kafka)
    await producer.start()
    handler = DocumentEventHandler(
        process=pipeline.process,
        publisher=producer,
        idempotency=IdempotencyStore(db),
        settings=settings.kafka,
        on_success=cache.bump_corpus_version,
    )
    consumer = KafkaDocumentConsumer(settings.kafka, handler)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, consumer.stop)

    try:
        await consumer.run()
    finally:
        await producer.stop()
        await embedder.aclose()
        await redis.disconnect()
        await db.disconnect()
        logger.info("worker.stopped")


if __name__ == "__main__":
    asyncio.run(main())
