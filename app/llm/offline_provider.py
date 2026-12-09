"""Deterministic, rule-based "model" used when no LLM provider is configured,
in CI, and as the last-resort fallback.

It is **not** a language model. It implements each ``LLMTask`` with
transparent heuristics (keyword routing, extractive answering with citations,
lexical faithfulness checks, template text-to-SQL) so the whole platform —
agents, RAG, guardrails, evaluation — can run end to end, reproducibly, with
zero external calls and zero cost. Answers are extractive: every sentence it
returns is copied from a retrieved source, so it cannot hallucinate facts,
but it also cannot synthesise or reason like a hosted model.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from app.core.text import (
    content_terms,
    estimate_tokens,
    overlap_score,
    split_sentences,
    tokenize,
)
from app.llm.llm_provider import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMTask,
    TokenUsage,
    ToolCall,
)

NOT_FOUND_ANSWER = (
    "I could not find information about this in the knowledge base you have access to."
)

_TOOL_PATTERNS = re.compile(
    r"\b(create|open|file|raise|log)\b.{0,20}\b(ticket|issue)\b"
    r"|\bstatus of\b|\bservice status\b|\bis\s+(?:the\s+)?[\w-]+\s+(up|down|healthy|degraded)\b"
    r"|\bcheck (the )?status\b|\bcurrent status\b",
    re.I,
)
_SQL_PATTERNS = re.compile(
    r"\b(how many|count|number of|average|avg|total|top \d+|most|least|per team|by team"
    r"|by service|by severity|list (all |the )?(open |closed |recent )?(tickets|incidents))\b",
    re.I,
)
_SQL_ENTITIES = re.compile(r"\b(tickets?|incidents?|sev ?[1-4]|p[1-4])\b", re.I)
_TROUBLESHOOT = re.compile(
    r"\b(error|errors|failing|fails|failed|failure|down|outage|5\d\d|timeout|timeouts|timing out"
    r"|not working|broken|troubleshoot|debug|fix|resolve|latency|slow|crash\w*|oom|exhausted"
    r"|spike|spiking|alert|paging|degraded|lag|poison)\b",
    re.I,
)
# "What does X mean / what is X" is a lookup even if X is an error code,
# unless the user also asks how to fix it.
_DEFINITIONAL = re.compile(r"^\s*(what|which|who|where|when)\b", re.I)
_ACTION = re.compile(
    r"\b(fix|resolve|troubleshoot|debug|mitigate|should i|do i do|how do i|how to)\b", re.I
)
_SUMMARIZE = re.compile(r"\b(summari[sz]e|summary|tl;?dr|overview|recap|key points)\b", re.I)
_PRONOUN_REF = re.compile(r"\b(it|its|that|this|they|them|those|these|same|there)\b", re.I)
_LIST_LINE = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s+")


def _usage(request: LLMRequest, text: str) -> TokenUsage:
    prompt = "".join(m.content for m in request.messages)
    return TokenUsage(input_tokens=estimate_tokens(prompt), output_tokens=estimate_tokens(text))


def _find_service(text: str, services: list[str]) -> str | None:
    low = text.lower()
    for svc in sorted(services, key=len, reverse=True):
        if svc.lower() in low or svc.lower().replace("-", " ") in low:
            return svc
    # also match the first segment, e.g. "payments" -> "payments-api"
    for svc in services:
        head = svc.split("-")[0].lower()
        if len(head) > 3 and re.search(rf"\b{re.escape(head)}\b", low):
            return svc
    return None


class OfflineProvider(LLMProvider):
    name = "offline"
    private = True

    def is_configured(self) -> bool:
        return True

    async def complete(self, request: LLMRequest, model: str) -> LLMResponse:
        started = time.perf_counter()
        handler = {
            LLMTask.ROUTE: self._route,
            LLMTask.REWRITE: self._rewrite,
            LLMTask.ANSWER: self._answer,
            LLMTask.TROUBLESHOOT: self._answer,
            LLMTask.SUMMARIZE: self._summarize,
            LLMTask.VALIDATE: self._validate,
            LLMTask.SQL: self._sql,
            LLMTask.TOOL_SELECT: self._tool_select,
            LLMTask.RERANK: self._rerank,
        }[request.task]
        text, tool_calls = handler(request)
        return LLMResponse(
            text=text,
            provider=self.name,
            model=model,
            usage=_usage(request, text),
            latency_ms=round((time.perf_counter() - started) * 1000, 3),
            cost_usd=0.0,
            tool_calls=tool_calls,
            finish_reason="stop",
        )

    # ------------------------------------------------------------------ tasks

    @staticmethod
    def _route(req: LLMRequest) -> tuple[str, list[ToolCall]]:
        q = str(req.hints.get("query", ""))
        if _TOOL_PATTERNS.search(q):
            intent, conf = "tool", 0.85
        elif _SQL_PATTERNS.search(q) and _SQL_ENTITIES.search(q):
            intent, conf = "sql", 0.85
        elif _SUMMARIZE.search(q):
            intent, conf = "summarization", 0.8
        elif _TROUBLESHOOT.search(q) and not (_DEFINITIONAL.search(q) and not _ACTION.search(q)):
            intent, conf = "troubleshooting", 0.75
        else:
            intent, conf = "knowledge", 0.7
        return json.dumps(
            {"intent": intent, "confidence": conf, "reasoning": "keyword rules (offline model)"}
        ), []

    @staticmethod
    def _rewrite(req: LLMRequest) -> tuple[str, list[ToolCall]]:
        q = str(req.hints.get("query", "")).strip()
        history: list[str] = list(req.hints.get("history", []))
        rewritten = q
        if history and _PRONOUN_REF.search(q) and len(tokenize(q)) <= 14:
            # Resolve the follow-up against the previous user turn.
            prev_terms = [t for t in content_terms(history[-1]) if t not in content_terms(q)]
            if prev_terms:
                rewritten = f"{q} ({' '.join(dict.fromkeys(prev_terms))})"
        return json.dumps({"query": rewritten}), []

    @staticmethod
    def _answer(req: LLMRequest) -> tuple[str, list[ToolCall]]:
        question = str(req.hints.get("question", ""))
        sources: list[dict[str, Any]] = list(req.hints.get("sources", []))
        facts: list[str] = [str(f) for f in req.hints.get("facts", [])]
        troubleshoot = req.task is LLMTask.TROUBLESHOOT
        q_terms = content_terms(question)

        scored: list[tuple[float, int, int, str, int]] = []
        for rank, src in enumerate(sources):
            # Heading terms count too: under "Root cause", a sentence answers
            # "what was the root cause?" without repeating those words.
            heading_terms = content_terms(f"{src.get('title', '')} {src.get('section') or ''}")
            for pos, sent in enumerate(split_sentences(str(src["text"]))):
                if len(sent) < 25:
                    continue
                score = 0.75 * overlap_score(q_terms, content_terms(sent)) + 0.35 * overlap_score(
                    q_terms, heading_terms
                )
                if troubleshoot and _LIST_LINE.match(sent):
                    score += 0.1  # prefer concrete steps
                score += max(0.0, 0.04 - 0.01 * rank)  # slight preference for top-ranked sources
                scored.append((score, rank, pos, sent.strip(), int(src["id"])))

        limit = 6 if troubleshoot else 4
        best = max((s[0] for s in scored), default=0.0)
        # Absolute floor (relevance) + relative floor (focus on the best evidence).
        threshold = max(0.3, 0.55 * best)
        picked = sorted((s for s in scored if s[0] >= threshold), key=lambda s: s[0], reverse=True)[
            :limit
        ]
        picked.sort(key=lambda s: (s[1], s[2]))  # restore reading order

        def cite(sentence: str, n: int) -> str:
            body = _LIST_LINE.sub("", sentence).rstrip()
            end = body[-1] if body and body[-1] in ".!?" else "."
            return f"{body.rstrip('.!?')} [{n}]{end}"

        lines: list[str] = list(facts)
        procedure = OfflineProvider._best_procedure(sources, q_terms) if troubleshoot else None
        user_terms = content_terms(str(req.hints.get("user_question", question)))
        named_section = None if troubleshoot else OfflineProvider._best_section(sources, user_terms)
        if named_section is not None:
            # The user's own words name a section ("action items"): answer from it.
            src_id, sentences = named_section
            lines += [cite(sent, src_id) for sent in sentences]
        elif procedure is not None:
            # Troubleshooting: lead with the likely cause, then the runbook's
            # own procedure in order (what an engineer would actually follow).
            src_id, steps = procedure
            causes = [s for s in picked if not _LIST_LINE.match(s[3])][:2]
            if causes:
                lines.append("Likely cause: " + " ".join(cite(c[3], c[4]) for c in causes))
            lines.append("Steps:")
            lines += [f"{i}. {cite(step, src_id)}" for i, step in enumerate(steps, 1)]
        elif picked:
            if troubleshoot:
                lines.append("Recommended steps:")
                lines += [f"{i}. {cite(s[3], s[4])}" for i, s in enumerate(picked, 1)]
            else:
                lines += [cite(s[3], s[4]) for s in picked]
        if not lines:
            return NOT_FOUND_ANSWER, []
        return "\n".join(lines), []

    @staticmethod
    def _best_section(
        sources: list[dict[str, Any]], q_terms: list[str]
    ) -> tuple[int, list[str]] | None:
        best: tuple[float, int, list[str]] | None = None
        for src in sources:
            section = str(src.get("section") or "").split(" > ")[-1]
            sec_terms = set(content_terms(section))
            # The question must name the whole section, and the section name must
            # be specific (2+ words): "action items" qualifies, "Errors" does not.
            if len(sec_terms) < 2 or not sec_terms <= set(q_terms):
                continue
            score = len(sec_terms)
            if best is None or score > best[0]:
                sentences = [s.strip() for s in split_sentences(str(src["text"])) if len(s) >= 25]
                if sentences:
                    best = (score, int(src["id"]), sentences[:3])
        return (best[1], best[2]) if best else None

    @staticmethod
    def _best_procedure(
        sources: list[dict[str, Any]], q_terms: list[str]
    ) -> tuple[int, list[str]] | None:
        """Find a source whose heading matches the problem and that contains a
        numbered/bulleted procedure; return its steps."""
        best: tuple[float, int, list[str]] | None = None
        for rank, src in enumerate(sources):
            steps = [ln.strip() for ln in str(src["text"]).splitlines() if _LIST_LINE.match(ln)]
            if len(steps) < 2:
                continue
            heading = content_terms(f"{src.get('title', '')} {src.get('section') or ''}")
            relevance = overlap_score(q_terms, heading + content_terms(str(src["text"])))
            score = relevance - 0.02 * rank
            if relevance >= 0.4 and (best is None or score > best[0]):
                best = (score, int(src["id"]), steps[:6])
        return (best[1], best[2]) if best else None

    @staticmethod
    def _summarize(req: LLMRequest) -> tuple[str, list[ToolCall]]:
        texts: list[str] = [str(t) for t in req.hints.get("texts", [])]
        if not texts:
            texts = [str(s["text"]) for s in req.hints.get("sources", [])]
        per_text = int(req.hints.get("sentences_per_text", 2))
        out: list[str] = []
        for i, text in enumerate(texts, 1):
            sentences = [s for s in split_sentences(text) if len(s) > 20][:per_text]
            if sentences:
                cite = f" [{i}]" if req.hints.get("cite") else ""
                out.append("- " + " ".join(sentences) + cite)
        return ("\n".join(out) if out else NOT_FOUND_ANSWER), []

    @staticmethod
    def _validate(req: LLMRequest) -> tuple[str, list[ToolCall]]:
        answer = str(req.hints.get("answer", ""))
        sources = [content_terms(str(s["text"])) for s in req.hints.get("sources", [])]
        facts = [content_terms(str(f)) for f in req.hints.get("facts", [])]
        evidence = sources + facts
        claims = [
            s
            for line in re.sub(r"\[\d+\]", "", answer).splitlines()
            for s in split_sentences(line)
            if len(content_terms(s)) >= 3
        ]
        if not claims:
            return json.dumps({"faithful": True, "score": 1.0, "unsupported_claims": []}), []
        unsupported = [
            c
            for c in claims
            if max((overlap_score(content_terms(c), ev) for ev in evidence), default=0.0) < 0.6
        ]
        score = round(1 - len(unsupported) / len(claims), 3)
        return json.dumps(
            {"faithful": score >= 0.8, "score": score, "unsupported_claims": unsupported}
        ), []

    @staticmethod
    def _sql(req: LLMRequest) -> tuple[str, list[ToolCall]]:
        q = str(req.hints.get("question", "")).lower()
        services: list[str] = list(req.hints.get("services", []))
        teams: list[str] = list(req.hints.get("teams", []))
        service = _find_service(q, services)
        team = next((t for t in teams if t.lower() in q), None)
        days_m = re.search(r"last (\d+) days", q)
        sev_m = re.search(r"\bsev ?([1-4])\b", q)
        pri_m = re.search(r"\bp([1-4])\b", q)
        counting = bool(re.search(r"\b(how many|count|number of|total)\b", q))
        grouping = re.search(
            r"\b(by|per|each|every) (team|service|severity|priority|status)\b", q
        ) or re.search(r"\b(most|top \d+)\b", q)

        if "ticket" in q:
            table, where = "support_tickets", []
            if team:
                where.append(f"team = '{team}'")
            if service:
                where.append(f"service = '{service}'")
            if "open" in q:
                where.append("status IN ('open', 'in_progress')")
            elif "closed" in q:
                where.append("status = 'closed'")
            if pri_m:
                where.append(f"priority = 'P{pri_m.group(1)}'")
            if days_m:
                where.append(f"created_at >= now() - interval '{int(days_m.group(1))} days'")
            group_col = "team"
            cols = "ticket_key, title, team, service, priority, status, created_at"
            order = "created_at DESC"
        else:
            table, where = "incidents", []
            if service:
                where.append(f"service = '{service}'")
            if sev_m:
                where.append(f"severity = 'SEV{sev_m.group(1)}'")
            if "open" in q or "active" in q or "ongoing" in q:
                where.append("status <> 'resolved'")
            if days_m:
                where.append(f"started_at >= now() - interval '{int(days_m.group(1))} days'")
            group_col = "service"
            cols = "incident_key, title, service, severity, status, started_at, root_cause"
            order = "started_at DESC"

        if grouping:
            gm = re.search(r"\b(?:by|per|each|every) (team|service|severity|priority|status)\b", q)
            group_col = gm.group(1) if gm else group_col
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        # Safe by construction: every interpolated value is either a literal
        # chosen here, an int, or a member of the allowlisted service/team
        # lists. The SQL agent also re-validates every statement (sqlglot).
        if grouping:
            sql = (
                f"SELECT {group_col}, count(*) AS count FROM {table}{clause} "  # noqa: S608
                f"GROUP BY {group_col} ORDER BY count DESC LIMIT 10"
            )
        elif counting:
            sql = f"SELECT count(*) AS count FROM {table}{clause}"  # noqa: S608
        else:
            sql = f"SELECT {cols} FROM {table}{clause} ORDER BY {order} LIMIT 20"  # noqa: S608
        return json.dumps({"sql": sql}), []

    @staticmethod
    def _tool_select(req: LLMRequest) -> tuple[str, list[ToolCall]]:
        q = str(req.hints.get("query", ""))
        low = q.lower()
        services: list[str] = list(req.hints.get("services", []))
        service = _find_service(q, services)
        available = {t.name for t in req.tools}

        if re.search(r"\b(create|open|file|raise|log)\b.{0,20}\b(ticket|issue)\b", low) and (
            "create_ticket" in available
        ):
            pri = re.search(r"\bp([1-4])\b", low)
            teams: list[str] = list(req.hints.get("teams", []))
            team = next(
                (t for t in teams if re.search(rf"\b{re.escape(t)}\b", low)),
                req.hints.get("default_team", "platform"),
            )
            # Prefer the text after "about/regarding"; fall back to the last "for".
            title_m = re.search(r"\b(?:about|regarding|to)\s+(.+)$", q, re.I) or re.search(
                r".*\bfor\s+(.+)$", q, re.I
            )
            title = (title_m.group(1) if title_m else q).strip().rstrip(".")[:200]
            return "", [
                ToolCall(
                    id="call_offline_1",
                    name="create_ticket",
                    arguments={
                        "title": title[:1].upper() + title[1:],
                        "service": service or "unknown",
                        "team": team,
                        "priority": f"P{pri.group(1)}" if pri else "P3",
                        "description": q,
                    },
                )
            ]
        wants_status = "status" in low or re.search(r"\b(up|down|healthy|degraded)\b", low)
        if wants_status and "get_service_status" in available and service:
            return "", [
                ToolCall(
                    id="call_offline_1",
                    name="get_service_status",
                    arguments={"service": service},
                )
            ]
        if "search_incidents" in available and service:
            return "", [
                ToolCall(
                    id="call_offline_1",
                    name="search_incidents",
                    arguments={"service": service, "limit": 5},
                )
            ]
        return "No suitable tool for this request.", []

    @staticmethod
    def _rerank(req: LLMRequest) -> tuple[str, list[ToolCall]]:
        q_terms = content_terms(str(req.hints.get("query", "")))
        scores = {
            str(c["id"]): round(overlap_score(q_terms, content_terms(str(c["text"]))), 3)
            for c in req.hints.get("candidates", [])
        }
        return json.dumps({"scores": scores}), []
