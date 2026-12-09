"""Structured logging built on structlog + the stdlib ``logging`` module.

Every log line (ours, uvicorn's, SQLAlchemy's) goes through one formatter, so
the output is uniform JSON in containers and readable colour output locally.
Request-scoped fields (request_id, path, ...) are attached via contextvars,
which are async-safe: concurrent requests never see each other's context.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog
from structlog.types import EventDict, Processor, WrappedLogger

_SENSITIVE_KEYS = frozenset(
    {"password", "secret", "token", "api_key", "authorization", "access_token", "refresh_token"}
)
_REDACTED = "***REDACTED***"


def _redact_sensitive(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
    """Defence in depth: never let an obvious secret reach the log sink."""
    for key in list(event_dict):
        if key.lower() in _SENSITIVE_KEYS:
            event_dict[key] = _REDACTED
    # uvicorn attaches an ANSI-coloured duplicate of the message via `extra`.
    event_dict.pop("color_message", None)
    return event_dict


def _add_trace_ids(logger: WrappedLogger, method: str, event_dict: EventDict) -> EventDict:
    from app.monitoring.tracing import add_trace_ids  # local import avoids a cycle

    return add_trace_ids(logger, method, event_dict)


def _static_fields(service: str, environment: str, version: str) -> Processor:
    def processor(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
        event_dict.setdefault("service", service)
        event_dict.setdefault("env", environment)
        event_dict.setdefault("version", version)
        return event_dict

    return processor


def configure_logging(
    *, level: str, json_logs: bool, service: str, environment: str, version: str
) -> None:
    shared_processors: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.ExtraAdder(),
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _static_fields(service, environment, version),
        _add_trace_ids,
        _redact_sensitive,
    ]

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            *shared_processors,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.StackInfoRenderer(),
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    final_processors: list[Processor] = [structlog.stdlib.ProcessorFormatter.remove_processors_meta]
    if json_logs:
        final_processors += [
            structlog.processors.dict_tracebacks,
            structlog.processors.JSONRenderer(),
        ]
    else:
        final_processors.append(structlog.dev.ConsoleRenderer(colors=sys.stdout.isatty()))

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=final_processors,
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())

    # Route uvicorn through our handler; drop its access log because the
    # request middleware emits a richer structured access line.
    for name in ("uvicorn", "uvicorn.error"):
        lib_logger = logging.getLogger(name)
        lib_logger.handlers.clear()
        lib_logger.propagate = True
    access = logging.getLogger("uvicorn.access")
    access.handlers.clear()
    access.propagate = False

    # Quiet noisy libraries unless we are debugging.
    if level.upper() != "DEBUG":
        for noisy in ("sqlalchemy.engine", "asyncio", "httpx"):
            logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str | None = None, **initial_values: Any) -> structlog.stdlib.BoundLogger:
    logger: structlog.stdlib.BoundLogger = structlog.stdlib.get_logger(name)
    return logger.bind(**initial_values) if initial_values else logger
