from __future__ import annotations

import json
import logging

import pytest
import structlog

from app.monitoring.logging import configure_logging, get_logger


def test_json_logs_include_context_and_redact_secrets(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(
        level="INFO", json_logs=True, service="svc", environment="test", version="9.9.9"
    )
    structlog.contextvars.bind_contextvars(request_id="req-1")
    try:
        get_logger("t").info("user.login", user="alice", password="hunter2")
    finally:
        structlog.contextvars.clear_contextvars()

    line = capsys.readouterr().out.strip().splitlines()[-1]
    record = json.loads(line)
    assert record["event"] == "user.login"
    assert record["request_id"] == "req-1"
    assert record["service"] == "svc"
    assert record["level"] == "info"
    assert record["password"] == "***REDACTED***"
    assert "hunter2" not in line


def test_stdlib_loggers_are_rendered_as_json(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(level="INFO", json_logs=True, service="svc", environment="test", version="1")
    logging.getLogger("third.party").warning("hello %s", "world")
    record = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert record["event"] == "hello world"
    assert record["logger"] == "third.party"
