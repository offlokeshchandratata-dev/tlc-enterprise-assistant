"""Seed demo data: users (with different roles/departments/clearances),
operational data for the SQL agent, and the sample document corpus.

Idempotent: safe to run repeatedly. Refuses to run in staging/prod.

    python -m app.scripts.seed            # everything
    python -m app.scripts.seed --no-docs  # users + operational data only
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.config.settings import get_settings
from app.database.models import (
    Incident,
    Role,
    SecurityLevel,
    ServiceStatus,
    SupportTicket,
    User,
)
from app.database.postgres import PostgresDatabase
from app.ingestion.embeddings.embedder import build_embedder
from app.ingestion.pipeline import DuplicateDocumentError, IngestionPipeline, UploadRequest
from app.monitoring.logging import configure_logging, get_logger
from app.security.auth import hash_password
from app.security.rbac import Principal

logger = get_logger("seed")
CORPUS_DIR = Path(__file__).resolve().parents[2] / "data" / "sample_corpus"

DEMO_USERS = [
    # username, full name, roles, departments, clearance
    ("alice", "Alice Chen (SRE)", [Role.EDITOR], ["engineering"], SecurityLevel.INTERNAL),
    ("bob", "Bob Patel (Support)", [Role.VIEWER], ["support"], SecurityLevel.INTERNAL),
    ("carol", "Carol Diaz (HR)", [Role.EDITOR], ["hr"], SecurityLevel.RESTRICTED),
    (
        "dave",
        "Dave Kim (Security)",
        [Role.VIEWER],
        ["security", "engineering"],
        SecurityLevel.CONFIDENTIAL,
    ),
    ("admin", "Platform Admin", [Role.ADMIN], ["engineering"], SecurityLevel.RESTRICTED),
]

SERVICES = [
    ("payments-api", "operational", None),
    ("auth-service", "operational", None),
    ("search-service", "degraded", "Elevated P99 latency during reindex"),
    ("orders-api", "operational", None),
    ("checkout-web", "operational", None),
    ("notification-service", "outage", "Email provider returning 5xx; SMS unaffected"),
]


def _incidents(now: datetime) -> list[dict[str, object]]:
    rows = [
        (
            "INC-2291",
            "Payments API 502 errors after release 4.18",
            "payments-api",
            "SEV2",
            "resolved",
            "payments",
            207,
            0.8,
            "Retry wrapper leaked gateway connections, exhausting the pool.",
        ),
        (
            "INC-2310",
            "Login failures due to expired signing key",
            "auth-service",
            "SEV1",
            "resolved",
            "identity",
            160,
            0.5,
            "Signing key rotation job failed silently; active key expired.",
        ),
        (
            "INC-2334",
            "Search latency above 3s during reindex",
            "search-service",
            "SEV3",
            "resolved",
            "search",
            120,
            3.0,
            "Reindex job scheduled during business hours.",
        ),
        (
            "INC-2350",
            "Checkout payment timeouts in EU region",
            "payments-api",
            "SEV2",
            "resolved",
            "payments",
            75,
            1.2,
            "Gateway vendor regional outage.",
        ),
        (
            "INC-2361",
            "Notification emails delayed",
            "notification-service",
            "SEV3",
            "resolved",
            "platform",
            60,
            6.0,
            "Kafka consumer lag after a poison message.",
        ),
        (
            "INC-2378",
            "Orders API 429 spikes for one partner",
            "orders-api",
            "SEV4",
            "resolved",
            "platform",
            41,
            2.0,
            "Partner retried without backoff and exceeded the rate limit.",
        ),
        (
            "INC-2390",
            "Payments API elevated latency",
            "payments-api",
            "SEV3",
            "resolved",
            "payments",
            21,
            1.5,
            "Missing index on transactions(merchant_id, created_at).",
        ),
        (
            "INC-2402",
            "Search P99 latency alert",
            "search-service",
            "SEV3",
            "mitigated",
            "search",
            3,
            None,
            None,
        ),
        (
            "INC-2405",
            "Email provider returning 5xx",
            "notification-service",
            "SEV2",
            "open",
            "platform",
            0.2,
            None,
            None,
        ),
    ]
    out = []
    for key, title, svc, sev, status, team, days_ago, dur_h, cause in rows:
        started = now - timedelta(days=float(days_ago))
        out.append(
            {
                "incident_key": key,
                "title": title,
                "service": svc,
                "severity": sev,
                "status": status,
                "team": team,
                "started_at": started,
                "resolved_at": started + timedelta(hours=float(dur_h)) if dur_h else None,
                "root_cause": cause,
                "summary": title,
            }
        )
    return out


def _tickets(now: datetime) -> list[dict[str, object]]:
    specs = [
        ("payments", "payments-api", "P2", "open", 2, "Refund webhook retried twice"),
        ("payments", "payments-api", "P3", "in_progress", 5, "Add pool utilisation alert"),
        ("payments", "payments-api", "P1", "closed", 207, "502 errors at checkout"),
        ("payments", "checkout-web", "P3", "open", 9, "Apple Pay button misaligned on Safari"),
        ("identity", "auth-service", "P2", "open", 1, "SSO failures for Globex tenant"),
        (
            "identity",
            "auth-service",
            "P3",
            "closed",
            30,
            "Token refresh returns 401 intermittently",
        ),
        ("identity", "auth-service", "P4", "open", 12, "Update password policy copy"),
        ("search", "search-service", "P2", "in_progress", 3, "Search latency above 2s"),
        ("search", "search-service", "P3", "open", 14, "Wildcard queries from one client"),
        ("platform", "notification-service", "P1", "open", 0.2, "Emails not delivered"),
        ("platform", "orders-api", "P3", "closed", 41, "Partner hitting 429s"),
        ("platform", "orders-api", "P4", "open", 20, "Document idempotency key behaviour"),
        ("support", "checkout-web", "P3", "open", 4, "Customer cannot apply discount code"),
        ("support", "orders-api", "P3", "closed", 18, "Order cancellation not reflected"),
        ("support", "payments-api", "P2", "open", 6, "Duplicate charge reported by customer"),
    ]
    out = []
    for i, (team, svc, pri, status, days_ago, title) in enumerate(specs, start=1):
        created = now - timedelta(days=float(days_ago))
        out.append(
            {
                "ticket_key": f"TCK-{1000 + i}",
                "title": title,
                "service": svc,
                "team": team,
                "priority": pri,
                "status": status,
                "created_at": created,
                "closed_at": created + timedelta(days=1) if status == "closed" else None,
                "created_by": "seed",
                "description": title,
            }
        )
    return out


async def seed_users(db: PostgresDatabase, password: str) -> None:
    async with db.session() as s:
        for username, name, roles, depts, clearance in DEMO_USERS:
            existing = await s.scalar(select(User).where(User.username == username))
            if existing:
                continue
            s.add(
                User(
                    username=username,
                    full_name=name,
                    email=f"{username}@example.com",
                    password_hash=hash_password(password),
                    roles=[r.value for r in roles],
                    departments=depts,
                    clearance_level=int(clearance),
                )
            )
    logger.info("seed.users", count=len(DEMO_USERS))


async def seed_operational(db: PostgresDatabase) -> None:
    now = datetime.now(UTC)
    async with db.session() as s:
        await s.execute(insert(Incident).values(_incidents(now)).on_conflict_do_nothing())
        await s.execute(insert(SupportTicket).values(_tickets(now)).on_conflict_do_nothing())
        await s.execute(
            insert(ServiceStatus)
            .values([{"service": a, "status": b, "notes": c} for a, b, c in SERVICES])
            .on_conflict_do_nothing()
        )
    logger.info("seed.operational_data")


async def seed_documents(db: PostgresDatabase) -> None:
    settings = get_settings()
    embedder = build_embedder(settings.embeddings, settings.llm)
    pipeline = IngestionPipeline(db, embedder, settings.rag)
    async with db.session() as s:
        admin = await s.scalar(select(User).where(User.username == "admin"))
    assert admin is not None, "seed users first"
    principal = Principal(
        user_id=admin.id,
        username=admin.username,
        roles=frozenset(admin.roles),
        departments=frozenset({"engineering", "hr", "security", "support", "all"}),
        clearance_level=admin.clearance_level,
    )
    manifest = json.loads((CORPUS_DIR / "manifest.json").read_text())
    for entry in manifest:
        data = (CORPUS_DIR / entry["file"]).read_bytes()
        try:
            doc = await pipeline.register_upload(
                UploadRequest(
                    filename=entry["file"],
                    data=data,
                    department=entry["department"],
                    security_level=entry["security_level"],
                    doc_type=entry["doc_type"],
                    source=f"kb://sample_corpus/{entry['file']}",
                ),
                principal,
            )
        except DuplicateDocumentError:
            continue
        result = await pipeline.process(doc.id)
        logger.info(
            "seed.document", file=entry["file"], status=result.status, chunks=result.chunk_count
        )
    await embedder.aclose()


async def main(with_docs: bool) -> None:
    settings = get_settings()
    configure_logging(
        level="INFO",
        json_logs=False,
        service="seed",
        environment=settings.environment.value,
        version="-",
    )
    if settings.is_production_like:
        raise SystemExit("Refusing to seed demo data into staging/prod")
    password = os.environ.get("SEED_DEFAULT_PASSWORD", "demo-Passw0rd!")
    db = PostgresDatabase(settings.postgres, application_name="seed")
    await db.connect()
    try:
        await seed_users(db, password)
        await seed_operational(db)
        if with_docs:
            await seed_documents(db)
    finally:
        await db.disconnect()
    print(
        "Seeded. Demo users:",
        ", ".join(u[0] for u in DEMO_USERS),
        "(password from SEED_DEFAULT_PASSWORD)",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-docs", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(with_docs=not args.no_docs))
