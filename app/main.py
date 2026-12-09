"""Application factory and lifespan.

Run with:  uvicorn app.main:create_app --factory
The factory pattern keeps import side-effect free and lets tests build an
app with custom settings and fake dependencies.
"""

from __future__ import annotations

import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    # Run directly as a file (e.g. VS Code's Run button): make the project root
    # importable so `from app ...` works, instead of the app/ folder itself.
    _app_dir = str(Path(__file__).resolve().parent)
    sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != Path(_app_dir)]
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app import __version__
from app.api import actions, admin, auth, chat, documents, feedback, sessions
from app.api.health import router as health_router
from app.config.settings import Settings, get_settings
from app.core.container import Container
from app.core.exceptions import register_exception_handlers
from app.core.middleware import REQUEST_ID_HEADER, RequestContextMiddleware
from app.database.postgres import PostgresDatabase
from app.database.redis import RedisClient
from app.messaging.kafka_producer import KafkaEventProducer
from app.monitoring.logging import configure_logging, get_logger
from app.monitoring.tracing import configure_tracing

logger = get_logger(__name__)
UI_FILE = Path(__file__).resolve().parent / "ui" / "index.html"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    postgres = PostgresDatabase(settings.postgres, application_name=settings.app_name)
    redis = RedisClient(settings.redis)
    await postgres.connect()
    await redis.connect()
    app.state.postgres = postgres
    app.state.redis = redis

    overrides = getattr(app.state, "container_overrides", {})
    container = Container.build(settings, postgres, redis, **overrides)
    if settings.kafka.enabled:
        container.producer = KafkaEventProducer(settings.kafka)
        await container.producer.start()
    app.state.container = container
    logger.info(
        "app.started",
        environment=settings.environment.value,
        llm_providers=container.gateway.configured_providers(),
        embedder=container.embedder.name,
        kafka=settings.kafka.enabled,
    )
    try:
        yield
    finally:
        try:
            await container.aclose()
            await redis.disconnect()
        finally:
            await postgres.disconnect()
        logger.info("app.stopped")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(
        level=settings.log_level,
        json_logs=settings.log_json,
        service=settings.app_name,
        environment=settings.environment.value,
        version=__version__,
    )

    app = FastAPI(
        title="TLC Enterprise Assistant",
        version=__version__,
        lifespan=lifespan,
        debug=settings.debug,
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
    )
    app.state.settings = settings

    # Starlette wraps middleware in reverse order of registration, so the
    # request-context middleware (added last) is outermost and sees everything.
    if settings.cors_allow_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_allow_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=[REQUEST_ID_HEADER],
        )
    app.add_middleware(RequestContextMiddleware)

    register_exception_handlers(app)
    app.include_router(health_router)
    for module in (auth, chat, sessions, documents, feedback, actions, admin):
        app.include_router(module.router)

    if settings.telemetry.metrics_enabled:

        @app.get("/metrics", include_in_schema=False)
        async def metrics_endpoint() -> Response:
            # Scraped by Prometheus inside the cluster; not exposed via ingress.
            return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse("/ui")

    @app.get("/ui", include_in_schema=False)
    async def ui() -> FileResponse:
        return FileResponse(UI_FILE, media_type="text/html")

    configure_tracing(app, settings, __version__)
    return app


if __name__ == "__main__":
    # Lets you start the server by running this file directly (e.g. VS Code's
    # Run button). Equivalent to:
    #   uvicorn app.main:create_app --factory --reload --port 8000
    import uvicorn

    project_root = str(Path(__file__).resolve().parent.parent)
    uvicorn.run(
        "app.main:create_app",
        factory=True,
        reload=True,
        host="127.0.0.1",
        port=8000,
        app_dir=project_root,
    )
