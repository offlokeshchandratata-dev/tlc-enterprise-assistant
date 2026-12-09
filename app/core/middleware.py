"""Pure-ASGI request context middleware.

Responsibilities:
* assign/propagate a correlation ID (``X-Request-ID``)
* bind request-scoped fields into structlog contextvars
* emit one structured access log line per request with latency

Written as raw ASGI instead of ``BaseHTTPMiddleware`` because the latter
buffers responses and breaks streaming (we will stream LLM tokens later).
"""

from __future__ import annotations

import re
import time
import uuid

import structlog
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.monitoring import metrics
from app.monitoring.logging import get_logger

REQUEST_ID_HEADER = "X-Request-ID"
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._\-]{1,128}$")
_QUIET_PATHS = frozenset({"/health", "/ready"})

logger = get_logger("app.http")


def _resolve_request_id(incoming: str | None) -> str:
    # Accept an upstream ID (gateway, client) only if it is safe to log;
    # otherwise mint our own to prevent log-injection via the header.
    if incoming and _VALID_REQUEST_ID.match(incoming):
        return incoming
    return uuid.uuid4().hex


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _resolve_request_id(Headers(scope=scope).get(REQUEST_ID_HEADER))
        # Exposed as request.state.request_id for handlers and error envelopes.
        scope.setdefault("state", {})["request_id"] = request_id

        path: str = scope["path"]
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            request_id=request_id, method=scope["method"], path=path
        )

        status_code = 500
        started = time.perf_counter()

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                # Set (not append): error handlers may already have added it.
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            logger.exception("request.failed")
            raise
        finally:
            elapsed = time.perf_counter() - started
            duration_ms = round(elapsed * 1000, 2)
            # Label by route *template* (/sessions/{session_id}), never the raw
            # path, to keep metric cardinality bounded.
            route = getattr(scope.get("route"), "path", None) or "unmatched"
            metrics.HTTP_REQUESTS.labels(scope["method"], route, f"{status_code // 100}xx").inc()
            metrics.HTTP_LATENCY.labels(scope["method"], route).observe(elapsed)
            if path not in _QUIET_PATHS or status_code >= 400:
                logger.info("request.completed", status_code=status_code, duration_ms=duration_ms)
            structlog.contextvars.clear_contextvars()
