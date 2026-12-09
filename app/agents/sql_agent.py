"""SQL Agent: natural language → validated, read-only SQL → facts.

Text-to-SQL is the riskiest agent capability, so it is layered:
1. The model only sees an allowlisted schema (incidents, tickets, status).
2. The generated SQL is parsed (sqlglot AST, not regex) and rejected unless it
   is a single SELECT touching only allowlisted tables, with no unknown
   functions (blocks ``pg_sleep``, ``dblink``, ``pg_read_file``...), no
   ``SELECT INTO`` and no row locks. LIMIT is forced to ≤ 50.
3. It executes in a READ ONLY transaction with a short statement timeout.
4. In production the connection also uses a DB role that only has SELECT on
   these tables — the database enforces what the parser checks.
"""

from __future__ import annotations

import json
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import sqlglot
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlglot import exp
from sqlglot.errors import ParseError

from app.agents.state import AgentState
from app.agents.tools import Catalog
from app.database.models import SecurityLevel
from app.database.postgres import PostgresDatabase
from app.llm.llm_provider import LLMRequest, LLMTask, LLMUnavailableError
from app.llm.model_router import LLMGateway
from app.prompts.agent_prompts import build_sql_messages

ALLOWED_TABLES = frozenset({"incidents", "support_tickets", "service_status"})
MAX_ROWS = 50
STATEMENT_TIMEOUT_MS = 3000


class UnsafeSQLError(ValueError):
    pass


def validate_sql(sql: str) -> str:
    """Return a safe, normalised SQL string or raise ``UnsafeSQLError``."""
    try:
        statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except ParseError as exc:
        raise UnsafeSQLError(f"unparseable SQL: {exc}") from exc
    if len(statements) != 1:
        raise UnsafeSQLError("exactly one statement is allowed")
    tree = statements[0]
    if not isinstance(tree, exp.Select):
        raise UnsafeSQLError(f"only SELECT is allowed, got {type(tree).__name__}")
    for node_type in (exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create, exp.Command):
        if tree.find(node_type) is not None:
            raise UnsafeSQLError(f"{node_type.__name__} is not allowed")
    if tree.find(exp.Into) is not None or tree.find(exp.Lock) is not None:
        raise UnsafeSQLError("SELECT INTO and row locks are not allowed")
    cte_names = {cte.alias_or_name for cte in tree.find_all(exp.CTE)}
    tables = {t.name for t in tree.find_all(exp.Table)} - cte_names
    if not tables:
        raise UnsafeSQLError("query must read from an allowed table")
    forbidden = tables - ALLOWED_TABLES
    if forbidden:
        raise UnsafeSQLError(f"tables not allowed: {sorted(forbidden)}")
    unknown_funcs = {f.name.lower() for f in tree.find_all(exp.Anonymous)}
    if unknown_funcs:
        raise UnsafeSQLError(f"functions not allowed: {sorted(unknown_funcs)}")

    limit = tree.args.get("limit")
    current = None
    if isinstance(limit, exp.Limit) and isinstance(limit.expression, exp.Literal):
        try:
            current = int(limit.expression.this)
        except ValueError:
            current = None
    if current is None or current > MAX_ROWS:
        tree = tree.limit(MAX_ROWS)
    return tree.sql(dialect="postgres")


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def rows_to_facts(columns: list[str], rows: list[dict[str, Any]]) -> list[str]:
    if not rows:
        return ["The database query returned no rows."]
    if len(rows) == 1 and len(columns) == 1:
        return [f"Database result: {columns[0]} = {rows[0][columns[0]]}."]
    lines = [f"Database query returned {len(rows)} row(s):"]
    for r in rows[:20]:
        lines.append("; ".join(f"{c}={r[c]}" for c in columns if r.get(c) is not None))
    if len(rows) > 20:
        lines.append(f"(+{len(rows) - 20} more rows)")
    return lines


class SQLAgent:
    def __init__(self, gateway: LLMGateway, db: PostgresDatabase, catalog: Catalog) -> None:
        self._gateway = gateway
        self._db = db
        self._catalog = catalog

    async def __call__(self, state: AgentState) -> dict[str, Any]:
        started = time.perf_counter()
        detail: dict[str, Any] = {}

        def done(update: dict[str, Any]) -> dict[str, Any]:
            update["steps"] = [
                {
                    "node": "sql_agent",
                    "ms": round((time.perf_counter() - started) * 1000, 2),
                    "detail": detail,
                }
            ]
            return update

        if state["principal"].clearance_level < SecurityLevel.INTERNAL:
            detail["error"] = "insufficient clearance for operational data"
            return done({"sql": {"error": detail["error"]}, "facts": [], "intent": "knowledge"})

        services, teams = await self._catalog.get()
        question = state["question"]
        try:
            resp = await self._gateway.complete(
                LLMRequest(
                    task=LLMTask.SQL,
                    messages=build_sql_messages(question=question, services=services, teams=teams),
                    json_mode=True,
                    max_tokens=300,
                    hints={"question": question, "services": services, "teams": teams},
                )
            )
            state["usage"].record(LLMTask.SQL, resp)
            raw_sql = str(json.loads(resp.text)["sql"])
            safe_sql = validate_sql(raw_sql)
        except (LLMUnavailableError, ValueError, KeyError, TypeError) as exc:
            # UnsafeSQLError is a ValueError. Fall back to document search.
            detail.update(error=str(exc)[:300], fallback="knowledge")
            return done({"sql": {"error": str(exc)[:300]}, "facts": [], "intent": "knowledge"})

        detail["sql"] = safe_sql
        try:
            async with self._db.session() as session:
                await session.execute(text("SET TRANSACTION READ ONLY"))
                await session.execute(text(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}"))
                result = await session.execute(text(safe_sql))
                columns = list(result.keys())
                rows = [
                    {c: _jsonable(v) for c, v in zip(columns, r, strict=True)} for r in result.all()
                ]
        except SQLAlchemyError as exc:
            detail.update(error=type(exc).__name__, fallback="knowledge")
            return done(
                {
                    "sql": {"query": safe_sql, "error": type(exc).__name__},
                    "facts": [],
                    "intent": "knowledge",
                }
            )

        detail["rows"] = len(rows)
        return done(
            {
                "sql": {"query": safe_sql, "columns": columns, "rows": rows},
                "facts": rows_to_facts(columns, rows),
            }
        )


def route_after_sql(state: AgentState) -> str:
    """If SQL failed, fall back to document retrieval; else answer from rows."""
    return "rag_agent" if state.get("intent") == "knowledge" else "response_agent"
