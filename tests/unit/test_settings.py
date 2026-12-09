from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config.settings import Environment, Settings


def test_nested_env_vars_are_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES__HOST", "db.internal")
    monkeypatch.setenv("POSTGRES__PORT", "6543")
    monkeypatch.setenv("REDIS__DB", "3")
    s = Settings(_env_file=None)
    assert s.postgres.host == "db.internal"
    assert s.postgres.port == 6543
    assert s.redis.db == 3


def test_password_is_secret_and_url_escapes_special_chars() -> None:
    s = Settings(_env_file=None, postgres={"password": "p@ss:w/rd"})
    assert "p@ss" not in repr(s.postgres)
    url = s.postgres.async_url()
    assert url.drivername == "postgresql+asyncpg"
    assert url.password == "p@ss:w/rd"
    assert "p%40ss%3Aw%2Frd" in url.render_as_string(hide_password=False)


def test_non_local_env_requires_db_password() -> None:
    with pytest.raises(ValidationError, match="POSTGRES__PASSWORD"):
        Settings(_env_file=None, environment=Environment.DEV)


def test_prod_rejects_debug_and_wildcard_cors() -> None:
    with pytest.raises(ValidationError) as exc:
        Settings(
            _env_file=None,
            environment=Environment.PROD,
            debug=True,
            cors_allow_origins=["*"],
            postgres={"password": "x"},
        )
    message = str(exc.value)
    assert "DEBUG" in message and "CORS" in message


def test_non_local_env_requires_strong_jwt_secret() -> None:
    with pytest.raises(ValidationError, match="AUTH__JWT_SECRET"):
        Settings(_env_file=None, environment=Environment.DEV, postgres={"password": "x"})


def test_docs_disabled_in_prod() -> None:
    s = Settings(
        _env_file=None,
        environment=Environment.PROD,
        postgres={"password": "x"},
        auth={"jwt_secret": "s" * 40},
    )
    assert s.docs_enabled is False
    assert s.is_production_like is True
