"""Self-hosted open-source models (Llama, Mistral, Qwen, ...) served through an
OpenAI-compatible endpoint: Ollama (``http://ollama:11434/v1``), vLLM, TGI or
LM Studio. Data never leaves our network, so this provider is eligible for
sensitive workloads."""

from __future__ import annotations

from app.llm.openai_provider import OpenAIProvider


class LlamaProvider(OpenAIProvider):
    name = "llama"
    private = True
    _max_tokens_param = "max_tokens"

    def __init__(self, *, base_url: str | None, api_key: str | None, timeout_s: float) -> None:
        self._base_url = base_url
        super().__init__(api_key=api_key, timeout_s=timeout_s, base_url=base_url)

    def is_configured(self) -> bool:
        return self._base_url is not None
