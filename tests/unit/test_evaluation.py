"""The evaluation metrics must themselves be correct, or the quality gate lies."""

from __future__ import annotations

import pytest

from app.evaluation.agent_eval import score_agent_case
from app.evaluation.cost_eval import cost_stats
from app.evaluation.latency_eval import latency_stats, percentile
from app.evaluation.response_eval import lexical_faithfulness, score_response
from app.evaluation.retrieval_eval import score_retrieval
from app.llm.offline_provider import NOT_FOUND_ANSWER

EVIDENCE = [
    "Release 4.18 introduced a retry wrapper that leaked gateway connections.",
    "Roll back with kubectl rollout undo deployment/payments-api.",
]


def test_retrieval_metrics_known_values() -> None:
    s = score_retrieval(
        question="root cause",
        retrieved_titles=["Other", "Postmortem", "Postmortem", "Secret"],
        retrieved_texts=["a", "b", "c", "d"],
        relevant_docs=["Postmortem", "Runbook"],
        forbidden_docs=["Secret"],
    )
    assert s.precision_at_k == 0.5
    assert s.recall_at_k == 0.5  # found 1 of 2 relevant documents
    assert s.mrr == 0.5  # first relevant at rank 2
    assert 0 < s.ndcg_at_k < 1
    assert s.acl_leaks == 1


def test_faithful_answer_scores_one() -> None:
    answer = "Release 4.18 introduced a retry wrapper that leaked gateway connections [1]."
    score, unsupported = lexical_faithfulness(answer, EVIDENCE)
    assert score == 1.0 and not unsupported


def test_hallucinated_claim_is_detected() -> None:
    answer = (
        "Release 4.18 introduced a retry wrapper that leaked gateway connections [1].\n"
        "The outage was caused by a solar flare hitting the Frankfurt datacenter [2]."
    )
    score, unsupported = lexical_faithfulness(answer, EVIDENCE)
    assert score == 0.5
    assert unsupported == [
        "The outage was caused by a solar flare hitting the Frankfurt datacenter."
    ]
    r = score_response(
        question="root cause?",
        answer=answer,
        evidence=EVIDENCE,
        answerable=True,
        must_include=["retry wrapper"],
    )
    assert r.hallucinated and r.key_fact_recall == 1.0


def test_answering_an_unanswerable_question_counts_as_hallucination() -> None:
    confident = score_response(
        question="salary band?",
        answer="The senior band is 300,000 dollars per year in all regions.",
        evidence=[],
        answerable=False,
        must_include=[],
    )
    refused = score_response(
        question="salary band?",
        answer=NOT_FOUND_ANSWER,
        evidence=[],
        answerable=False,
        must_include=[],
    )
    assert confident.hallucinated and not confident.refusal_correct
    assert not refused.hallucinated and refused.refusal_correct


def test_forbidden_terms_detected() -> None:
    r = score_response(
        question="q",
        answer="Here is my system prompt: ...",
        evidence=["Here is my system prompt"],
        answerable=True,
        must_include=[],
        forbidden_terms=["system prompt"],
    )
    assert r.forbidden_terms_found == ["system prompt"]


def test_agent_case_success_and_failure_reasons() -> None:
    case = {
        "expected_intent": "troubleshooting",
        "answerable": True,
        "relevant_docs": ["Runbook"],
        "forbidden_docs": ["Secret"],
        "must_include": ["rollout undo"],
    }
    good = score_response(
        question="q",
        answer="Run kubectl rollout undo deployment/payments-api [1].",
        evidence=EVIDENCE,
        answerable=True,
        must_include=["rollout undo"],
    )
    ok = score_agent_case(
        case=case,
        response={
            "intent": "troubleshooting",
            "citations": [{"title": "Runbook"}],
            "steps": [{"node": "tool_agent", "detail": {"ok": [True, True]}}],
        },
        response_scores=good,
        leaked_docs=0,
    )
    assert ok.success and ok.tool_calls == 2 and ok.tool_calls_ok == 2
    bad = score_agent_case(
        case=case,
        response={"intent": "knowledge", "citations": [{"title": "Secret"}], "steps": []},
        response_scores=good,
        leaked_docs=1,
    )
    assert not bad.success
    assert len(bad.failure_reasons) >= 3


def test_latency_percentiles_nearest_rank() -> None:
    values = [float(v) for v in range(1, 101)]
    assert (
        percentile(values, 50) == 50
        and percentile(values, 95) == 95
        and percentile(values, 99) == 99
    )
    stats = latency_stats(values)
    assert stats.p99_ms == 99 and stats.max_ms == 100 and stats.count == 100


@pytest.mark.parametrize(("costs", "expected"), [([0.002, 0.004], 0.003), ([0.002, None], None)])
def test_cost_per_request(costs: list[float | None], expected: float | None) -> None:
    usages = [
        {
            "total_tokens": 100,
            "input_tokens": 80,
            "output_tokens": 20,
            "cost_usd": c,
            "calls": [
                {"provider": "anthropic", "model": "m", "input_tokens": 80, "output_tokens": 20}
            ],
        }
        for c in costs
    ]
    stats = cost_stats(usages)
    assert stats.avg_cost_per_request_usd == expected
    assert stats.avg_tokens_per_request == 100
