"""Authenticated mini-program route for anonymous parent admission/mock feedback (P3-C)."""

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import current_owner_id
from app.core.database import get_session
from app.services.evidence_calibration.parent_feedback_service import (
    ParentFeedbackError,
    ParentFeedbackRequest,
    ParentFeedbackResponse,
    submit_parent_feedback,
)

router = APIRouter(prefix="/evidence", tags=["parent-feedback"])


@router.post("/parent-feedback", response_model=ParentFeedbackResponse)
async def create_parent_feedback(
    payload: ParentFeedbackRequest,
    response: Response,
    owner_id: str = Depends(current_owner_id),
    session: AsyncSession = Depends(get_session),
) -> ParentFeedbackResponse:
    """Accept an anonymous, desensitized parent admission/mock score report (L2)."""
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return await submit_parent_feedback(session, owner_id, payload)
    except ParentFeedbackError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
