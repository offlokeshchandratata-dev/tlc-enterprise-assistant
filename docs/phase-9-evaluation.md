# Phase 9 — Evaluation

## 1. What we built

A runner (`python -m app.evaluation.run [--gate]`) that drives a labelled golden set
through the real API and retriever and scores:

| Module | Metrics |
|---|---|
| `retrieval_eval.py` | precision@k, recall@k, MRR, nDCG@k, context relevance, **ACL leakage** |
| `response_eval.py` | faithfulness, hallucination (unsupported claim *or* answering the unanswerable), answer relevance, key-fact recall, refusal correctness, forbidden terms; optional LLM-as-judge |
| `agent_eval.py` | intent (routing) accuracy, end-to-end agent success, tool-call success |
| `latency_eval.py` | p50 / p95 / p99 (nearest-rank), mean, max |
| `cost_eval.py` | tokens/request, input/output split, tokens by model, cost/request (null if any price unknown) |

Dataset: `data/eval/golden_qa.jsonl` — 26 cases across users and paths: 16 RAG,
1 summarisation, 4 access-control (3 must be refused, 1 must succeed for HR),
1 out-of-domain, 2 SQL, 2 tool. Thresholds: `data/eval/thresholds.json`.

## 2. Key code explained

* **Labels at document level** — `relevant_docs` and `forbidden_docs` by title;
  a chunk is relevant if its document is. Simple to author and review.
* **Faithfulness evidence** = retrieved passages + the tool/SQL facts the model
  received (the API returns `facts`). Judged per line and sentence: a claim is
  supported when ≥60% of its content terms occur in one evidence passage.
* **Hallucination** is broader than unsupported claims: answering a question the
  user has no accessible answer for counts too.
* **Agent success** requires correct intent, required key facts, a relevant
  citation (when labelled), no forbidden citations or terms, no leakage, and no
  failed tool calls.
* **Gate** — `--gate` exits 1 on any threshold violation; CI runs it on every PR
  (offline model) and after every dev deploy (real models, in-cluster job).

## 3. Results (real run, this machine)

Offline model + hashing embeddings + sample corpus. **Not production metrics.**

```
retrieval_precision_at_k 0.463   retrieval_recall_at_k 1.0   retrieval_mrr 0.9722   retrieval_ndcg_at_k 0.9763
context_relevance 0.2631         acl_leakage_count 0         answer_relevance 0.3431 key_fact_recall 1.0
faithfulness 1.0                 hallucination_rate 0.0      refusal_accuracy 1.0    intent_accuracy 1.0
agent_success_rate 1.0           tool_call_success_rate 1.0
latency p50 12.19 ms · p95 19.98 ms · p99 50.1 ms (n=26) · ~1,369 tokens/request (estimated) · cost $0 (offline)
Quality gate passed.
```

How it got there — the first run **failed the gate** (hallucination 0.23, agent
success 0.69), which surfaced real defects:

* the faithfulness checker wasn't given tool/SQL facts → fixed by returning `facts`;
* three routing mistakes (e.g. "What does error AUTH-503 mean?" sent to
  troubleshooting; a support user's runbook question triggering live tools);
* read-only tools lacked a clearance check → added.

**Caveats:** the offline model is extractive, so faithfulness ≈ 1 by construction;
routing rules were adjusted using this same set (risk of overfitting — keep a
held-out set); latency excludes real model calls; answer relevance uses lexical
embeddings. Re-run with hosted models (`LLM__*` keys) for meaningful quality numbers.

## 4. Why production-appropriate

Evaluation is code, runs in CI, blocks bad releases, covers security (leakage)
alongside quality, and reports cost/latency with the same harness.

## 5. Alternatives and trade-offs

| Decision | Alternative | Trade-off |
|---|---|---|
| Lexical faithfulness judge | LLM-as-judge (RAGAS, DeepEval, TruLens) | LLM judges catch paraphrase but cost money and drift; we offer both |
| Document-level relevance labels | Passage-level labels | Passage labels are precise but expensive to author |
| Static golden set | Production sampling + human review | Production data reflects real usage; needs privacy handling and labelling |

## 6. Commands

```bash
make eval            # report → reports/eval_report.{json,md}
make eval-gate       # fail on thresholds (CI)
pytest tests/unit/test_evaluation.py -q   # the metrics themselves are tested
```

## 7. Interview questions

1. **How do you measure hallucination?** Claim-level support against evidence + answering unanswerable questions; trend it per release.
2. **Retrieval vs generation failures — how do you tell them apart?** Score retrieval separately (recall@k/MRR). Good retrieval + unfaithful answer = generation problem.
3. **Why is precision@k low but the system good?** k=6 chunks with ~1 relevant document; recall/MRR matter more for RAG, precision guides k.
4. **How do you avoid overfitting to the eval set?** Held-out set, periodic refresh from production feedback, review failures not just scores.
5. **How do you evaluate agents?** Routing accuracy, task success, tool-call success, step counts, latency/cost per path.
6. **Where does evaluation run?** Offline in CI per PR; online against dev with real models post-deploy; sampled production with LLM judges.
7. **How do you report latency?** Percentiles (p50/p95/p99) not averages; separate LLM time from retrieval/app time.
