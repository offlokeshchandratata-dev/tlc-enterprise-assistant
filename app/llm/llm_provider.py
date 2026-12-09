"""Provider-agnostic LLM interface.

Everything above this layer (agents, RAG) speaks ``LLMRequest`` /
``LLMResponse`` and never imports a vendor SDK. Adding a provider means
implementing ``LLMProvider.complete`` — nothing else changes (open/closed).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class LLMTask(StrEnum):
    """What the call is for. Drives model routing and the offline model."""

    ROUTE = "route"  # classify the user's intent
    REWRITE = "rewrite"  # standalone, retrieval-friendly query
    ANSWER = "answer"  # grounded answer with citations
    TROUBLESHOOT = "troubleshoot"  # step-by-step diagnosis from runbooks/incidents
    SUMMARIZE = "summarize"  # documents or conversation history
    VALIDATE = "validate"  # faithfulness check of a draft answer
    SQL = "sql"  # text-to-SQL
    TOOL_SELECT = "tool_select"  # choose a tool + arguments
    RERANK = "rerank"  # optional LLM re-ranking


class Sensitivity(StrEnum):
    STANDARD = "standard"
    SENSITIVE = "sensitive"  # must not leave the private network


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class ToolSpec(BaseModel):
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any]


class LLMRequest(BaseModel):
    task: LLMTask
    messages: list[ChatMessage]
    max_tokens: int = 800
    temperature: float = 0.0
    json_mode: bool = False
    tools: list[ToolSpec] = Field(default_factory=list)
    sensitivity: Sensitivity = Sensitivity.STANDARD
    # Structured hints for deterministic/offline execution and evaluation.
    # Hosted models ignore this; everything they need is in ``messages``.
    hints: dict[str, Any] = Field(default_factory=dict)


class TokenUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
        )


class LLMResponse(BaseModel):
    text: str
    provider: str
    model: str
    usage: TokenUsage = Field(default_factory=TokenUsage)
    latency_ms: float = 0.0
    cost_usd: float | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    finish_reason: str | None = None
    attempts: int = 1
    fallbacks: list[str] = Field(default_factory=list)


class LLMError(Exception):
    def __init__(self, message: str, *, provider: str, retryable: bool) -> None:
        super().__init__(message)
        self.provider = provider
        self.retryable = retryable


class LLMUnavailableError(Exception):
    """Every candidate provider failed or was skipped."""


class LLMProvider(ABC):
    name: str
    private: bool = False  # True when data never leaves our network

    @abstractmethod
    def is_configured(self) -> bool: ...

    @abstractmethod
    async def complete(self, request: LLMRequest, model: str) -> LLMResponse: ...

    async def aclose(self) -> None:  # noqa: B027 - optional hook
        """Release HTTP clients."""
