"""LLM gateway: routing policy + resilience + accounting.

Routing policy (first available candidate wins, the rest are fallbacks):

* **sensitive** workloads  → self-hosted Llama → offline.  Never a hosted API.
* **complex** tasks        → Anthropic (large) → OpenAI (small) → Llama → offline
  (troubleshooting, summarisation, grounded answers, text-to-SQL)
* **fast** tasks           → OpenAI (small) → Anthropic (small) → Llama → offline
  (routing, query rewriting, validation, tool selection, re-ranking)

Each candidate call is wrapped in: circuit breaker → retries with jittered
backoff (retryable errors only) → overall timeout. Every response carries
token usage, cost, latency, attempt count and which providers were skipped.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from opentelemetry import trace

from app.config.settings import LLMSettings
from app.core.resilience import CircuitBreaker, retry_async
from app.llm.anthropic_provider import AnthropicProvider
from app.llm.llama_provider import LlamaProvider
from app.llm.llm_provider import (
    LLMError,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMTask,
    LLMUnavailableError,
    Sensitivity,
)
from app.llm.offline_provider import OfflineProvider
from app.llm.openai_provider import OpenAIProvider
from app.monitoring import metrics
from app.monitoring.logging import get_logger

logger = get_logger(__name__)
tracer = trace.get_tracer(__name__)

COMPLEX_TASKS = frozenset({LLMTask.ANSWER, LLMTask.TROUBLESHOOT, LLMTask.SUMMARIZE, LLMTask.SQL})
OFFLINE_MODEL = "offline-extractive-v1"


@dataclass(frozen=True)
class Candidate:
    provider: str
    model: str


class CostCalculator:
    def __init__(self, settings: LLMSettings) -> None:
        self._prices = settings.prices

    def cost(self, model: str, input_tokens: int, output_tokens: int) -> float | None:
        price = self._prices.get(model)
        if price is None:
            return None  # unknown price: reported as null rather than guessed
        return round(
            input_tokens / 1e6 * price.input_per_mtok + output_tokens / 1e6 * price.output_per_mtok,
            6,
        )


class ModelRouter:
    def __init__(self, settings: LLMSettings) -> None:
        self._s = settings

    def candidates(self, task: LLMTask, sensitivity: Sensitivity) -> list[Candidate]:
        s = self._s
        if sensitivity is Sensitivity.SENSITIVE:
            chain = [Candidate("llama", s.llama_model)]
        elif task in COMPLEX_TASKS:
            chain = [
                Candidate("anthropic", s.anthropic_complex_model),
                Candidate("openai", s.openai_fast_model),
                Candidate("llama", s.llama_model),
            ]
        else:
            chain = [
                Candidate("openai", s.openai_fast_model),
                Candidate("anthropic", s.anthropic_fast_model),
                Candidate("llama", s.llama_model),
            ]
        if s.offline_fallback_enabled:
            chain.append(Candidate("offline", OFFLINE_MODEL))
        return chain


class LLMGateway:
    def __init__(
        self,
        settings: LLMSettings,
        providers: dict[str, LLMProvider] | None = None,
    ) -> None:
        self._s = settings
        self._providers = providers if providers is not None else self._build_providers(settings)
        self._router = ModelRouter(settings)
        self._costs = CostCalculator(settings)
        self._breakers = {
            name: CircuitBreaker(
                name,
                failure_threshold=settings.circuit_breaker_failure_threshold,
                reset_timeout_s=settings.circuit_breaker_reset_s,
            )
            for name in self._providers
        }

    @staticmethod
    def _build_providers(s: LLMSettings) -> dict[str, LLMProvider]:
        def secret(v: object) -> str | None:
            return v.get_secret_value() if v is not None else None  # type: ignore[attr-defined]

        return {
            "openai": OpenAIProvider(api_key=secret(s.openai_api_key), timeout_s=s.timeout_s),
            "anthropic": AnthropicProvider(
                api_key=secret(s.anthropic_api_key), timeout_s=s.timeout_s
            ),
            "llama": LlamaProvider(
                base_url=s.llama_base_url, api_key=secret(s.llama_api_key), timeout_s=s.timeout_s
            ),
            "offline": OfflineProvider(),
        }

    def configured_providers(self) -> list[str]:
        return [n for n, p in self._providers.items() if p.is_configured()]

    def breaker(self, provider: str) -> CircuitBreaker:
        return self._breakers[provider]

    async def complete(self, request: LLMRequest) -> LLMResponse:
        with tracer.start_as_current_span("llm.complete") as span:
            span.set_attribute("llm.task", request.task.value)
            span.set_attribute("llm.sensitivity", request.sensitivity.value)
            resp = await self._complete(request)
            span.set_attribute("llm.provider", resp.provider)
            span.set_attribute("llm.model", resp.model)
            span.set_attribute("llm.input_tokens", resp.usage.input_tokens)
            span.set_attribute("llm.output_tokens", resp.usage.output_tokens)
            span.set_attribute("llm.attempts", resp.attempts)
            return resp

    async def _complete(self, request: LLMRequest) -> LLMResponse:
        skipped: list[str] = []
        errors: list[str] = []
        for cand in self._router.candidates(request.task, request.sensitivity):
            provider = self._providers.get(cand.provider)
            if provider is None or not provider.is_configured():
                continue
            breaker = self._breakers[cand.provider]
            if not breaker.allow_request():
                skipped.append(f"{cand.provider}:circuit_open")
                metrics.CIRCUIT_STATE.labels(cand.provider).set(1)
                continue

            attempts = 0

            async def _call(p: LLMProvider = provider, model: str = cand.model) -> LLMResponse:
                nonlocal attempts
                attempts += 1
                return await asyncio.wait_for(p.complete(request, model), timeout=self._s.timeout_s)

            started = time.perf_counter()
            try:
                resp = await retry_async(
                    _call,
                    attempts=self._s.max_retries + 1,
                    is_retryable=lambda e: (
                        isinstance(e, TimeoutError) or (isinstance(e, LLMError) and e.retryable)
                    ),
                )
            except (LLMError, TimeoutError) as exc:
                breaker.record_failure()
                metrics.LLM_REQUESTS.labels(
                    cand.provider, cand.model, request.task.value, "error"
                ).inc()
                metrics.LLM_FALLBACKS.labels(cand.provider).inc()
                errors.append(f"{cand.provider}: {type(exc).__name__}")
                skipped.append(f"{cand.provider}:failed")
                logger.warning(
                    "llm.provider_failed",
                    provider=cand.provider,
                    model=cand.model,
                    task=request.task.value,
                    attempts=attempts,
                    error=str(exc)[:300],
                )
                continue

            breaker.record_success()
            metrics.CIRCUIT_STATE.labels(cand.provider).set(0)
            resp.attempts = attempts
            resp.fallbacks = skipped
            resp.latency_ms = round((time.perf_counter() - started) * 1000, 2)
            if resp.cost_usd is None:
                resp.cost_usd = self._costs.cost(
                    resp.model, resp.usage.input_tokens, resp.usage.output_tokens
                )
            self._record(request, resp)
            return resp

        raise LLMUnavailableError(
            f"No LLM provider available for task={request.task.value}: "
            + ("; ".join(errors) or "none configured")
        )

    @staticmethod
    def _record(request: LLMRequest, resp: LLMResponse) -> None:
        metrics.LLM_REQUESTS.labels(resp.provider, resp.model, request.task.value, "ok").inc()
        metrics.LLM_LATENCY.labels(resp.provider, request.task.value).observe(
            resp.latency_ms / 1000
        )
        metrics.LLM_TOKENS.labels(resp.provider, resp.model, "input").inc(resp.usage.input_tokens)
        metrics.LLM_TOKENS.labels(resp.provider, resp.model, "output").inc(resp.usage.output_tokens)
        if resp.cost_usd:
            metrics.LLM_COST.labels(resp.provider, resp.model).inc(resp.cost_usd)

    async def aclose(self) -> None:
        for p in self._providers.values():
            await p.aclose()
