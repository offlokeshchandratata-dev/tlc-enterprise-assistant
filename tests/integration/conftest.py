"""Shared fixtures for tests that need real PostgreSQL (+pgvector) and Redis.

Expects the schema to be migrated (``alembic upgrade head``). Seeds demo data
idempotently once per test session. Skips (not fails) when the services are
unreachable so ``pytest`` stays green on a laptop without Docker.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from app.config.settings import Environment, Settings
from app.database.postgres import PostgresDatabase
from app.database.redis import RedisClient


def live_settings_factory(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "environment": Environment.TEST,
        "log_level": "WARNING",
        "readiness_timeout_s": 3,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


@pytest.fixture(scope="session")
def seeded() -> None:
    async def _seed() -> None:
        from app.scripts.seed import seed_documents, seed_operational, seed_users

        settings = live_settings_factory()
        db = PostgresDatabase(settings.postgres, application_name="pytest-seed")
        await db.connect()
        try:
            await db.ping()
            await seed_users(db, "demo-Passw0rd!")
            await seed_operational(db)
            await seed_documents(db)
        finally:
            await db.disconnect()

    try:
        asyncio.run(_seed())
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"PostgreSQL with pgvector not available or not migrated: {exc!r}")


@pytest.fixture
def live_settings() -> Settings:
    return live_settings_factory()


@pytest.fixture
async def postgres(live_settings: Settings) -> AsyncIterator[PostgresDatabase]:
    db = PostgresDatabase(live_settings.postgres, application_name="pytest")
    await db.connect()
    try:
        await db.ping()
    except Exception as exc:  # noqa: BLE001
        await db.disconnect()
        pytest.skip(f"PostgreSQL with pgvector not available: {exc!r}")
    yield db
    await db.disconnect()


@pytest.fixture
async def redis(live_settings: Settings) -> AsyncIterator[RedisClient]:
    client = RedisClient(live_settings.redis)
    await client.connect()
    try:
        await client.ping()
    except Exception as exc:  # noqa: BLE001
        await client.disconnect()
        pytest.skip(f"Redis not available: {exc!r}")
    yield client
    await client.disconnect()
