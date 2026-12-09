"""Anthropic Claude (Messages API) provider."""

from __future__ import annotations

import time
from typing import Any

import anthropic
from anthropic import AsyncAnthropic

from app.llm.llm_provider import (
    LLMError,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    TokenUsage,
    ToolCall,
)

_RETRYABLE = (
    anthropic.APITimeoutError,
    anthropic.APIConnectionError,
    anthropic.RateLimitError,
    anthropic.InternalServerError,
)


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, *, api_key: str | None, timeout_s: float) -> None:
        self._client: AsyncAnthropic | None = (
            AsyncAnthropic(api_key=api_key, timeout=timeout_s, max_retries=0) if api_key else None
        )

    def is_configured(self) -> bool:
        return self._client is not None

    async def complete(self, request: LLMRequest, model: str) -> LLMResponse:
        if self._client is None:
            raise LLMError("provider not configured", provider=self.name, retryable=False)

        # Anthropic takes the system prompt as a top-level field, and the
        # conversation must alternate user/assistant.
        system = "\n\n".join(m.content for m in request.messages if m.role == "system")
        if request.json_mode:
            system += "\n\nRespond with a single valid JSON object and nothing else."
        messages = [
            {"role": m.role, "content": m.content} for m in request.messages if m.role != "system"
        ]
        params: dict[str, Any] = {
            "model": model,
            "max_tokens": request.max_tokens,
            "messages": messages,
        }
        if system:
            params["system"] = system
        if request.tools:
            params["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in request.tools
            ]

        started = time.perf_counter()
        try:
            resp = await self._client.messages.create(**params)
        except _RETRYABLE as exc:
            raise LLMError(str(exc), provider=self.name, retryable=True) from exc
        except anthropic.APIStatusError as exc:
            # 529 "overloaded" is transient.
            raise LLMError(
                str(exc), provider=self.name, retryable=exc.status_code in (429, 529)
            ) from exc
        except anthropic.AnthropicError as exc:
            raise LLMError(str(exc), provider=self.name, retryable=False) from exc

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for block in resp.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                tool_calls.append(
                    ToolCall(id=block.id, name=block.name, arguments=dict(block.input or {}))
                )

        return LLMResponse(
            text="".join(text_parts),
            provider=self.name,
            model=resp.model or model,
            usage=TokenUsage(
                input_tokens=resp.usage.input_tokens, output_tokens=resp.usage.output_tokens
            ),
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
            tool_calls=tool_calls,
            finish_reason=resp.stop_reason,
        )

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.close()
