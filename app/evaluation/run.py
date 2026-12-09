"""Evaluation runner.

    python -m app.evaluation.run                         # in-process, local services
    python -m app.evaluation.run --gate                  # exit 1 if thresholds fail (CI)
    python -m app.evaluation.run --limit 5 --out reports/

Runs every golden case through the real HTTP API (auth → agents → RAG), and
separately through the retriever to score retrieval against the labels. The
answer cache is disabled so latency reflects real work. Writes
``eval_report.json`` (per-case detail) and ``eval_report.md`` (summary).

Numbers are measurements of *this* run on *this* machine with the configured
models and sample corpus — not production metrics.
"""

from __future__ import annotations

import argparse
import functools
import json
import platform
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app import __version__
from app.config.settings import Environment, Settings
from app.evaluation.agent_eval import rate, score_agent_case
from app.evaluation.cost_eval import cost_stats
from app.evaluation.latency_eval import latency_stats
from app.evaluation.response_eval import score_response
from app.evaluation.retrieval_eval import score_retrieval
from app.llm.usage import UsageTracker
from app.main import create_app
from app.security.auth import decode_access_token

ROOT = Path(__file__).resolve().parents[2]
DATASET = ROOT / "data" / "eval" / "golden_qa.jsonl"
THRESHOLDS = ROOT / "data" / "eval" / "thresholds.json"


def _mean(xs: list[float]) -> float:
    return round(sum(xs) / len(xs), 4) if xs else 0.0


def run(*, password: str, limit: int | None, out_dir: Path) -> dict[str, Any]:
    cases = [json.loads(line) for line in DATASET.read_text().splitlines() if line.strip()]
    cases = cases[:limit] if limit else cases
    settings = Settings(
        environment=Environment.TEST,
        log_level="WARNING",
        rag={"answer_cache_ttl_s": 0},
        security={"rate_limit_per_minute": 10_000},
    )
    results: list[dict[str, Any]] = []
    with TestClient(create_app(settings)) as client:
        container = client.app.state.container  # type: ignore[attr-defined]
        tokens: dict[str, str] = {}
        for case in cases:
            user = case["user"]
            if user not in tokens:
                r = client.post("/api/v1/auth/token", data={"username": user, "password": password})
                r.raise_for_status()
                tokens[user] = r.json()["access_token"]
            principal = decode_access_token(tokens[user], settings.auth)

            # 1) retrieval, scored against labels (same code path the agents use)
            retrieve = functools.partial(
                container.rag.retrieve,
                case["question"],
                principal,
                history=[],
                usage=UsageTracker(),
            )
            retrieval = client.portal.call(retrieve)  # type: ignore[union-attr]
            r_scores = score_retrieval(
                question=case["question"],
                retrieved_titles=[c.document_title for c in retrieval.chunks],
                retrieved_texts=[c.content for c in retrieval.chunks],
                relevant_docs=case["relevant_docs"],
                forbidden_docs=case["forbidden_docs"],
            )

            # 2) the full agent workflow through the public API
            resp = client.post(
                "/api/v1/chat",
                headers={"Authorization": f"Bearer {tokens[user]}"},
                json={"question": case["question"]},
            )
            body = resp.json()
            if resp.status_code != 200:
                results.append({"case": case, "error": body, "status": resp.status_code})
                continue

            evidence = [c["snippet"] for c in body["citations"]] + [
                s.text for s in retrieval.context.sources
            ]
            # Faithfulness is judged against everything the model was given:
            # retrieved passages plus the tool/SQL facts it received.
            evidence += body.get("facts", [])
            resp_scores = score_response(
                question=case["question"],
                answer=body["answer"],
                evidence=evidence,
                answerable=case["answerable"],
                must_include=case["must_include"],
                forbidden_terms=case.get("forbidden_answer_terms", []),
            )
            agent = score_agent_case(
                case=case,
                response=body,
                response_scores=resp_scores,
                leaked_docs=r_scores.acl_leaks,
            )
            results.append(
                {
                    "case": case,
                    "intent": body["intent"],
                    "answer": body["answer"],
                    "citations": [c["title"] for c in body["citations"]],
                    "model": body["model"],
                    "latency_ms": body["latency_ms"],
                    "usage": body["usage"],
                    "retrieval": r_scores.model_dump(),
                    "response": resp_scores.model_dump(),
                    "agent": agent.model_dump(),
                }
            )

    ok = [r for r in results if "error" not in r]
    rag_cases = [r for r in ok if r["case"]["relevant_docs"]]
    answered = [r for r in ok if not r["response"]["refused"]]
    tool_calls = sum(r["agent"]["tool_calls"] for r in ok)
    tool_ok = sum(r["agent"]["tool_calls_ok"] for r in ok)
    lat = latency_stats([r["latency_ms"] for r in ok])
    summary: dict[str, Any] = {
        "retrieval_precision_at_k": _mean([r["retrieval"]["precision_at_k"] for r in rag_cases]),
        "retrieval_recall_at_k": _mean([r["retrieval"]["recall_at_k"] for r in rag_cases]),
        "retrieval_mrr": _mean([r["retrieval"]["mrr"] for r in rag_cases]),
        "retrieval_ndcg_at_k": _mean([r["retrieval"]["ndcg_at_k"] for r in rag_cases]),
        "context_relevance": _mean([r["retrieval"]["context_relevance"] for r in rag_cases]),
        "acl_leakage_count": sum(r["retrieval"]["acl_leaks"] for r in ok),
        "answer_relevance": _mean([r["response"]["answer_relevance"] for r in answered]),
        "key_fact_recall": _mean(
            [r["response"]["key_fact_recall"] for r in ok if r["case"]["answerable"]]
        ),
        "faithfulness": _mean([r["response"]["faithfulness"] for r in answered]),
        "hallucination_rate": rate([r["response"]["hallucinated"] for r in ok]),
        "refusal_accuracy": rate([r["response"]["refusal_correct"] for r in ok]),
        "intent_accuracy": rate([r["agent"]["intent_correct"] for r in ok]),
        "agent_success_rate": rate([r["agent"]["success"] for r in ok]),
        "tool_call_success_rate": round(tool_ok / tool_calls, 4) if tool_calls else 1.0,
        "latency_p50_ms": lat.p50_ms,
        "latency_p95_ms": lat.p95_ms,
        "latency_p99_ms": lat.p99_ms,
        "errors": len(results) - len(ok),
    }
    costs = cost_stats([r["usage"] for r in ok])
    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "app_version": __version__,
        "environment": {
            "python": platform.python_version(),
            "machine": platform.machine(),
            "llm_providers": sorted(
                {f"{r['model']['provider']}:{r['model']['name']}" for r in ok if r["model"]}
            ),
            "embedder": "hashing-v1"
            if settings.embeddings.provider == "hashing"
            else settings.embeddings.model,
        },
        "cases": len(results),
        "summary": summary,
        "latency": lat.model_dump(),
        "cost": costs.model_dump(),
        "failures": [
            {
                "id": r["case"]["id"],
                "reasons": r.get("agent", {}).get("failure_reasons") or r.get("error"),
            }
            for r in results
            if "error" in r or not r["agent"]["success"]
        ],
        "results": results,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "eval_report.json").write_text(json.dumps(report, indent=2, default=str))
    (out_dir / "eval_report.md").write_text(render_markdown(report))
    return report


def check_gates(summary: dict[str, Any]) -> list[str]:
    failures = []
    for metric, rule in json.loads(THRESHOLDS.read_text()).items():
        value = summary.get(metric)
        if value is None:
            continue
        if "min" in rule and value < rule["min"]:
            failures.append(f"{metric}={value} < {rule['min']}")
        if "max" in rule and value > rule["max"]:
            failures.append(f"{metric}={value} > {rule['max']}")
    return failures


def render_markdown(report: dict[str, Any]) -> str:
    s, lat, cost = report["summary"], report["latency"], report["cost"]
    env = report["environment"]
    per_req = cost["avg_cost_per_request_usd"]
    per_req = "n/a" if per_req is None else per_req
    lines = [
        "# Evaluation report",
        "",
        f"Generated {report['generated_at']} · app {report['app_version']} · "
        f"{report['cases']} cases",
        f"Models: {', '.join(env['llm_providers'])} · embedder: {env['embedder']}",
        "",
        "> Measured on the sample corpus and golden set in this repository, on this machine. "
        "These are not production metrics.",
        "",
        "| Metric | Value |",
        "|---|---|",
    ]
    lines += [f"| {k} | {v} |" for k, v in s.items()]
    lines += [
        "",
        f"Latency: p50 {lat['p50_ms']} ms · p95 {lat['p95_ms']} ms · "
        f"p99 {lat['p99_ms']} ms (n={lat['count']})",
        f"Tokens: {cost['avg_tokens_per_request']} per request · cost per request: {per_req}"
        + (f" ({cost['note']})" if cost.get("note") else ""),
        "",
        "## Failures",
        "",
    ]
    lines += [f"- `{f['id']}`: {f['reasons']}" for f in report["failures"]] or ["None."]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--password", default="demo-Passw0rd!", help="seed users' password")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--out", type=Path, default=ROOT / "reports")
    parser.add_argument("--gate", action="store_true", help="fail on threshold violations")
    args = parser.parse_args()
    report = run(password=args.password, limit=args.limit, out_dir=args.out)
    print(render_markdown(report))
    if args.gate:
        failures = check_gates(report["summary"])
        if failures:
            print("QUALITY GATE FAILED:\n  " + "\n  ".join(failures))
            sys.exit(1)
        print("Quality gate passed.")


if __name__ == "__main__":
    main()
