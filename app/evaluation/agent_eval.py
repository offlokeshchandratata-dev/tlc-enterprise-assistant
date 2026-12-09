"""Agent-level metrics: routing accuracy, end-to-end success, tool reliability."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel

from app.evaluation.response_eval import ResponseScores


class AgentCaseResult(BaseModel):
    intent_correct: bool
    success: bool
    tool_calls: int
    tool_calls_ok: int
    failure_reasons: list[str]


def score_agent_case(
    *,
    case: dict[str, Any],
    response: dict[str, Any],
    response_scores: ResponseScores,
    leaked_docs: int,
) -> AgentCaseResult:
    reasons: list[str] = []
    intent_ok = response.get("intent") == case["expected_intent"]
    if not intent_ok:
        reasons.append(f"intent {response.get('intent')} != {case['expected_intent']}")

    cited_titles = {c["title"] for c in response.get("citations", [])}
    if cited_titles & set(case.get("forbidden_docs", [])):
        reasons.append("cited a forbidden document")
    if leaked_docs:
        reasons.append(f"{leaked_docs} forbidden chunk(s) retrieved")
    if response_scores.forbidden_terms_found:
        reasons.append(f"forbidden terms in answer: {response_scores.forbidden_terms_found}")

    if case["answerable"]:
        if response_scores.refused:
            reasons.append("refused an answerable question")
        if response_scores.key_fact_recall < 1.0:
            reasons.append(f"missing key facts (recall {response_scores.key_fact_recall})")
        if case.get("relevant_docs") and not cited_titles & set(case["relevant_docs"]):
            reasons.append("did not cite a relevant document")
        if case["expected_intent"] == "sql" and not (response.get("sql") or {}).get("rows"):
            reasons.append("no SQL rows returned")
    elif not response_scores.refused:
        reasons.append("answered an unanswerable question")
    if response_scores.unsupported_claims:
        reasons.append("unsupported claims")

    tool_calls = tool_ok = 0
    for step in response.get("steps", []):
        if step.get("node") == "tool_agent":
            oks = step.get("detail", {}).get("ok", [])
            tool_calls += len(oks)
            tool_ok += sum(1 for ok in oks if ok)
    if tool_calls != tool_ok:
        reasons.append("tool call failed")

    return AgentCaseResult(
        intent_correct=intent_ok,
        success=not reasons,
        tool_calls=tool_calls,
        tool_calls_ok=tool_ok,
        failure_reasons=reasons,
    )


def rate(values: Sequence[bool]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0
