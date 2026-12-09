from __future__ import annotations

import os

import pytest

_APP_ENV_PREFIXES = ("POSTGRES__", "REDIS__")
_APP_ENV_KEYS = {"ENVIRONMENT", "DEBUG", "LOG_LEVEL", "LOG_JSON", "CORS_ALLOW_ORIGINS"}


@pytest.fixture(autouse=True)
def _hermetic_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit tests must not depend on the developer's shell or CI env vars."""
    for key in list(os.environ):
        if key.upper().startswith(_APP_ENV_PREFIXES) or key.upper() in _APP_ENV_KEYS:
            monkeypatch.delenv(key, raising=False)
