"""Retrieval, access control, RAG answers, sessions and rate limiting on real
Postgres/pgvector + Redis with the seeded sample corpus."""

from __future__ import annotations

import uuid

import pytest

from app.config.settings import Settings
from app.database.postgres import PostgresDatabase
from app.database.redis import RedisClient
from app.database.vector_store import PgVectorStore, SearchFilters
from app.ingestion.embeddings.embedder import HashingEmbedder
from app.llm.model_router import LLMGateway
from app.llm.offline_provider import NOT_FOUND_ANSWER
from app.llm.usage import UsageTracker
from app.memory.session_service import SessionService
from app.rag.citation_service import CitationService
from app.rag.context_builder import ContextBuilder
from app.rag.query_rewriter import QueryRewriter
from app.rag.rag_service import RAGService
from app.rag.reranker import LexicalReranker
from app.rag.retriever import HybridRetriever
from app.security.prompt_guard import PromptGuard
from app.services.rate_limiter import RateLimiter, RateLimitExceededError
from tests.fakes import principal

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("seeded")]

ALICE = principal("alice", ("engineering",), 1)
BOB = principal("bob", ("support",), 1)
CAROL = principal("carol", ("hr",), 3)


def _rag(db: PostgresDatabase, settings: Settings) -> RAGService:
    gw = LLMGateway(settings.llm)
    return RAGService(
        retriever=HybridRetriever(PgVectorStore(db), HashingEmbedder(), candidate_k=20, rrf_k=60),
        reranker=LexicalReranker(),
        rewriter=QueryRewriter(gw),
        context_builder=ContextBuilder(PromptGuard()),
        citations=CitationService(),
        gateway=gw,
        settings=settings.rag,
    )


async def test_vector_search_is_acl_filtered(postgres: PostgresDatabase) -> None:
    store = PgVectorStore(postgres)
    emb = await HashingEmbedder().embed_query("salary band senior software engineer")
    alice_hits = await store.vector_search(emb, ALICE, None, 20)
    carol_hits = await store.vector_search(emb, CAROL, None, 20)
    assert all(h.department in {"engineering", "all"} and h.security_level <= 1 for h in alice_hits)
    assert not any(h.document_title == "Compensation Bands 2026" for h in alice_hits)
    assert carol_hits[0].document_title == "Compensation Bands 2026"


async def test_keyword_search_finds_exact_identifiers(postgres: PostgresDatabase) -> None:
    hits = await PgVectorStore(postgres).keyword_search("VPN-812", BOB, None, 5)
    assert hits and "VPN-812" in hits[0].content


async def test_metadata_filters(postgres: PostgresDatabase) -> None:
    emb = await HashingEmbedder().embed_query("errors")
    hits = await PgVectorStore(postgres).vector_search(
        emb, ALICE, SearchFilters(doc_types=["api_doc"]), 10
    )
    assert hits and {h.doc_type for h in hits} == {"api_doc"}


async def test_hybrid_rag_answers_with_citations(
    postgres: PostgresDatabase, live_settings: Settings
) -> None:
    rag = _rag(postgres, live_settings)
    usage = UsageTracker()
    r = await rag.retrieve("What was the root cause of INC-2291?", ALICE, history=[], usage=usage)
    assert r.chunks[0].document_title.startswith("Postmortem: INC-2291")
    g = await rag.generate(
        "What was the root cause of INC-2291?", r.context, intent="knowledge", usage=usage
    )
    assert g.grounded and g.citations.citations
    assert "retry wrapper" in g.text


async def test_no_access_means_no_answer(
    postgres: PostgresDatabase, live_settings: Settings
) -> None:
    rag = _rag(postgres, live_settings)
    usage = UsageTracker()
    q = "What is the salary band for a Senior Software Engineer?"
    r = await rag.retrieve(q, ALICE, history=[], usage=usage)
    g = await rag.generate(q, r.context, intent="knowledge", usage=usage)
    assert g.text == NOT_FOUND_ANSWER
    assert all(c.document_title != "Compensation Bands 2026" for c in r.chunks)


async def test_confidential_sources_force_private_model(
    postgres: PostgresDatabase, live_settings: Settings
) -> None:
    rag = _rag(postgres, live_settings)
    usage = UsageTracker()
    q = "What is the salary band for a Senior Software Engineer?"
    r = await rag.retrieve(q, CAROL, history=[], usage=usage)
    g = await rag.generate(q, r.context, intent="knowledge", usage=usage)
    assert g.sensitivity.value == "sensitive"
    assert g.provider in {"llama", "offline"}


async def test_follow_up_question_is_rewritten_with_history(
    postgres: PostgresDatabase, live_settings: Settings
) -> None:
    rag = _rag(postgres, live_settings)
    r = await rag.retrieve(
        "how do I fix it?",
        BOB,
        history=["I get VPN error VPN-812 every morning"],
        usage=UsageTracker(),
    )
    assert "vpn" in r.rewritten_query.lower()
    assert r.chunks and "VPN" in r.chunks[0].document_title


async def test_sessions_two_tier_memory(
    postgres: PostgresDatabase, redis: RedisClient, live_settings: Settings
) -> None:
    rag_settings = live_settings.rag.model_copy(
        update={"history_window_messages": 4, "summarize_after_messages": 6}
    )
    svc = SessionService(postgres, redis, LLMGateway(live_settings.llm), rag_settings)
    user = principal(f"sess-{uuid.uuid4().hex[:6]}")
    async with postgres.session() as s:  # sessions reference a real user row
        from app.database.models import User

        s.add(
            User(
                id=user.user_id,
                username=user.username,
                full_name="t",
                email=f"{user.username}@example.com",
                password_hash="x",
                roles=["viewer"],
                departments=["engineering"],
                clearance_level=1,
            )
        )
    session = await svc.create(user)
    for i in range(8):
        await svc.append(
            session.id,
            role="user" if i % 2 == 0 else "assistant",
            content=f"message {i} about payments-api",
        )

    session = await svc.get(session.id, user)
    assert session.message_count == 8
    assert session.title.startswith("message 0")
    turns = await svc.recent_turns(session)
    assert len(turns) == 4 and turns[-1][1].startswith("message 7")  # capped window

    await redis.client.delete(f"session:{session.id}:recent")  # simulate expiry / restart
    assert (await svc.recent_turns(session))[-1][1].startswith("message 7")  # rebuilt from PG

    assert await svc.maybe_summarize(session.id)
    session = await svc.get(session.id, user)
    assert session.summary and session.summarized_message_count == 4

    other = principal("someone-else")
    with pytest.raises(Exception, match="Session not found"):
        await svc.get(session.id, other)
    await svc.delete(session.id, user)
    with pytest.raises(Exception, match="Session not found"):
        await svc.get(session.id, user)


async def test_rate_limiter_blocks_after_limit(redis: RedisClient) -> None:
    limiter = RateLimiter(redis, limit_per_minute=3)
    subject = f"itest-{uuid.uuid4().hex}"
    now = 1_900_000_020.0  # 20s into a fixed minute
    for _ in range(3):
        await limiter.check(subject, now=now)
    with pytest.raises(RateLimitExceededError):
        await limiter.check(subject, now=now)
