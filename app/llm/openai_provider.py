"""OpenAI Chat Completions provider (also the base for OpenAI-compatible
servers such as Ollama / vLLM, see ``llama_provider``)."""

from __future__ import annotations

import json
import time
from typing import Any

import openai
from openai import AsyncOpenAI

from app.llm.llm_provider import (
    LLMError,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    TokenUsage,
    ToolCall,
)

_RETRYABLE = (
    openai.APITimeoutError,
    openai.APIConnectionError,
    openai.RateLimitError,
    openai.InternalServerError,
)


class OpenAIProvider(LLMProvider):
    name = "openai"
    # Newer OpenAI models take max_completion_tokens; OpenAI-compatible
    # servers generally still expect max_tokens.
    _max_tokens_param = "max_completion_tokens"

    def __init__(
        self, *, api_key: str | None, timeout_s: float, base_url: str | None = None
    ) -> None:
        self._api_key = api_key
        self._client: AsyncOpenAI | None = None
        if api_key or base_url:
            self._client = AsyncOpenAI(
                api_key=api_key or "not-needed",
                base_url=base_url,
                timeout=timeout_s,
                max_retries=0,  # retries are owned by the gateway, not the SDK
            )

    def is_configured(self) -> bool:
        return self._client is not None

    async def complete(self, request: LLMRequest, model: str) -> LLMResponse:
        if self._client is None:
            raise LLMError("provider not configured", provider=self.name, retryable=False)
        params: dict[str, Any] = {
            "model": model,
            "messages": [m.model_dump() for m in request.messages],
            "temperature": request.temperature,
            self._max_tokens_param: request.max_tokens,
        }
        if request.json_mode and not request.tools:
            params["response_format"] = {"type": "json_object"}
        if request.tools:
            params["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in request.tools
            ]
            params["tool_choice"] = "auto"

        started = time.perf_counter()
        try:
            resp = await self._client.chat.completions.create(**params)
        except _RETRYABLE as exc:
            raise LLMError(str(exc), provider=self.name, retryable=True) from exc
        except openai.OpenAIError as exc:
            raise LLMError(str(exc), provider=self.name, retryable=False) from exc

        choice = resp.choices[0]
        tool_calls = []
        for tc in choice.message.tool_calls or []:
            fn = getattr(tc, "function", None)
            if fn is None:
                continue
            try:
                args = json.loads(fn.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            tool_calls.append(ToolCall(id=tc.id, name=fn.name, arguments=args))

        usage = TokenUsage(
            input_tokens=getattr(resp.usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(resp.usage, "completion_tokens", 0) or 0,
        )
        return LLMResponse(
            text=choice.message.content or "",
            provider=self.name,
            model=resp.model or model,
            usage=usage,
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
            tool_calls=tool_calls,
            finish_reason=choice.finish_reason,
        )

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.close()
