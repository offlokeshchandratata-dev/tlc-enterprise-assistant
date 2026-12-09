"""Embedding providers.

* ``HashingEmbedder`` — deterministic feature-hashing embedder (stemmed
  unigrams + bigrams + character trigrams, signed hashing, log-TF, L2-norm).
  No model download, no API key, identical vectors on every machine: ideal for
  CI, offline demos and reproducible evaluation. It captures *lexical*
  similarity (with some typo/morphology tolerance), not deep semantics.
* ``OpenAIEmbedder`` — ``text-embedding-3-*`` with the ``dimensions``
  parameter set to the schema dimension, so switching providers needs no
  migration — but it does need a full re-embed (vectors from different models
  are not comparable).
"""

from __future__ import annotations

import hashlib
import math
from abc import ABC, abstractmethod
from collections import defaultdict
from itertools import pairwise

import openai
from openai import AsyncOpenAI

from app.config.settings import EmbeddingSettings, LLMSettings
from app.core.text import content_terms
from app.database.models import EMBEDDING_DIM


class EmbeddingError(RuntimeError):
    pass


class Embedder(ABC):
    name: str
    dim: int = EMBEDDING_DIM

    @abstractmethod
    async def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]:
        return (await self.embed_documents([text]))[0]

    async def aclose(self) -> None:  # noqa: B027
        """Release clients."""


class HashingEmbedder(Embedder):
    name = "hashing-v1"

    def __init__(self, dim: int = EMBEDDING_DIM) -> None:
        self.dim = dim

    def _bucket(self, feature: str) -> tuple[int, float]:
        h = hashlib.blake2b(feature.encode(), digest_size=8).digest()
        value = int.from_bytes(h, "big")
        return value % self.dim, (1.0 if (value >> 63) & 1 else -1.0)

    def embed_sync(self, text: str) -> list[float]:
        terms = content_terms(text)
        feats: defaultdict[str, float] = defaultdict(float)
        for t in terms:
            feats[f"w:{t}"] += 1.0
            if len(t) >= 5:
                padded = f"#{t}#"
                for i in range(len(padded) - 2):
                    feats[f"c:{padded[i : i + 3]}"] += 0.15
        for a, b in pairwise(terms):
            feats[f"b:{a}_{b}"] += 0.5

        vec = [0.0] * self.dim
        for feat, tf in feats.items():
            idx, sign = self._bucket(feat)
            vec[idx] += sign * (1.0 + math.log(tf)) if tf >= 1 else sign * tf
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_sync(t) for t in texts]


class OpenAIEmbedder(Embedder):
    name = "openai"

    def __init__(self, *, api_key: str, model: str, timeout_s: float, batch_size: int) -> None:
        self._client = AsyncOpenAI(api_key=api_key, timeout=timeout_s, max_retries=3)
        self._model = model
        self._batch = batch_size
        self.name = f"openai:{model}"

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self._batch):
            batch = texts[i : i + self._batch]
            try:
                resp = await self._client.embeddings.create(
                    model=self._model, input=batch, dimensions=self.dim
                )
            except openai.OpenAIError as exc:
                raise EmbeddingError(f"embedding request failed: {exc}") from exc
            out.extend(d.embedding for d in sorted(resp.data, key=lambda d: d.index))
        return out

    async def aclose(self) -> None:
        await self._client.close()


def build_embedder(settings: EmbeddingSettings, llm: LLMSettings) -> Embedder:
    if settings.provider == "openai":
        if llm.openai_api_key is None:
            raise EmbeddingError("EMBEDDINGS__PROVIDER=openai requires LLM__OPENAI_API_KEY")
        return OpenAIEmbedder(
            api_key=llm.openai_api_key.get_secret_value(),
            model=settings.model,
            timeout_s=llm.timeout_s,
            batch_size=settings.batch_size,
        )
    return HashingEmbedder()
