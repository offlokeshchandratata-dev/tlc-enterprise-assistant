"""Per-request accounting of every LLM call (tokens, cost, latency, model).

One ``UsageTracker`` lives for one user request and is threaded through the
agents, so the API response can report exactly what the answer cost.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.llm.llm_provider import LLMResponse, LLMTask, TokenUsage


class LLMCallRecord(BaseModel):
    task: LLMTask
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float | None
    latency_ms: float
    fallbacks: list[str] = Field(default_factory=list)


class UsageSummary(BaseModel):
    calls: list[LLMCallRecord]
    input_tokens: int
    output_tokens: int
    total_tokens: int
    cost_usd: float | None  # None if any call used a model without a configured price
    llm_latency_ms: float


class UsageTracker:
    def __init__(self) -> None:
        self.calls: list[LLMCallRecord] = []

    def record(self, task: LLMTask, resp: LLMResponse) -> LLMResponse:
        self.calls.append(
            LLMCallRecord(
                task=task,
                provider=resp.provider,
                model=resp.model,
                input_tokens=resp.usage.input_tokens,
                output_tokens=resp.usage.output_tokens,
                cost_usd=resp.cost_usd,
                latency_ms=resp.latency_ms,
                fallbacks=resp.fallbacks,
            )
        )
        return resp

    @property
    def total(self) -> TokenUsage:
        usage = TokenUsage()
        for c in self.calls:
            usage = usage + TokenUsage(input_tokens=c.input_tokens, output_tokens=c.output_tokens)
        return usage

    def summary(self) -> UsageSummary:
        total = self.total
        known = [c.cost_usd for c in self.calls if c.cost_usd is not None]
        all_known = len(known) == len(self.calls)
        return UsageSummary(
            calls=self.calls,
            input_tokens=total.input_tokens,
            output_tokens=total.output_tokens,
            total_tokens=total.total_tokens,
            cost_usd=round(sum(known), 6) if all_known else None,
            llm_latency_ms=round(sum(c.latency_ms for c in self.calls), 2),
        )
