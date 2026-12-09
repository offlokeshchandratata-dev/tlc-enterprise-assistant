"""Composition root: builds every long-lived component once, at startup.

All wiring lives here, so business classes take their collaborators as
constructor arguments (dependency injection) and never construct them
themselves. Swapping an implementation (another reranker, a different vector
store, a fake LLM in tests) is a one-line change in this file.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.agents.rag_agent import RAGAgent
from app.agents.response_agent import ResponseDraftAgent, ResponseFinalizer
from app.agents.router_agent import RouterAgent
from app.agents.sql_agent import SQLAgent
from app.agents.tool_agent import ToolAgent
from app.agents.tools import Catalog, ToolExecutor
from app.agents.validation_agent import ValidationAgent
from app.config.settings import Settings
from app.core.health import HealthCheckable
from app.database.postgres import PostgresDatabase
from app.database.redis import RedisClient
from app.database.vector_store import PgVectorStore
from app.graphs.knowledge_graph import build_knowledge_graph
from app.ingestion.embeddings.embedder import Embedder, build_embedder
from app.ingestion.pipeline import IngestionPipeline
from app.llm.model_router import LLMGateway
from app.memory.session_service import SessionService
from app.messaging.kafka_producer import KafkaEventProducer
from app.rag.citation_service import CitationService
from app.rag.context_builder import ContextBuilder
from app.rag.query_rewriter import QueryRewriter
from app.rag.rag_service import RAGService
from app.rag.reranker import LexicalReranker
from app.rag.retriever import HybridRetriever
from app.security.pii_filter import PIIFilter
from app.security.prompt_guard import PromptGuard
from app.services.audit import AuditService
from app.services.cache import AnswerCache
from app.services.chat_service import ChatService
from app.services.rate_limiter import RateLimiter


@dataclass
class Container:
    settings: Settings
    db: PostgresDatabase
    redis: RedisClient
    gateway: LLMGateway
    embedder: Embedder
    pipeline: IngestionPipeline
    rag: RAGService
    sessions: SessionService
    chat: ChatService
    cache: AnswerCache
    audit: AuditService
    rate_limiter: RateLimiter
    tools: ToolExecutor
    graph: Any
    producer: KafkaEventProducer | None = None
    extra_checks: list[HealthCheckable] = field(default_factory=list)

    @classmethod
    def build(
        cls,
        settings: Settings,
        db: PostgresDatabase,
        redis: RedisClient,
        *,
        gateway: LLMGateway | None = None,
        embedder: Embedder | None = None,
    ) -> Container:
        gateway = gateway or LLMGateway(settings.llm)
        embedder = embedder or build_embedder(settings.embeddings, settings.llm)
        guard = PromptGuard(block_threshold=settings.security.prompt_injection_block_threshold)
        pii = PIIFilter(enabled=settings.security.pii_redaction_enabled)
        catalog = Catalog(db)

        rag = RAGService(
            retriever=HybridRetriever(
                PgVectorStore(db),
                embedder,
                candidate_k=settings.rag.candidate_k,
                rrf_k=settings.rag.rrf_k,
            ),
            reranker=LexicalReranker(),
            rewriter=QueryRewriter(gateway),
            context_builder=ContextBuilder(guard),
            citations=CitationService(),
            gateway=gateway,
            settings=settings.rag,
        )
        tools = ToolExecutor(db, approval_required=settings.security.tool_actions_require_approval)
        graph = build_knowledge_graph(
            router=RouterAgent(gateway),
            rag_agent=RAGAgent(rag, catalog),
            sql_agent=SQLAgent(gateway, db, catalog),
            tool_agent=ToolAgent(gateway, tools, catalog, db),
            response_agent=ResponseDraftAgent(rag),
            validation_agent=ValidationAgent(gateway),
            finalizer=ResponseFinalizer(pii),
        )
        sessions = SessionService(db, redis, gateway, settings.rag)
        cache = AnswerCache(redis, settings.rag.answer_cache_ttl_s)
        audit = AuditService(db)
        return cls(
            settings=settings,
            db=db,
            redis=redis,
            gateway=gateway,
            embedder=embedder,
            pipeline=IngestionPipeline(db, embedder, settings.rag),
            rag=rag,
            sessions=sessions,
            chat=ChatService(
                graph=graph, sessions=sessions, cache=cache, audit=audit, guard=guard, pii=pii
            ),
            cache=cache,
            audit=audit,
            rate_limiter=RateLimiter(
                redis, limit_per_minute=settings.security.rate_limit_per_minute
            ),
            tools=tools,
            graph=graph,
        )

    async def aclose(self) -> None:
        if self.producer is not None:
            await self.producer.stop()
        await self.gateway.aclose()
        await self.embedder.aclose()
