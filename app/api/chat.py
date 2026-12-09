"""POST /api/v1/chat — single-turn (or session-bound) question answering."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, Request

from app.api.deps import ContainerDep, rate_limited
from app.api.schemas import ChatRequest
from app.security.auth import CurrentPrincipal
from app.services.chat_service import ChatResult

router = APIRouter(prefix="/api/v1", tags=["chat"])


@router.post("/chat", response_model=ChatResult, dependencies=[Depends(rate_limited)])
async def chat(
    body: ChatRequest,
    request: Request,
    principal: CurrentPrincipal,
    container: ContainerDep,
    background: BackgroundTasks,
) -> ChatResult:
    result = await container.chat.ask(
        principal,
        body.question,
        session_id=body.session_id,
        filters=body.filters.to_filters() if body.filters else None,
        request_id=getattr(request.state, "request_id", None),
    )
    if result.session_id is not None:
        background.add_task(container.sessions.maybe_summarize, result.session_id)
    return result
