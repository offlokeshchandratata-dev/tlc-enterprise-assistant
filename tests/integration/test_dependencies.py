"""Integration tests against real PostgreSQL (with pgvector) and Redis."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config.settings import Settings
from app.database.postgres import PostgresDatabase
from app.database.redis import RedisClient
from app.main import create_app

pytestmark = pytest.mark.integration


async def test_postgres_session_roundtrip_and_pgvector(postgres: PostgresDatabase) -> None:
    async with postgres.session() as session:
        distance = (
            await session.execute(text("SELECT '[1,0,0]'::vector <=> '[0,1,0]'::vector"))
        ).scalar_one()
    assert distance == pytest.approx(1.0)  # cosine distance of orthogonal vectors


async def test_postgres_session_rolls_back_on_error(postgres: PostgresDatabase) -> None:
    async with postgres.session() as s:
        await s.execute(text("CREATE TABLE IF NOT EXISTS itest_rollback_probe (v int)"))
        await s.execute(text("TRUNCATE itest_rollback_probe"))
    try:
        with pytest.raises(RuntimeError):
            async with postgres.session() as s:
                await s.execute(text("INSERT INTO itest_rollback_probe VALUES (1)"))
                raise RuntimeError("force rollback")
        async with postgres.session() as s:
            count = (
                await s.execute(text("SELECT count(*) FROM itest_rollback_probe"))
            ).scalar_one()
        assert count == 0
    finally:
        async with postgres.session() as s:
            await s.execute(text("DROP TABLE IF EXISTS itest_rollback_probe"))


async def test_redis_set_get_with_ttl(redis: RedisClient) -> None:
    key = "itest:phase1"
    await redis.client.set(key, "value", ex=redis.default_ttl_s)
    assert await redis.client.get(key) == "value"
    assert 0 < await redis.client.ttl(key) <= redis.default_ttl_s
    await redis.client.delete(key)


def test_ready_endpoint_against_live_services(
    live_settings: Settings, postgres: PostgresDatabase, redis: RedisClient
) -> None:
    with TestClient(create_app(live_settings)) as client:
        resp = client.get("/ready")
    assert resp.status_code == 200, resp.text
    assert {c["name"] for c in resp.json()["checks"]} == {"postgres", "redis"}
