"""Gateway routing, retries, fallback, circuit breaking and cost accounting."""

from __future__ import annotations

import pytest

from app.config.settings import LLMSettings, ModelPrice
from app.core.resilience import CircuitBreaker, CircuitState, retry_async
from app.llm.llm_provider import (
    ChatMessage,
    LLMRequest,
    LLMTask,
    LLMUnavailableError,
    Sensitivity,
)
from app.llm.model_router import LLMGateway, ModelRouter
from app.llm.offline_provider import OfflineProvider
from tests.fakes import FakeClock, ScriptedProvider, fatal, no_sleep, retryable


def _req(
    task: LLMTask = LLMTask.ANSWER, sensitivity: Sensitivity = Sensitivity.STANDARD
) -> LLMRequest:
    return LLMRequest(
        task=task,
        messages=[ChatMessage(role="user", content="hi")],
        sensitivity=sensitivity,
        hints={"query": "hi", "question": "hi", "sources": []},
    )


def _gateway(providers: dict[str, object], **settings: object) -> LLMGateway:
    s = LLMSettings(max_retries=1, circuit_breaker_failure_threshold=2, **settings)  # type: ignore[arg-type]
    return LLMGateway(s, providers=providers)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _fast_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.core.resilience as resilience

    async def instant(_: float) -> None:
        return None

    monkeypatch.setattr(resilience.asyncio, "sleep", instant)


def test_routing_policy() -> None:
    r = ModelRouter(LLMSettings())
    complex_chain = [c.provider for c in r.candidates(LLMTask.TROUBLESHOOT, Sensitivity.STANDARD)]
    fast_chain = [c.provider for c in r.candidates(LLMTask.ROUTE, Sensitivity.STANDARD)]
    private_chain = [c.provider for c in r.candidates(LLMTask.ANSWER, Sensitivity.SENSITIVE)]
    assert complex_chain[0] == "anthropic"
    assert fast_chain[0] == "openai"
    assert private_chain == ["llama", "offline"]  # sensitive data never goes to hosted APIs


async def test_retry_then_success_on_same_provider() -> None:
    anthropic = ScriptedProvider("anthropic", [retryable("anthropic"), "answer"])
    resp = await _gateway({"anthropic": anthropic}).complete(_req())
    assert resp.text == "answer" and resp.provider == "anthropic" and resp.attempts == 2


async def test_fallback_to_next_provider_on_fatal_error() -> None:
    anthropic = ScriptedProvider("anthropic", [fatal("anthropic")])
    openai = ScriptedProvider("openai", ["from openai"])
    resp = await _gateway({"anthropic": anthropic, "openai": openai}).complete(_req())
    assert resp.provider == "openai"
    assert resp.fallbacks == ["anthropic:failed"]
    assert len(anthropic.calls) == 1  # non-retryable errors are not retried


async def test_sensitive_request_never_reaches_hosted_provider() -> None:
    anthropic = ScriptedProvider("anthropic", ["leak!"])
    openai = ScriptedProvider("openai", ["leak!"])
    resp = await _gateway(
        {"anthropic": anthropic, "openai": openai, "offline": OfflineProvider()}
    ).complete(_req(sensitivity=Sensitivity.SENSITIVE))
    assert resp.provider == "offline"
    assert not anthropic.calls and not openai.calls


async def test_all_providers_failing_raises() -> None:
    gw = _gateway(
        {"openai": ScriptedProvider("openai", [fatal("openai")])}, offline_fallback_enabled=False
    )
    with pytest.raises(LLMUnavailableError):
        await gw.complete(_req(LLMTask.ROUTE))


async def test_circuit_opens_and_skips_failing_provider() -> None:
    openai = ScriptedProvider("openai", [fatal("openai"), fatal("openai"), "never"])
    gw = _gateway({"openai": openai, "offline": OfflineProvider()})
    for _ in range(2):
        assert (await gw.complete(_req(LLMTask.ROUTE))).provider == "offline"
    assert gw.breaker("openai").state is CircuitState.OPEN
    resp = await gw.complete(_req(LLMTask.ROUTE))
    assert resp.provider == "offline" and "openai:circuit_open" in resp.fallbacks
    assert len(openai.calls) == 2  # third call skipped without touching the provider


async def test_cost_is_computed_from_configured_prices() -> None:
    p = ScriptedProvider("anthropic", ["x"])
    gw = _gateway(
        {"anthropic": p},
        prices={"claude-sonnet-5-5": ModelPrice(input_per_mtok=3.0, output_per_mtok=15.0)},
    )
    resp = await gw.complete(_req())
    # 100 input + 20 output tokens (scripted)
    assert resp.cost_usd == pytest.approx(100 / 1e6 * 3.0 + 20 / 1e6 * 15.0)


async def test_unknown_price_is_reported_as_none_not_guessed() -> None:
    resp = await _gateway({"anthropic": ScriptedProvider("anthropic", ["x"])}).complete(_req())
    assert resp.cost_usd is None


def test_circuit_breaker_state_machine() -> None:
    clock = FakeClock()
    cb = CircuitBreaker("x", failure_threshold=2, reset_timeout_s=10, clock=clock)
    cb.record_failure()
    assert cb.state is CircuitState.CLOSED
    cb.record_failure()
    assert cb.state is CircuitState.OPEN and not cb.allow_request()
    clock.advance(10)
    assert cb.state is CircuitState.HALF_OPEN
    assert cb.allow_request() and not cb.allow_request()  # exactly one trial call
    cb.record_failure()
    assert cb.state is CircuitState.OPEN
    clock.advance(10)
    assert cb.allow_request()
    cb.record_success()
    assert cb.state is CircuitState.CLOSED


async def test_retry_async_stops_on_non_retryable() -> None:
    calls = 0

    async def boom() -> None:
        nonlocal calls
        calls += 1
        raise ValueError("nope")

    with pytest.raises(ValueError):
        await retry_async(boom, attempts=5, is_retryable=lambda e: False, sleep=no_sleep)
    assert calls == 1
