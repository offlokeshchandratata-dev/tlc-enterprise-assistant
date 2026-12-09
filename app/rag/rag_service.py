"""RAG service: the retrieval and grounded-generation steps used by the agents.

    question ─► rewrite (if follow-up) ─► hybrid retrieve (ACL-filtered)
             ─► re-rank ─► select top-k ─► build context (budget, dedupe, defang)
             ─► generate (answer / troubleshoot / summarise prompt)
             ─► verify citations ─► confidence

Exposed as two steps (``retrieve``, ``generate``) so the LangGraph workflow
can put tool/SQL execution and validation between them.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.config.settings import RAGSettings
from app.database.models import SecurityLevel
from app.database.vector_store import RetrievedChunk, SearchFilters
from app.llm.llm_provider import LLMRequest, LLMTask, Sensitivity
from app.llm.model_router import LLMGateway
from app.llm.offline_provider import NOT_FOUND_ANSWER
from app.llm.usage import UsageTracker
from app.monitoring import metrics
from app.prompts.rag_prompt import build_rag_messages
from app.prompts.summarization_prompt import build_document_summary_messages
from app.prompts.troubleshooting_prompt import build_troubleshooting_messages
from app.rag.citation_service import CitationResult, CitationService
from app.rag.context_builder import ContextBuilder, ContextBundle
from app.rag.query_rewriter import QueryRewriter
from app.rag.reranker import Reranker, select_top
from app.rag.retriever import HybridRetriever
from app.security.rbac import Principal


@dataclass
class RetrievalOutcome:
    rewritten_query: str
    candidates: int
    chunks: list[RetrievedChunk]
    context: ContextBundle


@dataclass
class GenerationOutcome:
    text: str
    citations: CitationResult
    provider: str
    model: str
    sensitivity: Sensitivity
    grounded: bool
    notes: list[str] = field(default_factory=list)


def focus_on_top_documents(
    chunks: list[RetrievedChunk], *, ratio: float = 0.8
) -> list[RetrievedChunk]:
    """For "summarise X" requests: keep only documents whose best chunk scores
    within ``ratio`` of the best document, so the summary is about X rather
    than a blend of loosely related documents."""
    best_per_doc: dict[object, float] = {}
    for c in chunks:
        best_per_doc[c.document_id] = max(best_per_doc.get(c.document_id, 0.0), c.rerank_score)
    if not best_per_doc:
        return chunks
    cutoff = max(best_per_doc.values()) * ratio
    keep = {d for d, s in best_per_doc.items() if s >= cutoff}
    return [c for c in chunks if c.document_id in keep]


class RAGService:
    def __init__(
        self,
        *,
        retriever: HybridRetriever,
        reranker: Reranker,
        rewriter: QueryRewriter,
        context_builder: ContextBuilder,
        citations: CitationService,
        gateway: LLMGateway,
        settings: RAGSettings,
    ) -> None:
        self._retriever = retriever
        self._reranker = reranker
        self._rewriter = rewriter
        self._context = context_builder
        self._citations = citations
        self._gateway = gateway
        self._s = settings

    async def retrieve(
        self,
        question: str,
        principal: Principal,
        *,
        history: list[str],
        usage: UsageTracker,
        filters: SearchFilters | None = None,
        focus_documents: bool = False,
    ) -> RetrievalOutcome:
        query = await self._rewriter.rewrite(question, history, usage)
        candidates = await self._retriever.retrieve(query, principal, filters)
        reranked = await self._reranker.rerank(query, candidates)
        if focus_documents:
            reranked = focus_on_top_documents(reranked)
        top = select_top(
            reranked,
            top_k=self._s.top_k,
            min_score=self._s.min_rerank_score,
            max_per_document=self._s.top_k if focus_documents else 3,
        )
        metrics.RETRIEVAL_RESULTS.observe(len(top))
        bundle = self._context.build(top, token_budget=self._s.context_token_budget)
        return RetrievalOutcome(
            rewritten_query=query, candidates=len(candidates), chunks=top, context=bundle
        )

    @staticmethod
    def sensitivity_for(context: ContextBundle, *, contains_pii: bool) -> Sensitivity:
        """Confidential sources or PII in the prompt → private models only."""
        confidential = any(
            s.chunk.security_level >= SecurityLevel.CONFIDENTIAL for s in context.sources
        )
        return Sensitivity.SENSITIVE if confidential or contains_pii else Sensitivity.STANDARD

    async def generate(
        self,
        question: str,
        context: ContextBundle,
        *,
        intent: str,
        usage: UsageTracker,
        history: list[tuple[str, str]] | None = None,
        summary: str | None = None,
        facts: list[str] | None = None,
        strict: bool = False,
        contains_pii: bool = False,
        retrieval_query: str | None = None,
    ) -> GenerationOutcome:
        facts = facts or []
        history = history or []
        sensitivity = self.sensitivity_for(context, contains_pii=contains_pii)

        if not context.sources and not facts:
            # Nothing to ground on: answering anyway is how hallucinations happen.
            return GenerationOutcome(
                text=NOT_FOUND_ANSWER,
                citations=CitationResult(
                    text=NOT_FOUND_ANSWER, citations=[], coverage=0.0, invalid_citations=0
                ),
                provider="none",
                model="none",
                sensitivity=sensitivity,
                grounded=False,
                notes=["no_accessible_sources"],
            )

        if intent == "troubleshooting":
            task = LLMTask.TROUBLESHOOT
            messages = build_troubleshooting_messages(
                question=question,
                sources=context.sources,
                history=history,
                summary=summary,
                facts=facts,
                strict=strict,
            )
        elif intent == "summarization":
            task = LLMTask.SUMMARIZE
            messages = build_document_summary_messages(
                request=question, sources=context.sources, facts=facts
            )
        else:
            task = LLMTask.ANSWER
            messages = build_rag_messages(
                question=question,
                sources=context.sources,
                history=history,
                summary=summary,
                facts=facts,
                strict=strict,
            )

        resp = await self._gateway.complete(
            LLMRequest(
                task=task,
                messages=messages,
                sensitivity=sensitivity,
                max_tokens=900,
                hints={
                    # The rewritten query carries resolved references
                    # ("it" → "INC-2291") for deterministic execution.
                    "question": question
                    if not retrieval_query or retrieval_query == question
                    else f"{question} ({retrieval_query})",
                    "user_question": question,
                    "sources": context.as_hints(),
                    "facts": facts,
                    "cite": True,
                },
            )
        )
        usage.record(task, resp)
        cited = self._citations.process(resp.text, context.sources)
        grounded = bool(cited.citations) or (bool(facts) and not context.sources)
        return GenerationOutcome(
            text=cited.text,
            citations=cited,
            provider=resp.provider,
            model=resp.model,
            sensitivity=sensitivity,
            grounded=grounded and cited.text != NOT_FOUND_ANSWER,
        )
