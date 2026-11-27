from fastapi import APIRouter, BackgroundTasks, Depends, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import current_owner_id
from app.core.database import get_session
from app.domain.schemas import AdmissionScoringSchemeRead, StudentProfileRead, StudentProfileUpdate
from app.services.scoring_scheme import scoring_scheme_for_region
from app.services.family_outcome_service import FamilyOutcomeService, OutcomeSubmission
from app.services.student_service import StudentService

router = APIRouter(prefix="/profile", tags=["profile"])

@router.get('/export')
async def export_profile_data(owner_id:str=Depends(current_owner_id),session:AsyncSession=Depends(get_session)):
    data=await StudentService(session).export_account_data(owner_id)
    outcomes = await FamilyOutcomeService(session).export(owner_id)
    data['shared_outcomes'] = jsonable_encoder(outcomes)
    return JSONResponse(data,headers={'Cache-Control':'private, no-store','Content-Disposition':'attachment; filename="nextpath-data.json"'})


@router.get('/outcome')
async def read_outcome(response: Response, owner_id: str = Depends(current_owner_id), session: AsyncSession = Depends(get_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    return await FamilyOutcomeService(session).family_view(owner_id)


@router.put('/outcome')
async def submit_outcome(payload: OutcomeSubmission, response: Response, owner_id: str = Depends(current_owner_id),
                         session: AsyncSession = Depends(get_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    return await FamilyOutcomeService(session).submit(owner_id, payload)


@router.delete('/outcome', status_code=204)
async def remove_outcome(owner_id: str = Depends(current_owner_id), session: AsyncSession = Depends(get_session)):
    await FamilyOutcomeService(session).revoke(owner_id)


@router.get("", response_model=StudentProfileRead)
async def get_profile(
    owner_id: str = Depends(current_owner_id), session: AsyncSession = Depends(get_session)
) -> StudentProfileRead:
    return await StudentService(session).get_profile(owner_id)


@router.get("/scoring-scheme", response_model=AdmissionScoringSchemeRead)
async def get_scoring_scheme(
    owner_id: str = Depends(current_owner_id), session: AsyncSession = Depends(get_session)
) -> AdmissionScoringSchemeRead:
    profile = await StudentService(session).get_profile(owner_id)
    from app.services.scoring_scheme import bind_published_scheme
    await bind_published_scheme(session, profile.admission_region, profile.cohort_year)
    scheme = scoring_scheme_for_region(profile.admission_region, profile.cohort_year)
    if scheme is None:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail=f"暂未配置{profile.admission_region}的中考计分方案")
    return AdmissionScoringSchemeRead(
        city="西安", cohort_year=profile.cohort_year, total_full_mark=scheme.total_full_mark,
        counted_subjects=scheme.counted_subjects, source_title=scheme.source_title, source_url=scheme.source_url,
    )


@router.put("", response_model=StudentProfileRead)
async def update_profile(
    payload: StudentProfileUpdate,
    background_tasks: BackgroundTasks,
    owner_id: str = Depends(current_owner_id),
    session: AsyncSession = Depends(get_session),
) -> StudentProfileRead:
    result = await StudentService(session).update_profile(owner_id, payload)
    from app.api.routes.exams import analyze_saved_exam
    exams = await StudentService(session).list_exams(owner_id)
    if exams and exams[0].analysis_status == 'pending':
        background_tasks.add_task(analyze_saved_exam, owner_id, exams[0].id)
    return result


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
async def delete_profile_data(
    owner_id: str = Depends(current_owner_id), session: AsyncSession = Depends(get_session)
) -> Response:
    await StudentService(session).delete_account_data(owner_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
