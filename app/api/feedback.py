"""User feedback on answers (thumbs up/down + comment).

Feedback is the cheapest source of real evaluation data: thumbs-down answers
with comments become regression cases in the evaluation dataset.
"""

from __future__ import annotations

from fastapi import APIRouter, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.api.deps import ContainerDep
from app.api.schemas import FeedbackIn, FeedbackOut
from app.core.exceptions import NotFoundError
from app.database.models import ChatSession, Feedback, Message
from app.security.auth import CurrentPrincipal

router = APIRouter(prefix="/api/v1/feedback", tags=["feedback"])


@router.post("", response_model=FeedbackOut, status_code=status.HTTP_201_CREATED)
async def submit_feedback(
    body: FeedbackIn, principal: CurrentPrincipal, container: ContainerDep
) -> FeedbackOut:
    async with container.db.session() as s:
        owner = await s.scalar(
            select(ChatSession.user_id)
            .join(Message, Message.session_id == ChatSession.id)
            .where(Message.id == body.message_id, Message.role == "assistant")
        )
        if owner is None or owner != principal.user_id:
            raise NotFoundError("Message not found")
        # One vote per user per message; voting again updates it (upsert).
        stmt = (
            insert(Feedback)
            .values(
                message_id=body.message_id,
                user_id=principal.user_id,
                rating=body.rating,
                comment=body.comment,
            )
            .on_conflict_do_update(
                constraint="uq_feedback_message_user",
                set_={"rating": body.rating, "comment": body.comment},
            )
            .returning(Feedback.id)
        )
        feedback_id = (await s.execute(stmt)).scalar_one()
    await container.audit.record(
        action="feedback.submit",
        outcome="success",
        user_id=principal.user_id,
        resource_type="message",
        resource_id=str(body.message_id),
        details={"rating": body.rating},
    )
    return FeedbackOut(id=feedback_id, message_id=body.message_id, rating=body.rating)
