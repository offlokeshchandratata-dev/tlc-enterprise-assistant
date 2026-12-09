# Phase 5 — LangGraph agents

## 1. What we built

```
START → router ─┬─ knowledge / troubleshooting / summarization → rag_agent ─┬─ needs live data → tool_agent ┐
                ├─ sql → sql_agent ── (failure → rag_agent) ───────────────┤                               │
                └─ tool → tool_agent ── (nothing to call → rag_agent) ─────┘                               │
                                       response_agent (draft) ◄──────────────────────────────────────────┘
                                              ↓
                                       validation_agent ── unfaithful & attempts < 2 → response_agent (strict)
                                              ↓
                                         finalize → END
```

| Agent | Job |
|---|---|
| Router | classify into knowledge / troubleshooting / summarization / sql / tool (fast model, JSON) |
| RAG | rewrite + hybrid retrieval; decides whether live tools are needed (troubleshooting a named service) |
| SQL | text-to-SQL over incidents/tickets/status, validated and read-only |
| Tool | function calling: `get_service_status`, `search_incidents`, `create_ticket` (approval required) |
| Response | draft grounded answer (sources + facts); finalize with output guardrails and confidence |
| Validation | faithfulness check; one strict regeneration; else flag for human review |

## 2. Files

`app/agents/*`, `app/graphs/knowledge_graph.py`, `app/api/actions.py` (human-in-the-loop),
`app/prompts/agent_prompts.py`.

## 3. Key code explained

* **State** (`agents/state.py`) is a `TypedDict`; nodes return partial updates.
  `steps` uses an additive reducer so each node appends `{node, ms, detail}` — the
  trace is returned in the API response and shown in the UI.
* **Router** falls back to `knowledge` on unparseable output or confidence < 0.5:
  the safest path only reads documents the user can already see.
* **Conditional edges** are plain functions (`route_after_classify`, …) — unit-testable
  without running the graph.
* **SQL safety** (`validate_sql`): sqlglot AST → exactly one `SELECT`, no DML/DDL/
  `SELECT INTO`/row locks, tables ⊆ {incidents, support_tickets, service_status}
  (CTE names excluded), no unknown functions (blocks `pg_sleep`, `dblink`), LIMIT
  forced ≤ 50. Executed with `SET TRANSACTION READ ONLY` + 3s `statement_timeout`.
* **Tools** declare a JSON schema for the model *and* a Pydantic model that
  re-validates the model's arguments. Operational data requires INTERNAL clearance.
* **Human-in-the-loop**: `create_ticket` returns `pending_approval` with an action id.
  `POST /api/v1/actions/{id}/approve` (admin, not the requester) executes it with the
  *stored* arguments — the model can't change them after approval.
* **Validation loop**: `route_after_validation` regenerates once with stricter
  instructions; if it still fails, `finalize` appends a visible warning and sets
  `needs_human_review`.

## 4. Why production-appropriate

Deterministic control flow around non-deterministic models; every hop traced;
least privilege for each capability; failures degrade to safer paths; writes need a
human; the graph is a pure function of its injected dependencies (testable).

## 5. Alternatives and trade-offs

| Decision | Alternative | Trade-off |
|---|---|---|
| Explicit graph (router + specialists) | One ReAct agent with all tools | ReAct is flexible but less predictable, harder to test and secure |
| Approval table + API | LangGraph `interrupt()` with a checkpointer | Interrupts are elegant; a table works across replicas and integrates with audit/UI without a checkpoint store |
| sqlglot validation + read-only txn + DB role | Pre-built query templates only | Templates are safest but rigid; validation keeps flexibility with bounded risk |
| Single strict retry | Multiple retries; self-consistency voting | More retries cost latency/tokens with diminishing returns |

## 6. Commands

```bash
pytest tests/unit/test_agents.py -q          # routing, SQL safety, offline model, citations
pytest tests/e2e/test_api.py -q -k "troubleshooting or sql_path or four_eyes"
```

## 7. Expected output (real)

```
>>> payments-api is returning 502 errors, what should I do?
    path: router > rag_agent > tool_agent > response_agent.draft > validation_agent > response_agent.finalize
    Live status of payments-api: operational.
    Recent incidents for payments-api: INC-2390 (SEV3, resolved, …) | INC-2350 … | INC-2291 …
    Likely cause: Release 4.18 of payments-api introduced a retry wrapper … [1].
    Steps:
    1. Check the "Gateway pool utilisation" panel on the Payments Grafana dashboard … [3].
    2. Check recent deploys with `kubectl rollout history deployment/payments-api -n payments` … [3].
    3. If a deploy is the likely cause, roll back with `kubectl rollout undo …` [3].

>>> How many open tickets does each team have?
    sql: SELECT team, COUNT(*) AS count FROM support_tickets WHERE status IN ('open', 'in_progress')
         GROUP BY team ORDER BY count DESC LIMIT 10

>>> Create a P2 ticket for the payments team about adding a gateway pool alert on payments-api
    … has been prepared and is awaiting human approval (action id 17e5e08f-…)
self-approve: 403   admin approve: 200 executed {'ticket_key': 'TCK-1016', 'status': 'open', 'priority': 'P2'}
```

## 8. Interview questions

1. **Why LangGraph over a plain chain?** Branching, loops (validation retry), typed state and a trace — with explicit, testable edges.
2. **How do you make text-to-SQL safe?** Schema allowlist in the prompt, AST validation, read-only transaction, timeouts, row limits, read-only DB role, no DDL/DML.
3. **How do you stop an agent from taking harmful actions?** Tool allowlist, argument re-validation, least privilege, human approval for writes, four-eyes, audit.
4. **What if the router is wrong?** Low confidence → knowledge path; SQL/tool failures fall back to RAG; routing accuracy is a tracked eval metric.
5. **How do you debug a bad answer?** The `steps` trace (route, rewritten query, chunks, tools, validation) + request id in logs + OTel trace.
6. **When would you add more autonomy (ReAct loops)?** For open-ended investigations, with step/token budgets, sandboxed tools and evaluation of tool-call success.
7. **How is human-in-the-loop implemented and why not inline?** Persisted pending actions with an approval API: survives restarts, works across replicas, fully audited.
