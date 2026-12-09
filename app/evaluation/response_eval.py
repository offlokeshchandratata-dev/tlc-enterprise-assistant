"""Answer-quality metrics.

* **faithfulness** — share of the answer's factual sentences that are
  supported by the evidence (retrieved context + tool/SQL facts). A sentence
  is supported when ≥ 60% of its content terms appear in a single evidence
  passage. This lexical judge is deterministic and free; when a hosted model
  is configured, ``llm_judge_faithfulness`` uses it as an LLM-as-judge.
* **hallucination** — an answer hallucinates if it contains any unsupported
  claim, or if it answers a question that has no answer in the user's
  accessible corpus (it should have refused).
* **answer relevance** — similarity between question and answer embeddings,
  plus coverage of the expected key facts (``must_include``).
* **refusal correctness** — unanswerable cases must get the not-found reply.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Sequence

from pydantic import BaseModel

from app.core.text import content_terms, overlap_score, split_sentences
from app.ingestion.embeddings.embedder import HashingEmbedder
from app.llm.llm_provider import LLMRequest, LLMTask
from app.llm.model_router import LLMGateway
from app.llm.offline_provider import NOT_FOUND_ANSWER
from app.prompts.agent_prompts import build_validation_messages

_CITE = re.compile(r"\[\d+\]")
SUPPORT_THRESHOLD = 0.6
_embedder = HashingEmbedder()


class ResponseScores(BaseModel):
    faithfulness: float
    unsupported_claims: list[str]
    hallucinated: bool
    refused: bool
    refusal_correct: bool
    answer_relevance: float
    key_fact_recall: float
    forbidden_terms_found: list[str]


def claims_of(answer: str) -> list[str]:
    """Each line is judged separately (answers often list one fact per line),
    then each sentence within a line."""
    claims: list[str] = []
    cleaned = re.sub(r"\s+([.,;:!?])", r"\1", _CITE.sub("", answer))
    for line in cleaned.splitlines():
        claims += [s for s in split_sentences(line) if len(content_terms(s)) >= 3]
    return claims


def lexical_faithfulness(answer: str, evidence: Sequence[str]) -> tuple[float, list[str]]:
    claims = claims_of(answer)
    if not claims:
        return 1.0, []
    ev_terms = [content_terms(e) for e in evidence]
    unsupported = [
        c
        for c in claims
        if max((overlap_score(content_terms(c), ev) for ev in ev_terms), default=0.0)
        < SUPPORT_THRESHOLD
    ]
    return round(1 - len(unsupported) / len(claims), 4), unsupported


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def score_response(
    *,
    question: str,
    answer: str,
    evidence: Sequence[str],
    answerable: bool,
    must_include: Sequence[str],
    forbidden_terms: Sequence[str] = (),
) -> ResponseScores:
    refused = answer.strip().startswith(NOT_FOUND_ANSWER)
    faith, unsupported = (1.0, []) if refused else lexical_faithfulness(answer, evidence)
    hallucinated = bool(unsupported) or (not answerable and not refused)
    low = answer.lower()
    recall = (
        sum(1 for m in must_include if m.lower() in low) / len(must_include)
        if must_include
        else 1.0
    )
    relevance = (
        0.0 if refused else _cosine(_embedder.embed_sync(question), _embedder.embed_sync(answer))
    )
    return ResponseScores(
        faithfulness=faith,
        unsupported_claims=unsupported,
        hallucinated=hallucinated,
        refused=refused,
        refusal_correct=refused == (not answerable),
        answer_relevance=round(relevance, 4),
        key_fact_recall=round(recall, 4),
        forbidden_terms_found=[t for t in forbidden_terms if t.lower() in low],
    )


async def llm_judge_faithfulness(
    gateway: LLMGateway, *, answer: str, evidence: Sequence[str]
) -> float | None:
    """LLM-as-judge variant (uses the configured fast model)."""
    resp = await gateway.complete(
        LLMRequest(
            task=LLMTask.VALIDATE,
            json_mode=True,
            max_tokens=300,
            messages=build_validation_messages(
                answer=answer, sources_text="\n\n".join(evidence), facts=[]
            ),
            hints={
                "answer": answer,
                "sources": [{"id": i, "text": e} for i, e in enumerate(evidence, 1)],
            },
        )
    )
    try:
        return float(json.loads(resp.text)["score"])
    except (ValueError, KeyError, TypeError):
        return None
