from fastapi import APIRouter, Depends, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import current_owner_id
from app.core.database import get_session
from app.domain.schemas import DashboardResponse
from app.services.student_service import StudentService

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("", response_model=DashboardResponse)
async def get_dashboard(
    exam_id: str | None = None, owner_id: str = Depends(current_owner_id), session: AsyncSession = Depends(get_session)
) -> DashboardResponse:
    return await StudentService(session).dashboard(owner_id, exam_id)


@router.post('/refresh')
async def refresh_result(background_tasks: BackgroundTasks, exam_id: str | None = None, owner_id: str = Depends(current_owner_id), session: AsyncSession = Depends(get_session)):
    from app.api.routes.exams import analyze_saved_exam
    result = await StudentService(session).request_refresh(owner_id, exam_id)
    if result.get('scheduled') and result.get('exam_id'):
        background_tasks.add_task(analyze_saved_exam, owner_id, result['exam_id'])
    return result
