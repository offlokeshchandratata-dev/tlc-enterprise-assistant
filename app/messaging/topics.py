"""Explicit topic management (auto-creation is disabled on the broker so
partition counts and retention are deliberate, reviewed decisions)."""

from __future__ import annotations

import contextlib

from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from aiokafka.errors import TopicAlreadyExistsError

from app.config.settings import KafkaSettings
from app.monitoring.logging import get_logger

logger = get_logger(__name__)


async def ensure_topics(
    settings: KafkaSettings, *, partitions: int = 6, replication: int = 1
) -> None:
    topics = [
        settings.topic_document_uploaded,
        settings.topic_document_processed,
        settings.topic_document_failed,
        settings.topic_embedding_created,
        settings.topic_dead_letter,
    ]
    admin = AIOKafkaAdminClient(**settings.client_kwargs())
    await admin.start()
    try:
        existing = set(await admin.list_topics())
        missing = [
            NewTopic(
                name=t,
                num_partitions=partitions,
                replication_factor=replication,
                # The DLQ keeps messages for 14 days for investigation/replay.
                topic_configs={"retention.ms": str(14 * 24 * 3600 * 1000)}
                if t == settings.topic_dead_letter
                else {},
            )
            for t in topics
            if t not in existing
        ]
        if missing:
            # Another worker may create them concurrently; that's fine.
            with contextlib.suppress(TopicAlreadyExistsError):
                await admin.create_topics(missing)
            logger.info("kafka.topics_created", topics=[t.name for t in missing])
    finally:
        await admin.close()
