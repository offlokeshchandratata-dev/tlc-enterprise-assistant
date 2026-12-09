from __future__ import annotations

import asyncio

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import get_readiness_checks
from app.core.health import HealthCheckable


class FakeCheck:
    def __init__(self, name: str, *, fail: bool = False, delay_s: float = 0.0) -> None:
        self._name = name
        self._fail = fail
        self._delay_s = delay_s

    @property
    def name(self) -> str:
        return self._name

    async def ping(self) -> None:
        if self._delay_s:
            await asyncio.sleep(self._delay_s)
        if self._fail:
            raise ConnectionRefusedError("boom: secret-host:5432")


def _override(app: FastAPI, checks: list[HealthCheckable]) -> None:
    app.dependency_overrides[get_readiness_checks] = lambda: checks


def test_fake_check_satisfies_protocol() -> None:
    assert isinstance(FakeCheck("x"), HealthCheckable)


def test_health_is_always_ok_and_has_request_id(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["environment"] == "test"
    assert resp.headers["X-Request-ID"]


def test_incoming_request_id_is_propagated(client: TestClient) -> None:
    resp = client.get("/health", headers={"X-Request-ID": "trace-abc_123"})
    assert resp.headers["X-Request-ID"] == "trace-abc_123"


def test_unsafe_request_id_is_replaced(client: TestClient) -> None:
    resp = client.get("/health", headers={"X-Request-ID": "bad\nvalue injected"})
    assert resp.headers["X-Request-ID"] != "bad\nvalue injected"
    assert len(resp.headers["X-Request-ID"]) == 32


def test_ready_when_all_dependencies_up(app: FastAPI, client: TestClient) -> None:
    _override(app, [FakeCheck("postgres"), FakeCheck("redis")])
    resp = client.get("/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ready"
    assert {c["name"]: c["status"] for c in body["checks"]} == {"postgres": "up", "redis": "up"}


def test_not_ready_returns_503_without_leaking_details(app: FastAPI, client: TestClient) -> None:
    _override(app, [FakeCheck("postgres", fail=True), FakeCheck("redis")])
    resp = client.get("/ready")
    assert resp.status_code == 503
    pg = next(c for c in resp.json()["checks"] if c["name"] == "postgres")
    assert pg["status"] == "down"
    assert pg["error"] == "ConnectionRefusedError"
    assert "secret-host" not in resp.text


def test_slow_dependency_times_out(app: FastAPI, client: TestClient) -> None:
    _override(app, [FakeCheck("redis", delay_s=5)])
    resp = client.get("/ready")  # readiness_timeout_s=0.5 in test settings
    assert resp.status_code == 503
    assert resp.json()["checks"][0]["error"].startswith("timeout")


def test_unknown_route_uses_error_envelope(client: TestClient) -> None:
    resp = client.get("/nope")
    assert resp.status_code == 404
    err = resp.json()["error"]
    assert err["code"] == "http_error"
    assert err["request_id"] == resp.headers["X-Request-ID"]


def test_unhandled_exception_returns_generic_500(app: FastAPI) -> None:
    @app.get("/explode")
    async def explode() -> None:
        raise RuntimeError("internal detail that must not leak")

    with TestClient(app, raise_server_exceptions=False) as c:
        resp = c.get("/explode")
    assert resp.status_code == 500
    assert resp.json()["error"]["code"] == "internal_error"
    assert "must not leak" not in resp.text
    assert resp.json()["error"]["request_id"]
