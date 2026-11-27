from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import current_data_admin
from app.core.database import get_session
from app.domain.schemas import (
    AnalysisModelRead, AnalysisModelUpdate, AnalysisValidationCreate, AnalysisValidationRead,
    PositionCalibrationSampleCreate, PositionCalibrationSampleRead, PositionCalibrationSampleReview,
)
from app.services.analysis_model_service import AnalysisModelService
from app.services.family_outcome_service import FamilyOutcomeService, OutcomeReview
from pydantic import BaseModel, Field

class EvaluationCase(BaseModel):
    score: float = Field(ge=0, le=1000)
    actual_rank: int = Field(ge=1)

class CurveEvaluation(BaseModel):
    training_year: int
    validation_year: int
    training_full_mark: float = Field(gt=0)
    validation_full_mark: float = Field(gt=0)
    training_candidates: int = Field(gt=0)
    validation_candidates: int = Field(gt=0)
    training_points: list[tuple[float,int]] = Field(min_length=2,max_length=1000)
    cases: list[EvaluationCase] = Field(min_length=1,max_length=1000)
    evidence: str = Field(min_length=1,max_length=1000)

router = APIRouter(prefix="/analysis", tags=["analysis models"])

class ShadowComparison(BaseModel):
    analysis_run_id: str

@router.get('/runs')
async def recent_runs(_: str = Depends(current_data_admin),session: AsyncSession = Depends(get_session)):
    from app.services.model_evaluation_service import ModelEvaluationService
    return await ModelEvaluationService(session).recent_runs()

@router.post('/models/{model_id}/shadow-compare')
async def shadow_compare(model_id: str,payload:ShadowComparison,_:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.services.model_evaluation_service import ModelEvaluationService
    return await ModelEvaluationService(session).compare(model_id,payload.analysis_run_id)

@router.post('/initialize-baselines')
async def initialize_baselines(_: str = Depends(current_data_admin), session: AsyncSession = Depends(get_session)):
    service = AnalysisModelService(session)
    await service.initialize_baselines()
    return await service.list_models()

@router.post('/models/{model_id}/evaluate-curve')
async def evaluate_curve(model_id: str, payload: CurveEvaluation, _: str = Depends(current_data_admin), session: AsyncSession = Depends(get_session)):
    from fastapi import HTTPException
    from app.services.annual_distribution import AnnualDistributionModel
    from app.services.curve_calibration import validate_curve
    service=AnalysisModelService(session)
    model=await service.repository.model_by_id(model_id)
    if not model or model.analysis_type != 'annual_distribution':
        raise HTTPException(status_code=422,detail='请选择年度分布模型')
    if payload.training_year >= payload.validation_year:
        raise HTTPException(status_code=422,detail='训练年度必须早于验证年度，禁止同年插值冒充预测验证')
    warnings=validate_curve(tuple(payload.training_points),payload.training_full_mark,payload.training_candidates)
    if warnings:
        raise HTTPException(status_code=422,detail='；'.join(warnings))
    result=AnnualDistributionModel(model.parameters).backtest(region=model.region,
        training_year=payload.training_year,training_points=tuple(payload.training_points),training_full_mark=payload.training_full_mark,
        training_candidate_count=payload.training_candidates,validation_year=payload.validation_year,
        validation_points=tuple((c.score,c.actual_rank) for c in payload.cases),validation_full_mark=payload.validation_full_mark,
        validation_candidate_count=payload.validation_candidates)
    from dataclasses import asdict
    metrics=asdict(result)
    metrics['submitted_samples']=len(payload.cases)
    metrics['unscored_samples']=len(payload.cases)-result.sample_size
    metrics['evidence']=payload.evidence
    record=await service.add_validation(model_id,AnalysisValidationCreate(validation_year=payload.validation_year,
        sample_size=result.sample_size,median_absolute_rank_error=result.median_absolute_rank_error,
        interval_coverage=result.interval_coverage,evaluation_kind='historical_holdout',passed=False,
        notes=__import__('json').dumps(metrics,ensure_ascii=False)))
    return {'metrics':metrics,'validation_id':record.id,'release_decision':'待人工审核，不自动启用'}


@router.get("/models", response_model=list[AnalysisModelRead])
async def list_models(_: str = Depends(current_data_admin), session: AsyncSession = Depends(get_session)) -> list[AnalysisModelRead]:
    return await AnalysisModelService(session).list_models()


@router.put("/models/{model_id}", response_model=AnalysisModelRead)
async def update_model(
    model_id: str,
    payload: AnalysisModelUpdate,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> AnalysisModelRead:
    return await AnalysisModelService(session).update_model(model_id, payload)

@router.post("/models/{model_id}/activate", response_model=AnalysisModelRead)
async def activate_model(model_id: str, _: str = Depends(current_data_admin), session: AsyncSession = Depends(get_session)) -> AnalysisModelRead:
    return await AnalysisModelService(session).activate_model(model_id)


@router.get("/models/{model_id}/validations", response_model=list[AnalysisValidationRead])
async def list_validations(
    model_id: str,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> list[AnalysisValidationRead]:
    return await AnalysisModelService(session).validations(model_id)


@router.post("/models/{model_id}/validations", response_model=AnalysisValidationRead, status_code=201)
async def add_validation(
    model_id: str,
    payload: AnalysisValidationCreate,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> AnalysisValidationRead:
    return await AnalysisModelService(session).add_validation(model_id, payload)


@router.get("/calibration-samples", response_model=list[PositionCalibrationSampleRead])
async def list_calibration_samples(
    region: str | None = None,
    junior_school: str | None = None,
    assessment_stage: str | None = None,
    approved_only: bool = False,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> list[PositionCalibrationSampleRead]:
    return await AnalysisModelService(session).calibration_samples(
        region=region,
        junior_school=junior_school,
        assessment_stage=assessment_stage,
        approved_only=approved_only,
    )


@router.post("/calibration-samples", response_model=PositionCalibrationSampleRead, status_code=201)
async def add_calibration_sample(
    payload: PositionCalibrationSampleCreate,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> PositionCalibrationSampleRead:
    return await AnalysisModelService(session).add_calibration_sample(payload)


@router.post("/calibration-samples/{sample_id}/review", response_model=PositionCalibrationSampleRead)
async def review_calibration_sample(
    sample_id: str,
    payload: PositionCalibrationSampleReview,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> PositionCalibrationSampleRead:
    return await AnalysisModelService(session).review_calibration_sample(sample_id, payload)


class DatasetCreate(BaseModel):
    name: str = Field(min_length=1,max_length=160)
    region: str = Field(min_length=1,max_length=80)
    sample_ids: list[str] = Field(min_length=1,max_length=1000)
    note: str = Field(min_length=1,max_length=1000)

class DatasetActivate(BaseModel):
    note: str = Field(min_length=1,max_length=1000)

@router.get('/calibration-datasets')
async def datasets(_:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.services.calibration_dataset_service import CalibrationDatasetService
    return await CalibrationDatasetService(session).list()

@router.post('/calibration-datasets',status_code=201)
async def freeze_dataset(payload:DatasetCreate,actor:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.services.calibration_dataset_service import CalibrationDatasetService
    return await CalibrationDatasetService(session).create(payload.name,payload.region,payload.sample_ids,payload.note,actor)

@router.post('/calibration-datasets/{identity}/activate')
async def activate_dataset(identity:str,payload:DatasetActivate,_:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.services.calibration_dataset_service import CalibrationDatasetService
    return await CalibrationDatasetService(session).activate(identity,payload.note)


@router.get('/sample-pages')
async def sample_page(page:int=1,query:str='',_:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from sqlalchemy import select,func,or_
    from app.domain.models import PositionCalibrationSample
    from fastapi import HTTPException
    if page<1:raise HTTPException(422,'页码须大于0')
    statement=select(PositionCalibrationSample)
    if query:statement=statement.where(or_(PositionCalibrationSample.junior_school.contains(query,autoescape=True),PositionCalibrationSample.source_note.contains(query,autoescape=True)))
    total=await session.scalar(select(func.count()).select_from(statement.subquery()))
    items=await session.scalars(statement.order_by(PositionCalibrationSample.created_at.desc(),PositionCalibrationSample.id).offset((page-1)*20).limit(20))
    return dict(items=[PositionCalibrationSampleRead.model_validate(item) for item in items],total=total,page=page,page_size=20)


@router.get('/family-outcomes')
async def list_family_outcomes(response: Response, page: int = Query(1, ge=1), year: int | None = Query(None, ge=2020, le=2100),
                               status: Literal['pending_review', 'approved', 'rejected'] | None = None,
                               _: str = Depends(current_data_admin), session: AsyncSession = Depends(get_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    return await FamilyOutcomeService(session).review_page(page, year, status)


@router.post('/family-outcomes/{identity}/review')
async def review_family_outcome(identity: str, payload: OutcomeReview, _: str = Depends(current_data_admin),
                                session: AsyncSession = Depends(get_session)):
    return await FamilyOutcomeService(session).review(identity, payload)
