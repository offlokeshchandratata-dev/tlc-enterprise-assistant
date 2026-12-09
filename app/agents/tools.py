"""Tools the Tool Agent can call.

Every tool declares a JSON schema (sent to the LLM for function calling), a
Pydantic model that *re-validates* the arguments the model produced (never
trust model output), and whether it needs human approval. Read-only tools run
immediately; write tools become a ``PendingAction`` that a human approves.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select, union

from app.database.models import (
    Incident,
    PendingAction,
    SecurityLevel,
    ServiceStatus,
    SupportTicket,
)
from app.database.postgres import PostgresDatabase
from app.llm.llm_provider import ToolSpec
from app.monitoring import metrics
from app.security.rbac import Principal


class ServiceStatusArgs(BaseModel):
    service: str = Field(min_length=2, max_length=64)


class SearchIncidentsArgs(BaseModel):
    service: str = Field(min_length=2, max_length=64)
    limit: int = Field(default=5, ge=1, le=20)


class CreateTicketArgs(BaseModel):
    title: str = Field(min_length=5, max_length=200)
    service: str = Field(min_length=2, max_length=64)
    team: str = Field(min_length=2, max_length=64)
    priority: Literal["P1", "P2", "P3", "P4"] = "P3"
    description: str = Field(min_length=5, max_length=4000)


@dataclass(frozen=True)
class ToolContext:
    db: PostgresDatabase
    principal: Principal
    session_id: uuid.UUID | None


Handler = Callable[[BaseModel, ToolContext], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Handler
    requires_approval: bool = False

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.name,
            description=self.description,
            parameters=self.args_model.model_json_schema(),
        )


# ------------------------------------------------------------------ handlers


async def _service_status(args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
    assert isinstance(args, ServiceStatusArgs)
    async with ctx.db.session() as s:
        row = await s.get(ServiceStatus, args.service)
    if row is None:
        return {"found": False, "service": args.service}
    return {
        "found": True,
        "service": row.service,
        "status": row.status,
        "notes": row.notes,
        "updated_at": row.updated_at.isoformat(),
    }


async def _search_incidents(args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
    assert isinstance(args, SearchIncidentsArgs)
    async with ctx.db.session() as s:
        rows = await s.scalars(
            select(Incident)
            .where(Incident.service == args.service)
            .order_by(Incident.started_at.desc())
            .limit(args.limit)
        )
        incidents = [
            {
                "incident_key": r.incident_key,
                "title": r.title,
                "severity": r.severity,
                "status": r.status,
                "started_at": r.started_at.date().isoformat(),
                "root_cause": r.root_cause,
            }
            for r in rows
        ]
    return {"service": args.service, "incidents": incidents}


async def _create_ticket(args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
    assert isinstance(args, CreateTicketArgs)
    async with ctx.db.session() as s:
        next_id = int(await s.scalar(select(func.coalesce(func.max(SupportTicket.id), 0))) or 0) + 1
        ticket = SupportTicket(
            ticket_key=f"TCK-{1000 + next_id}",
            title=args.title,
            service=args.service,
            team=args.team,
            priority=args.priority,
            status="open",
            created_by=ctx.principal.username,
            description=args.description,
        )
        s.add(ticket)
    return {"ticket_key": ticket.ticket_key, "status": "open", "priority": args.priority}


TOOLS: dict[str, Tool] = {
    t.name: t
    for t in (
        Tool(
            "get_service_status",
            "Get the live operational status (operational/degraded/outage) of a service.",
            ServiceStatusArgs,
            _service_status,
        ),
        Tool(
            "search_incidents",
            "List the most recent incidents for a service with severity, status and root cause.",
            SearchIncidentsArgs,
            _search_incidents,
        ),
        Tool(
            "create_ticket",
            "Create a support ticket for a team. Requires human approval before it is created.",
            CreateTicketArgs,
            _create_ticket,
            requires_approval=True,
        ),
    )
}


class ToolExecutor:
    def __init__(self, db: PostgresDatabase, *, approval_required: bool = True) -> None:
        self._db = db
        self._approval_required = approval_required

    @staticmethod
    def specs() -> list[ToolSpec]:
        return [t.spec() for t in TOOLS.values()]

    async def run(self, name: str, raw_args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        tool = TOOLS.get(name)
        if tool is None:
            metrics.TOOL_CALLS.labels("unknown", "rejected").inc()
            return {"tool": name, "ok": False, "error": "unknown tool"}
        # Operational data (status, incidents, tickets) is classified INTERNAL.
        if ctx.principal.clearance_level < SecurityLevel.INTERNAL:
            metrics.TOOL_CALLS.labels(name, "forbidden").inc()
            return {"tool": name, "ok": False, "error": "insufficient clearance"}
        try:
            args = tool.args_model.model_validate(raw_args)
        except ValidationError as exc:
            metrics.TOOL_CALLS.labels(name, "invalid_args").inc()
            return {"tool": name, "ok": False, "error": f"invalid arguments: {exc.errors()[:3]}"}

        if tool.requires_approval and self._approval_required:
            action = PendingAction(
                id=uuid.uuid4(),
                session_id=ctx.session_id,
                user_id=ctx.principal.user_id,
                tool_name=name,
                arguments=args.model_dump(),
                status="pending",
            )
            async with self._db.session() as s:
                s.add(action)
            metrics.TOOL_CALLS.labels(name, "pending_approval").inc()
            return {
                "tool": name,
                "ok": True,
                "pending_approval": True,
                "action_id": str(action.id),
                "arguments": args.model_dump(),
            }

        started = time.perf_counter()
        try:
            result = await tool.handler(args, ctx)
        except Exception as exc:  # noqa: BLE001 - tool failures are reported, not raised
            metrics.TOOL_CALLS.labels(name, "error").inc()
            return {"tool": name, "ok": False, "error": type(exc).__name__}
        metrics.TOOL_CALLS.labels(name, "ok").inc()
        return {
            "tool": name,
            "ok": True,
            "result": result,
            "ms": round((time.perf_counter() - started) * 1000, 2),
        }

    async def execute_approved(self, action: PendingAction, ctx: ToolContext) -> dict[str, Any]:
        tool = TOOLS[action.tool_name]
        args = tool.args_model.model_validate(action.arguments)
        result = await tool.handler(args, ctx)
        metrics.TOOL_CALLS.labels(action.tool_name, "approved_executed").inc()
        return result


class Catalog:
    """Known services and teams (for prompts, offline routing and validation).
    Cached briefly; these change rarely."""

    def __init__(self, db: PostgresDatabase, ttl_s: float = 300) -> None:
        self._db = db
        self._ttl = ttl_s
        self._cached: tuple[float, list[str], list[str]] | None = None

    async def get(self) -> tuple[list[str], list[str]]:
        now = time.monotonic()
        if self._cached and now - self._cached[0] < self._ttl:
            return self._cached[1], self._cached[2]
        async with self._db.session() as s:
            services = sorted(await s.scalars(select(ServiceStatus.service)))
            team_q = union(
                select(SupportTicket.team).distinct(), select(Incident.team).distinct()
            ).subquery()
            teams = sorted(await s.scalars(select(team_q.c[0])))
        self._cached = (now, list(services), list(teams))
        return list(services), list(teams)


def summarize_tool_result(result: dict[str, Any]) -> str:
    """Turn a tool result into a plain-text fact for the response generator."""
    name = result.get("tool")
    if not result.get("ok"):
        return f"Tool {name} failed: {result.get('error')}"
    if result.get("pending_approval"):
        a = result["arguments"]
        return (
            f"A {a.get('priority')} ticket '{a.get('title')}' for team {a.get('team')} "
            f"(service {a.get('service')}) has been prepared and is awaiting human approval "
            f"(action id {result['action_id']})."
        )
    data = result["result"]
    if name == "get_service_status":
        if not data.get("found"):
            return f"No status information exists for service {data['service']}."
        notes = f" Notes: {data['notes']}." if data.get("notes") else ""
        return f"Live status of {data['service']}: {data['status']}.{notes}"
    if name == "search_incidents":
        items = data.get("incidents", [])
        if not items:
            return f"No incidents found for {data['service']}."
        parts = [
            f"{i['incident_key']} ({i['severity']}, {i['status']}, {i['started_at']}): {i['title']}"
            + (f"; root cause: {i['root_cause']}" if i.get("root_cause") else "")
            for i in items
        ]
        return f"Recent incidents for {data['service']}: " + " | ".join(parts)
    return f"{name}: {data}"
