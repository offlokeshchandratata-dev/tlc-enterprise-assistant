"""Conversation sessions (Phase 4)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, Request, status

from app.api.deps import ContainerDep, rate_limited
from app.api.schemas import MessageIn, MessageOut, SessionCreate, SessionDetail, SessionOut
from app.security.auth import CurrentPrincipal
from app.services.chat_service import ChatResult

router = APIRouter(prefix="/api/v1/sessions", tags=["sessions"])


@router.post("", response_model=SessionOut, status_code=status.HTTP_201_CREATED)
async def create_session(
    body: SessionCreate, principal: CurrentPrincipal, container: ContainerDep
) -> SessionOut:
    session = await container.sessions.create(principal, body.title)
    session = await container.sessions.get(session.id, principal)
    return SessionOut.model_validate(session)


@router.get("", response_model=list[SessionOut])
async def list_sessions(principal: CurrentPrincipal, container: ContainerDep) -> list[SessionOut]:
    return [SessionOut.model_validate(s) for s in await container.sessions.list_sessions(principal)]


@router.get("/{session_id}", response_model=SessionDetail)
async def get_session(
    session_id: uuid.UUID, principal: CurrentPrincipal, container: ContainerDep
) -> SessionDetail:
    session = await container.sessions.get(session_id, principal)
    messages = await container.sessions.messages(session.id)
    return SessionDetail(
        **SessionOut.model_validate(session).model_dump(),
        messages=[MessageOut.model_validate(m) for m in messages],
    )


@router.post(
    "/{session_id}/messages", response_model=ChatResult, dependencies=[Depends(rate_limited)]
)
async def post_message(
    session_id: uuid.UUID,
    body: MessageIn,
    request: Request,
    principal: CurrentPrincipal,
    container: ContainerDep,
    background: BackgroundTasks,
) -> ChatResult:
    result = await container.chat.ask(
        principal,
        body.content.strip(),
        session_id=session_id,
        filters=body.filters.to_filters() if body.filters else None,
        request_id=getattr(request.state, "request_id", None),
    )
    background.add_task(container.sessions.maybe_summarize, session_id)
    return result


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(
    session_id: uuid.UUID, principal: CurrentPrincipal, container: ContainerDep
) -> None:
    await container.sessions.delete(session_id, principal)
