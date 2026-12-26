from fastapi import APIRouter, Depends, BackgroundTasks, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import current_owner_id
from app.core.database import get_session
from app.domain.schemas import ExamCreate, ExamListItem, ExamRead, ExamUpdate, TrendResponse
from app.services.student_service import StudentService
from pydantic import BaseModel
from typing import Literal

router = APIRouter(prefix="/exams", tags=["exams"])

class UsageAction(BaseModel):
    event: Literal['entry_open','method_image','method_manual','recognition_success','recognition_failure',
        'save_success','save_failure','result_view','repeat_entry']

@router.post('/events', status_code=201)
async def usage_action(payload: UsageAction, owner_id: str = Depends(current_owner_id), session: AsyncSession = Depends(get_session)):
    from app.services.usage_service import record_usage
    await record_usage(session,operation=payload.event,provider='internal',owner_id=owner_id)
    await session.commit()
    return {'recorded': True}

async def analyze_saved_exam(owner_id: str, exam_id: str | None = None):
    from app.core.database import SessionLocal
    async with SessionLocal() as session:
        service = StudentService(session)
        if exam_id:
            await service.process_exam(owner_id, exam_id)
        await service.process_pending_exams(owner_id)


@router.get("", response_model=list[ExamListItem])
async def list_exams(
    owner_id: str = Depends(current_owner_id),
    session: AsyncSession = Depends(get_session),
) -> list[ExamListItem]:
    return await StudentService(session).list_exams(owner_id)


@router.post("", response_model=ExamRead, status_code=201)
async def create_exam(
    payload: ExamCreate,
    background_tasks: BackgroundTasks,
    owner_id: str = Depends(current_owner_id),
    session: AsyncSession = Depends(get_session),
) -> ExamRead:
    result, created = await StudentService(session).create_exam_with_dedup(owner_id, payload)
    if created and result.analysis_status != 'completed':
        background_tasks.add_task(analyze_saved_exam, owner_id, result.id)
    return result


@router.get("/entry-defaults")
async def entry_defaults(owner_id: str = Depends(current_owner_id), session: AsyncSession = Depends(get_session)):
    return await StudentService(session).exam_entry_defaults(owner_id)


@router.get("/trend", response_model=TrendResponse)
async def exam_trend(
    owner_id: str = Depends(current_owner_id),
    session: AsyncSession = Depends(get_session),
) -> TrendResponse:
    return await StudentService(session).trend_data(owner_id)


@router.get("/{exam_id}", response_model=ExamRead)
async def get_exam(
    exam_id: str,
    owner_id: str = Depends(current_owner_id),
    session: AsyncSession = Depends(get_session),
) -> ExamRead:
    return await StudentService(session).get_exam(owner_id, exam_id)


@router.put("/{exam_id}", response_model=ExamRead)
async def update_exam(
    exam_id: str,
    payload: ExamUpdate,
    background_tasks: BackgroundTasks,
    owner_id: str = Depends(current_owner_id),
    session: AsyncSession = Depends(get_session),
) -> ExamRead:
    result = await StudentService(session).update_exam(owner_id, exam_id, payload)
    if result.analysis_status != 'completed':
        background_tasks.add_task(analyze_saved_exam, owner_id, result.id)
    return result


@router.delete("/{exam_id}", status_code=204)
async def delete_exam(
    exam_id: str,
    background_tasks: BackgroundTasks,
    owner_id: str = Depends(current_owner_id),
    session: AsyncSession = Depends(get_session),
) -> Response:
    await StudentService(session).delete_exam(owner_id, exam_id)
    background_tasks.add_task(analyze_saved_exam, owner_id)
    return Response(status_code=204)


@router.post("/{exam_id}/retry", response_model=ExamRead)
async def retry_analysis(exam_id: str, background_tasks: BackgroundTasks,
    owner_id: str = Depends(current_owner_id), session: AsyncSession = Depends(get_session)):
    service = StudentService(session)
    result, should_schedule = await service.request_retry(owner_id, exam_id)
    if should_schedule:
        background_tasks.add_task(analyze_saved_exam, owner_id, exam_id)
    return result
