"""Test doubles shared by unit tests."""

from __future__ import annotations

import uuid
from collections.abc import Callable

from app.llm.llm_provider import LLMError, LLMProvider, LLMRequest, LLMResponse, TokenUsage
from app.security.rbac import Principal


def principal(
    name: str = "alice",
    departments: tuple[str, ...] = ("engineering",),
    clearance: int = 1,
    roles: tuple[str, ...] = ("viewer",),
) -> Principal:
    return Principal(
        user_id=uuid.uuid5(uuid.NAMESPACE_DNS, name),
        username=name,
        roles=frozenset(roles),
        departments=frozenset(departments),
        clearance_level=clearance,
    )


class ScriptedProvider(LLMProvider):
    """Provider whose behaviour per call is scripted: a string (reply text) or
    an exception instance to raise."""

    def __init__(self, name: str, script: list[str | Exception], *, private: bool = False) -> None:
        self.name = name
        self.private = private
        self._script = list(script)
        self.calls: list[tuple[LLMRequest, str]] = []

    def is_configured(self) -> bool:
        return True

    async def complete(self, request: LLMRequest, model: str) -> LLMResponse:
        self.calls.append((request, model))
        step = self._script.pop(0) if self._script else "ok"
        if isinstance(step, Exception):
            raise step
        return LLMResponse(
            text=step,
            provider=self.name,
            model=model,
            usage=TokenUsage(input_tokens=100, output_tokens=20),
        )


def retryable(provider: str) -> LLMError:
    return LLMError("503 upstream", provider=provider, retryable=True)


def fatal(provider: str) -> LLMError:
    return LLMError("401 bad key", provider=provider, retryable=False)


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def no_sleep(_: float) -> None:
    return None


Factory = Callable[..., object]
