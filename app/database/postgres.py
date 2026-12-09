"""Async PostgreSQL access via SQLAlchemy 2.x + asyncpg.

One ``PostgresDatabase`` instance owns the engine (and therefore the pool)
for the whole process. It is created in the FastAPI lifespan and injected
where needed — no module-level globals.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config.settings import PostgresSettings
from app.monitoring.logging import get_logger

logger = get_logger(__name__)

_PGVECTOR_PROBE = text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')")


class PgvectorMissingError(RuntimeError):
    """Raised when the database is reachable but pgvector is not installed."""


class PostgresDatabase:
    name = "postgres"

    def __init__(self, settings: PostgresSettings, *, application_name: str) -> None:
        self._settings = settings
        self._application_name = application_name
        self._engine: AsyncEngine | None = None
        self._session_factory: async_sessionmaker[AsyncSession] | None = None

    async def connect(self) -> None:
        """Create the engine and pool. Connections are opened lazily, so the
        app can start while the DB is still booting; ``/ready`` reports it."""
        if self._engine is not None:
            return
        s = self._settings
        self._engine = create_async_engine(
            s.async_url(),
            pool_size=s.pool_size,
            max_overflow=s.max_overflow,
            pool_timeout=s.pool_timeout_s,
            pool_recycle=s.pool_recycle_s,
            pool_pre_ping=True,
            echo=s.echo_sql,
            connect_args={
                "timeout": s.connect_timeout_s,
                "server_settings": {
                    "application_name": self._application_name,
                    "statement_timeout": str(s.statement_timeout_ms),
                },
            },
        )
        self._session_factory = async_sessionmaker(
            self._engine, expire_on_commit=False, autoflush=False
        )
        logger.info(
            "postgres.engine_created",
            host=s.host,
            port=s.port,
            database=s.database,
            pool_size=s.pool_size,
        )

    async def disconnect(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            logger.info("postgres.engine_disposed")
        self._engine = None
        self._session_factory = None

    @property
    def engine(self) -> AsyncEngine:
        if self._engine is None:
            raise RuntimeError("PostgresDatabase.connect() has not been called")
        return self._engine

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Unit-of-work scope: commit on success, rollback on any exception."""
        if self._session_factory is None:
            raise RuntimeError("PostgresDatabase.connect() has not been called")
        async with self._session_factory() as session:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async def ping(self) -> None:
        """Single round-trip that proves connectivity *and* pgvector presence."""
        async with self.engine.connect() as conn:
            has_vector = (await conn.execute(_PGVECTOR_PROBE)).scalar_one()
        if self._settings.require_pgvector and not has_vector:
            raise PgvectorMissingError("pgvector extension is not installed")
