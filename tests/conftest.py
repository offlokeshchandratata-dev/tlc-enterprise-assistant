from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config.settings import Environment, Settings
from app.main import create_app


@pytest.fixture
def settings() -> Settings:
    # Explicit values, independent of any developer .env file.
    return Settings(
        _env_file=None,
        environment=Environment.TEST,
        log_json=True,
        log_level="WARNING",
        readiness_timeout_s=0.5,
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    # Entering the context runs the lifespan (engine/pool creation is lazy,
    # so no real database is needed for unit tests).
    with TestClient(app) as test_client:
        yield test_client
