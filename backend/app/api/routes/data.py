import re
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import func, select
from app.domain.models import UsageEvent

from app.api.dependencies import current_data_admin
from app.core.database import get_session
from app.domain.schemas import (
    ConsumerDataResponse,
    DataFactCreate,
    DataFactRead,
    DataFactReview,
    DataGapCreate,
    DataGapRead,
    DataGapUpdate,
    DataReleaseCreate,
    DataReleaseRead,
    DataSourceCreate,
    DataSourceRead,
    DataSourceUpdate,
    EvidenceCreate,
    EvidenceRead,
    FactLineageRead,
    CollectionJobCreate,
    CollectionJobRead,
    CollectionJobUpdate,
    CollectionReprocessRequest,
    CollectionRunDetail,
    CollectionRunRead,
    DataIngestionRead,
    AdmissionImportCreate,
    GovernanceRuleCreate,
    GovernanceRuleRead,
    OperationAlertRead,
    OperationAlertUpdate,
)
from app.services.data_service import DataService
from app.services import model_assisted_collection as model_collection
from fastapi.responses import FileResponse, JSONResponse
from app.domain.models import DataEvidence
from app.core.config import settings

router = APIRouter(prefix="/data", tags=["data operations"])


@router.get('/ops/model-service')
async def model_service_status(_: str = Depends(current_data_admin), session: AsyncSession = Depends(get_session)):
    config = await model_collection.load_config(session)
    key, source = model_collection.credential()
    return {'config': config, 'provider': '阿里云百炼',
            'credential_ready': bool(key), 'credential_source': source,
            'latest_attempt': await model_collection.latest_attempt(session),
            'last_success': await model_collection.latest_attempt(session, 'succeeded')}


@router.post('/ops/model-service')
async def update_model_service(config: model_collection.ModelCollectionConfig, actor: str = Depends(current_data_admin),
                               session: AsyncSession = Depends(get_session)):
    await model_collection.save_config(session, config, actor)
    return {'config': config, 'credential_ready': model_collection.credential_ready()}


@router.get('/ops/model-service/attempts')
async def model_service_attempts(
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
    status: Literal['running', 'succeeded', 'failed'] | None = None,
    operation: str | None = None,
    _: str = Depends(current_data_admin), session: AsyncSession = Depends(get_session),
):
    if operation is not None and operation not in model_collection.EXTRACTION_OPERATIONS:
        raise HTTPException(422, '未知的提取类型')
    return await model_collection.attempt_history(session, page, page_size, status, operation)


@router.post('/ops/model-service/check')
async def check_model_service(_: str = Depends(current_data_admin), session: AsyncSession = Depends(get_session)):
    key, source = model_collection.credential()
    if not key:
        return {'ok': False, 'message': '凭据文件无法读取' if source == 'unavailable' else '请先配置 API Key'}
    return await model_collection.test_connection(session, await model_collection.load_config(session), key)


@router.post('/ops/model-service/credential')
async def replace_model_credential(request: Request, _: str = Depends(current_data_admin),
                                   session: AsyncSession = Depends(get_session)):
    try:
        payload = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, '请填写有效格式的百炼 API Key') from None
    key = payload.get('api_key') if isinstance(payload, dict) else None
    if not isinstance(key, str) or not re.fullmatch(r'sk-[A-Za-z0-9._-]{7,253}', key):
        raise HTTPException(422, '请填写有效格式的百炼 API Key')
    config = await model_collection.load_config(session)
    result = await model_collection.test_connection(session, config, key)
    if result['ok']:
        try:
            model_collection.store_credential(key)
        except OSError:
            raise HTTPException(503, '连接成功，服务端暂时无法写入凭据') from None
    return result


from pydantic import BaseModel,Field

class BatchReview(BaseModel):
    fact_ids:list[str]=Field(min_length=1,max_length=200)
    decision:Literal['approved','rejected']
    note:str=Field(min_length=1,max_length=1000)

class PlannedRelease(BaseModel):
    release:DataReleaseCreate
    mode:Literal['incremental','replace']='incremental'
    preview_token:str|None=None

@router.get('/ops/summary')
async def ops_summary(_:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.services.operations_service import OperationsService
    return await OperationsService(session).summary()


@router.get('/ops/evidence-calibration/overview')
async def ops_evidence_calibration_overview(
    district: str | None = Query(default=None, max_length=64),
    confidence_grade: str | None = Query(default=None, max_length=32),
    conflict_status: str | None = Query(default=None, max_length=32),
    admission_type: str | None = Query(default=None, max_length=32),
    reference_year: int | None = Query(default=None, ge=2000, le=2100),
    q: str | None = Query(default=None, max_length=100),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    from app.services.evidence_calibration.ops_dashboard import EvidenceCalibrationOpsService

    payload = await EvidenceCalibrationOpsService(session).overview(
        district=district,
        confidence_grade=confidence_grade,
        conflict_status=conflict_status,
        admission_type=admission_type,
        reference_year=reference_year,
        q=q,
        page=page,
        page_size=page_size,
    )
    return JSONResponse(content=payload, headers={"Cache-Control": "private, no-store"})


@router.get('/ops/evidence-calibration/facts/{fact_id}')
async def ops_evidence_calibration_fact_detail(
    fact_id: str,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    from app.services.evidence_calibration.ops_dashboard import EvidenceCalibrationOpsService

    detail = await EvidenceCalibrationOpsService(session).fact_detail(fact_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="未找到该校准事实记录")
    return JSONResponse(content=detail, headers={"Cache-Control": "private, no-store"})


@router.get('/ops/evidence-calibration/gap-radar')
async def ops_evidence_calibration_gap_radar(
    district: str | None = Query(default=None, max_length=64),
    gap_type: str | None = Query(default=None, max_length=32),
    priority: str | None = Query(default=None, max_length=16),
    admission_type: str = Query(default="统招", max_length=32),
    reference_year: int = Query(default=2026, ge=2000, le=2100),
    q: str | None = Query(default=None, max_length=100),
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    from app.services.evidence_calibration.ops_dashboard import EvidenceCalibrationOpsService

    payload = await EvidenceCalibrationOpsService(session).gap_radar(
        district=district,
        gap_type=gap_type,
        priority=priority,
        admission_type=admission_type,
        reference_year=reference_year,
        q=q,
    )
    return JSONResponse(content=payload, headers={"Cache-Control": "private, no-store"})


class SocialImportRequest(BaseModel):
    items: list[dict] = Field(min_length=1, max_length=500)
    mode: Literal["llm", "rule"] = "rule"
    fact_version: str | None = Field(default=None, max_length=48)


@router.post('/ops/evidence-calibration/social-import/preview')
async def ops_evidence_calibration_social_import_preview(
    payload: SocialImportRequest,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    from pydantic import ValidationError
    from app.services.evidence_calibration.ingestion_pipeline import preview_social_import
    from app.services.evidence_calibration.llm_extractor import SocialPostInput

    try:
        parsed_items = [SocialPostInput.model_validate(item) for item in payload.items]
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=f"导入条目格式有误：{exc.errors()[0].get('msg', '字段校验失败')}") from None

    report = await preview_social_import(
        session,
        parsed_items,
        mode=payload.mode,
    )
    return JSONResponse(
        content=report.model_dump(mode="json"),
        headers={"Cache-Control": "private, no-store"},
    )


@router.post('/ops/evidence-calibration/social-import/commit')
async def ops_evidence_calibration_social_import_commit(
    payload: SocialImportRequest,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    from pydantic import ValidationError
    from app.services.evidence_calibration.ingestion_pipeline import commit_social_import
    from app.services.evidence_calibration.llm_extractor import SocialPostInput

    try:
        parsed_items = [SocialPostInput.model_validate(item) for item in payload.items]
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=f"导入条目格式有误：{exc.errors()[0].get('msg', '字段校验失败')}") from None

    report = await commit_social_import(
        session,
        parsed_items,
        mode=payload.mode,
        fact_version=payload.fact_version,
        commit=True,
    )
    return JSONResponse(
        content=report.model_dump(mode="json"),
        headers={"Cache-Control": "private, no-store"},
    )


class CalibratedReleasePreviewRequest(BaseModel):
    region: str = Field(default="西安", min_length=1, max_length=80)
    reference_year: int = Field(default=2026, ge=2020, le=2100)
    admission_type: str = Field(default="统招", min_length=1, max_length=32)
    include_active_c_medium: bool = Field(default=False)


class CalibratedReleasePublishRequest(CalibratedReleasePreviewRequest):
    release_name: str | None = Field(default=None, max_length=160)
    release_note: str = Field(default="", max_length=1500)
    expected_preview_digest: str | None = Field(default=None, max_length=128)


class CalibratedReleaseRollbackRequest(BaseModel):
    target_release_id: str | None = Field(default=None, max_length=64)
    region: str = Field(default="西安", min_length=1, max_length=80)
    reference_year: int = Field(default=2026, ge=2020, le=2100)
    reason: str = Field(default="", max_length=1500)


@router.get('/ops/evidence-calibration/release/status')
async def ops_evidence_calibration_release_status(
    region: str = Query(default="西安", min_length=1, max_length=80),
    reference_year: int = Query(default=2026, ge=2020, le=2100),
    admission_type: str = Query(default="统招", min_length=1, max_length=32),
    include_active_c_medium: bool = Query(default=False),
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    from app.services.evidence_calibration.release_bridge import preview_calibrated_release

    report = await preview_calibrated_release(
        session,
        region=region,
        reference_year=reference_year,
        admission_type=admission_type,
        include_active_c_medium=include_active_c_medium,
    )
    return JSONResponse(
        content=report.model_dump(mode="json"),
        headers={"Cache-Control": "private, no-store"},
    )


@router.post('/ops/evidence-calibration/release/preview')
async def ops_evidence_calibration_release_preview(
    payload: CalibratedReleasePreviewRequest,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    from app.services.evidence_calibration.release_bridge import preview_calibrated_release

    report = await preview_calibrated_release(
        session,
        region=payload.region,
        reference_year=payload.reference_year,
        admission_type=payload.admission_type,
        include_active_c_medium=payload.include_active_c_medium,
    )
    return JSONResponse(
        content=report.model_dump(mode="json"),
        headers={"Cache-Control": "private, no-store"},
    )


@router.post('/ops/evidence-calibration/release/publish', status_code=201)
async def ops_evidence_calibration_release_publish(
    payload: CalibratedReleasePublishRequest,
    actor: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    from app.services.evidence_calibration.release_bridge import publish_calibrated_release

    report = await publish_calibrated_release(
        session,
        region=payload.region,
        reference_year=payload.reference_year,
        admission_type=payload.admission_type,
        include_active_c_medium=payload.include_active_c_medium,
        actor=actor,
        release_note=payload.release_note,
        release_name=payload.release_name,
        expected_preview_digest=payload.expected_preview_digest,
    )
    return JSONResponse(
        status_code=201,
        content=report.model_dump(mode="json"),
        headers={"Cache-Control": "private, no-store"},
    )


@router.post('/ops/evidence-calibration/release/rollback')
async def ops_evidence_calibration_release_rollback(
    payload: CalibratedReleaseRollbackRequest,
    actor: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    from app.services.evidence_calibration.release_bridge import rollback_calibrated_release

    report = await rollback_calibrated_release(
        session,
        target_release_id=payload.target_release_id,
        region=payload.region,
        reference_year=payload.reference_year,
        actor=actor,
        reason=payload.reason,
    )
    return JSONResponse(
        content=report.model_dump(mode="json"),
        headers={"Cache-Control": "private, no-store"},
    )

@router.get('/ops/material/{evidence_id}')
async def ops_material(evidence_id:str,_:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.domain.models import DataIngestion,DataFact,DataSource
    evidence=await session.get(DataEvidence,evidence_id)
    if not evidence:raise HTTPException(404,'原始资料不存在')
    source=await session.get(DataSource,evidence.source_id) if evidence.source_id else None
    materials=list(await session.scalars(select(DataIngestion).where(DataIngestion.evidence_id==evidence_id)))
    candidates=list(await session.scalars(select(DataFact).where(DataFact.evidence_ids.contains('"'+evidence_id+'"'))))
    return dict(id=evidence.id,title=evidence.title,url=evidence.url,excerpt=evidence.excerpt,
        source_name=source.name if source else None,file_available=bool(evidence.file_path),
        text='\n'.join(m.extraction_text or '' for m in materials),
        progress=dict(materials=len(materials),candidates=len(candidates),pending=sum(f.status=='pending_review' for f in candidates),approved=sum(f.status=='approved' for f in candidates)),
        facts=[DataFactRead.model_validate(f) for f in candidates])

@router.get('/ops/governance-summary')
async def ops_governance_summary(_:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.domain.models import CollectionRun,DataFact
    runs=await session.execute(select(CollectionRun.status,func.count()).group_by(CollectionRun.status))
    return dict(run_results=dict(runs.all()),
        pending=await session.scalar(select(func.count()).select_from(DataFact).where(DataFact.status=='pending_review')),
        pipeline=['原件留存','正文/表格提取','类型与年度识别','学校与口径匹配','必填校验','去重与冲突检测','人工审核'],
        note='已提取或已治理表示完成处理步骤，不等于业务内容已核实或已发布。')

@router.get('/ops/business-data')
async def ops_business_data(page:int=Query(1,ge=1),page_size:int=Query(20,ge=1,le=100),query:str='',category:str='',region:str='',year:int|None=None,
    _:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.services.operations_service import OperationsService
    return await OperationsService(session).business_data(page,page_size,query,category,region,year)

@router.get('/ops/records/{kind}')
async def ops_records(kind:Literal['facts','materials','runs','evidence','alerts','gaps'],page:int=Query(1,ge=1),page_size:int=Query(20,ge=1,le=100),
    query:str=Query('',max_length=100),status:str|None=None,category:str|None=None,source:str|None=None,
    _:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.services.operations_service import OperationsService
    return await OperationsService(session).page(kind,page,page_size,query,status,category,source)

@router.post('/ops/batch-review')
async def ops_batch_review(payload:BatchReview,actor:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.services.operations_service import OperationsService
    return await OperationsService(session).batch_review(payload.fact_ids,payload.decision,payload.note,actor)

@router.post('/ops/release-preview')
async def ops_release_preview(payload:PlannedRelease,_:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.services.operations_service import OperationsService
    return await OperationsService(session).release_preview(payload.release,payload.mode)

@router.post('/ops/release-apply')
async def ops_release_apply(payload:PlannedRelease,actor:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.services.operations_service import OperationsService
    return await OperationsService(session).release_apply(payload.release,payload.mode,payload.preview_token,actor)

@router.get('/school-library')
async def school_library(region:str='西安',year:int=Query(default=2027,ge=2020,le=2100),query:str=Query(default='',max_length=80),
    _:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.services.school_library_service import SchoolLibraryService
    return await SchoolLibraryService(session).schools(region,year,query)

@router.get('/ops/schools')
async def ops_schools(region:str='西安',year:int=2027,query:str='',page:int=Query(1,ge=1),page_size:int=Query(20,ge=1,le=100),district:str='',missing:bool=False,complete:bool=False,
    _:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.services.school_library_service import SchoolLibraryService
    return await SchoolLibraryService(session).page(region,year,query,page,page_size,district,missing,complete)

@router.get('/school-library/{school_id}')
async def school_library_detail(school_id:str,region:str='西安',year:int=Query(default=2027,ge=2020,le=2100),
    _:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.services.school_library_service import SchoolLibraryService
    return await SchoolLibraryService(session).detail(school_id,region,year)

from app.domain.schemas import SchoolRevisionCreate

@router.post('/school-library/{school_id}/revisions',status_code=201)
async def school_library_revise(school_id:str,payload:SchoolRevisionCreate,actor:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.services.school_library_service import SchoolLibraryService
    return await SchoolLibraryService(session).revise(school_id,payload,actor)

@router.get('/school-revisions/{fact_id}/preview')
async def school_revision_preview(fact_id:str,_:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.services.school_library_service import SchoolLibraryService
    return await SchoolLibraryService(session).publish(fact_id,_,preview=True)

@router.post('/school-revisions/{fact_id}/publish')
async def school_revision_publish(fact_id:str,actor:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    from app.services.school_library_service import SchoolLibraryService
    return await SchoolLibraryService(session).publish(fact_id,actor)

@router.get('/operations-health')
async def operations_health(_:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    import shutil
    from datetime import datetime,timezone,timedelta
    from app.domain.models import Exam,CollectionJob,OperationAlert
    now=datetime.now(timezone.utc)
    heartbeat=settings.upload_dir/'.scheduler-heartbeat'
    age=(now-datetime.fromtimestamp(heartbeat.stat().st_mtime,timezone.utc)).total_seconds() if heartbeat.exists() else None
    pending=await session.scalar(select(func.count(Exam.id)).where(Exam.analysis_status=='pending'))
    failed=await session.scalar(select(func.count(Exam.id)).where(Exam.analysis_status=='failed'))
    stale=await session.scalar(select(func.count(Exam.id)).where(
        Exam.analysis_status=='running',
        Exam.updated_at<now-timedelta(minutes=settings.analysis_running_timeout_minutes),
    ))
    return dict(scheduler_heartbeat_age_seconds=round(age) if age is not None else None,
        scheduler_status='ok' if age is not None and age<180 else 'stale',
        analysis_pending=pending,analysis_failed=failed,analysis_stale=stale,
        disk_free_bytes=shutil.disk_usage(settings.upload_dir).free,
        open_alerts=await session.scalar(select(func.count(OperationAlert.id)).where(OperationAlert.status=='open')))

@router.post('/service-pricing', status_code=201)
async def service_pricing(payload: dict, actor: str = Depends(current_data_admin), session: AsyncSession = Depends(get_session)):
    from datetime import datetime, timezone
    from math import isfinite
    price = payload.get('ocr_price_per_image')
    if isinstance(price,bool) or not isinstance(price,(int,float)) or not isfinite(price) or not 0 <= price <= 10 or not payload.get('basis'):
        raise HTTPException(status_code=422, detail='请填写每张单价（0—10元）及账单/套餐依据')
    return await DataService(session).create_governance_rule(GovernanceRuleCreate(name='服务计价',
        version='pricing-'+datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f'),
        rules={'ocr_price_per_image':price,'basis':str(payload['basis'])[:1000]}),actor)

@router.get('/evidence/{evidence_id}/file')
async def evidence_file(evidence_id: str, _: str = Depends(current_data_admin), session: AsyncSession = Depends(get_session)):
    evidence = await session.get(DataEvidence, evidence_id)
    if not evidence or not evidence.file_path:
        raise HTTPException(status_code=404, detail='原始附件不存在')
    path = (settings.upload_dir / evidence.file_path).resolve()
    if not path.is_relative_to(settings.upload_dir.resolve()) or not path.is_file():
        raise HTTPException(status_code=404, detail='原始附件不存在')
    return FileResponse(path, filename=path.name, headers={'Cache-Control':'private, no-store'})

@router.get("/usage-summary")
async def usage_summary(_: str = Depends(current_data_admin), session: AsyncSession = Depends(get_session)):
    rows = await session.execute(select(UsageEvent.provider, UsageEvent.operation, func.count(UsageEvent.id),
        func.sum(UsageEvent.input_units), func.sum(UsageEvent.output_units), func.sum(UsageEvent.estimated_cost))
        .group_by(UsageEvent.provider, UsageEvent.operation))
    items = [{"provider": p, "operation": o, "calls": c or 0, "input_units": i or 0, "output_units": out or 0, "estimated_cost": cost or 0}
             for p, o, c, i, out, cost in rows]
    unpriced = await session.scalar(select(func.count(UsageEvent.id)).where(UsageEvent.price_version.is_(None),UsageEvent.provider!='internal'))
    return {"items": items, "total_calls": sum(i["calls"] for i in items if i['provider']!='internal'), "estimated_cost": sum(i["estimated_cost"] for i in items),
            "unpriced_calls":unpriced or 0, "cost_status":'pending_price' if unpriced else 'estimated'}

@router.get('/usage-ledger')
async def usage_ledger(owner_id: str | None = None, operation: str | None = None,
    provider: str | None = None, status: Literal['succeeded', 'failed'] | None = None,
    page: int = Query(1, ge=1), page_size: int | None = Query(None, ge=1, le=100),
    limit: int = Query(default=100,ge=1,le=500), _:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    size = page_size or limit
    statement=select(UsageEvent).where(UsageEvent.provider!='internal')
    if owner_id:statement=statement.where(UsageEvent.owner_id==owner_id)
    if operation:statement=statement.where(UsageEvent.operation==operation)
    if provider:statement=statement.where(UsageEvent.provider==provider)
    if status:statement=statement.where(UsageEvent.status==status)
    total = await session.scalar(select(func.count()).select_from(statement.subquery()))
    rows=list(await session.scalars(statement.order_by(UsageEvent.created_at.desc(), UsageEvent.id.desc())
                                   .offset((page - 1) * size).limit(size)))
    return {'items':[dict(id=r.id,operation=r.operation,provider=r.provider,request_id=r.request_id,
        owner_id=r.owner_id,created_at=r.created_at,status=r.status,input_units=r.input_units,output_units=r.output_units,unit_type=r.unit_type,
        estimated_cost=r.estimated_cost if r.price_version else None,price_version=r.price_version,
        duration_ms=r.metadata_json.get('duration_ms'),billing_status=r.metadata_json.get('billing_status','unknown_pending_reconciliation'),
        model=r.metadata_json.get('model'),error_code=r.metadata_json.get('error_code'),error_message=r.metadata_json.get('error_message'),
        cost_scope=r.metadata_json.get('cost_scope','family' if r.owner_id else 'shared_operations')) for r in rows],
        'total':total,'page':page,'page_size':size,
        'estimated_total':sum(r.estimated_cost for r in rows if r.price_version),
        'unpriced_calls':sum(r.price_version is None for r in rows),
        'note':'本页费用为估算，失败调用以服务商账单为准。'}


@router.get("/consumer/school-options")
async def school_options(
    region: str = Query(max_length=80), reference_year: int = Query(ge=2020, le=2100),
    rank: int | None = Query(default=None, ge=1),
    query: str = Query(default="", max_length=80),
    band: str = Query(default="nearby", pattern="^(nearby|all)$"),
    rank_low: int | None = Query(default=None, ge=1),
    rank_high: int | None = Query(default=None, ge=1),
    district: str = Query(default='', max_length=80),
    ownership: str = Query(default='', max_length=40),
    session: AsyncSession = Depends(get_session),
):
    if (rank_low is None) != (rank_high is None) or (rank_low is not None and rank_low > rank_high):
        raise HTTPException(status_code=422, detail="请提供完整且顺序正确的排名范围")
    return await DataService(session).school_options(region, reference_year, rank, query, band, rank_low, rank_high,
                                                     district=district, ownership=ownership)


@router.get('/consumer/school-directory')
async def consumer_school_directory(
    region: str = Query(max_length=80), reference_year: int = Query(ge=2020, le=2100),
    session: AsyncSession = Depends(get_session),
):
    from app.services.evidence_calibration.guardrails import (
        CalibratedFactGuardrailResolver,
        build_school_guardrail,
        resolve_full_mark_for_year,
    )
    from app.services.school_library_service import SchoolLibraryService
    from app.services.school_reference import school_districts

    schools = await SchoolLibraryService(session).schools(region, reference_year)
    calibrated_map = await CalibratedFactGuardrailResolver(session).load_for_schools(
        school_names=[school['name'] for school in schools],
        school_codes=[school['school_code'] for school in schools if school.get('school_code')],
        region=region,
        max_reference_year=reference_year,
    )
    fields = ('name', 'campus', 'school_code', 'district', 'commuter_zone', 'ownership', 'aliases', 'level')
    enriched = []
    for school in schools:
        fact = (
            calibrated_map.get(school['school_code'])
            if school.get('school_code') and school['school_code'] in calibrated_map
            else calibrated_map.get(school['name'])
        )
        row_year = school.get('reference_year') or reference_year
        view = build_school_guardrail(
            fact,
            school_name=school['name'],
            school_code=school.get('school_code'),
            campus=school.get('campus'),
            region=region,
            fallback_year=row_year,
            fallback_admission_type='统招',
            fallback_full_mark=resolve_full_mark_for_year(row_year, region),
            audience='parent',
        )
        dumped = view.model_dump(mode='json')
        enriched.append({
            **{field: school[field] for field in fields},
            'confidence_grade': view.confidence_grade,
            'confidence_label': view.confidence_label,
            'display_value_mode': view.display_value_mode,
            'display_score_text': view.display_score_text,
            'caliber_tags': dumped['caliber_tags'],
            'safety_anchor_eligible': view.safety_anchor_eligible,
            'safety_guardrail_warning': view.safety_guardrail_warning,
            'evidence_disclosure': dumped['evidence_disclosure'],
            'ranking_excluded': view.ranking_excluded,
        })
    return {'schools': enriched,
            'filters': {'district': school_districts(school['district'] for school in schools),
                        'ownership': sorted({school['ownership'] for school in schools if school['ownership']})}}


@router.post("/admissions/import", response_model=list[DataFactRead], status_code=201)
async def import_admissions(
    payload: AdmissionImportCreate,
    actor: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> list[DataFactRead]:
    return await DataService(session).import_admissions(payload, actor)


@router.post("/governance-rules", response_model=GovernanceRuleRead, status_code=201)
async def create_governance_rule(
    payload: GovernanceRuleCreate,
    actor: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> GovernanceRuleRead:
    return await DataService(session).create_governance_rule(payload, actor)


@router.get("/governance-rules", response_model=list[GovernanceRuleRead])
async def list_governance_rules(
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> list[GovernanceRuleRead]:
    return await DataService(session).list_governance_rules()


@router.get("/alerts", response_model=list[OperationAlertRead])
async def list_alerts(
    status: str | None = Query(default=None, pattern="^(open|resolved)$"),
    severity: str | None = Query(default=None, pattern="^(low|medium|high)$"),
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> list[OperationAlertRead]:
    return await DataService(session).list_alerts(status=status, severity=severity)


@router.patch("/alerts/{alert_id}", response_model=OperationAlertRead)
async def update_alert(
    alert_id: str,
    payload: OperationAlertUpdate,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> OperationAlertRead:
    return await DataService(session).update_alert(alert_id, payload)


@router.post("/gaps", response_model=DataGapRead, status_code=201)
async def create_or_increment_gap(
    payload: DataGapCreate,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> DataGapRead:
    return await DataService(session).create_or_increment_gap(payload)


@router.get("/gaps", response_model=list[DataGapRead])
async def list_gaps(
    status: str | None = Query(default=None, pattern="^(open|resolved)$"),
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> list[DataGapRead]:
    return await DataService(session).list_gaps(status)


@router.patch("/gaps/{gap_id}", response_model=DataGapRead)
async def update_gap(
    gap_id: str,
    payload: DataGapUpdate,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> DataGapRead:
    return await DataService(session).update_gap(gap_id, payload)


@router.post("/sources", response_model=DataSourceRead, status_code=201)
async def create_source(
    payload: DataSourceCreate,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> DataSourceRead:
    return await DataService(session).create_source(payload)


@router.get("/sources", response_model=list[DataSourceRead])
async def list_sources(
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> list[DataSourceRead]:
    return await DataService(session).list_sources()


@router.get('/sources/{source_id}/references')
async def source_references(source_id:str,_:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    return await DataService(session).source_references(source_id)

@router.patch('/sources/{source_id}',response_model=DataSourceRead)
async def update_source(source_id:str,payload:DataSourceUpdate,_:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    return await DataService(session).update_source(source_id,payload)

@router.delete('/sources/{source_id}')
async def delete_source(source_id:str,_:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    return await DataService(session).remove_source(source_id)

@router.post("/evidence", response_model=EvidenceRead, status_code=201)
async def create_evidence(
    payload: EvidenceCreate,
    actor: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> EvidenceRead:
    return await DataService(session).create_evidence(payload, actor)


@router.get("/evidence", response_model=list[EvidenceRead])
async def list_evidence(
    source_id: str | None = Query(default=None),
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> list[EvidenceRead]:
    return await DataService(session).list_evidence(source_id)


@router.post("/ingestions/documents", response_model=DataIngestionRead, status_code=201)
async def ingest_document(
    title: str = Form(min_length=1, max_length=240),
    file: UploadFile = File(...),
    source_id: str | None = Form(default=None),
    actor: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> DataIngestionRead:
    return await DataService(session).ingest_document(source_id=source_id, title=title, file=file, actor=actor)


@router.get("/ingestions", response_model=list[DataIngestionRead])
async def list_ingestions(
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> list[DataIngestionRead]:
    return await DataService(session).list_ingestions()


@router.post("/collection-jobs", response_model=CollectionJobRead, status_code=201)
async def create_collection_job(
    payload: CollectionJobCreate,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> CollectionJobRead:
    return await DataService(session).create_collection_job(payload)


@router.get("/collection-jobs", response_model=list[CollectionJobRead])
async def list_collection_jobs(
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> list[CollectionJobRead]:
    return await DataService(session).list_collection_jobs()


@router.patch("/collection-jobs/{job_id}", response_model=CollectionJobRead)
async def update_collection_job(
    job_id: str,
    payload: CollectionJobUpdate,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> CollectionJobRead:
    return await DataService(session).update_collection_job(job_id, payload)


@router.delete('/collection-jobs/{job_id}')
async def delete_collection_job(job_id:str,_:str=Depends(current_data_admin),session:AsyncSession=Depends(get_session)):
    return await DataService(session).remove_collection_job(job_id)

@router.post("/collection-jobs/{job_id}/run", response_model=DataIngestionRead)
async def run_collection_job(
    job_id: str,
    actor: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> DataIngestionRead:
    return await DataService(session).run_collection_job(job_id, actor)


@router.get("/collection-runs", response_model=list[CollectionRunRead])
async def list_collection_runs(
    job_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> list[CollectionRunRead]:
    return await DataService(session).list_collection_runs(job_id=job_id, status=status)


@router.get("/collection-runs/{run_id}", response_model=CollectionRunDetail)
async def collection_run_detail(
    run_id: str,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> CollectionRunDetail:
    return await DataService(session).collection_run_detail(run_id)


@router.post("/collection-runs/{run_id}/retry", response_model=DataIngestionRead)
async def retry_collection_run(
    run_id: str,
    actor: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> DataIngestionRead:
    return await DataService(session).retry_collection_run(run_id, actor)


@router.post("/collection-runs/{run_id}/reprocess", response_model=DataIngestionRead)
async def reprocess_collection_run(
    run_id: str,
    payload: CollectionReprocessRequest,
    actor: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> DataIngestionRead:
    return await DataService(session).reprocess_collection_run(run_id, payload, actor)


@router.post("/facts", response_model=DataFactRead, status_code=201)
async def create_fact(
    payload: DataFactCreate,
    actor: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> DataFactRead:
    return await DataService(session).create_fact(payload, actor)


@router.get("/facts", response_model=list[DataFactRead])
async def list_facts(
    status: str | None = Query(default=None, pattern="^(pending_review|approved|rejected)$"),
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> list[DataFactRead]:
    return await DataService(session).list_facts(status)


@router.get("/facts/{fact_id}/lineage", response_model=FactLineageRead)
async def fact_lineage(
    fact_id: str,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> FactLineageRead:
    return await DataService(session).fact_lineage(fact_id)


@router.post("/facts/{fact_id}/review", response_model=DataFactRead)
async def review_fact(
    fact_id: str,
    payload: DataFactReview,
    actor: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> DataFactRead:
    return await DataService(session).review_fact(fact_id, payload, actor)


@router.post("/releases", response_model=DataReleaseRead, status_code=201)
async def publish_release(
    payload: DataReleaseCreate,
    actor: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> DataReleaseRead:
    return await DataService(session).publish_release(payload, actor)


@router.get("/releases", response_model=list[DataReleaseRead])
async def list_releases(
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> list[DataReleaseRead]:
    return await DataService(session).list_releases()

@router.post('/releases/{release_id}/restore', response_model=DataReleaseRead)
async def restore_release(release_id: str, actor: str = Depends(current_data_admin), session: AsyncSession = Depends(get_session)):
    from app.domain.models import DataRelease
    release = await session.get(DataRelease, release_id)
    if not release:
        raise HTTPException(status_code=404, detail='发布版本不存在')
    service = DataService(session)
    facts = await service.release_facts(release_id)
    return await service.publish_release(DataReleaseCreate(name=f'{release.name}（恢复）',region=release.region,
        reference_year=release.reference_year, fact_ids=[f.id for f in facts], environment=release.environment,
        data_purpose=release.data_purpose, usable_for_prediction=release.usable_for_prediction,
        notes=f'恢复版本 {release.id}'),actor)


@router.get("/releases/{release_id}/facts", response_model=list[DataFactRead])
async def release_facts(
    release_id: str,
    _: str = Depends(current_data_admin),
    session: AsyncSession = Depends(get_session),
) -> list[DataFactRead]:
    return await DataService(session).release_facts(release_id)


@router.get("/consumer/school-search", response_model=ConsumerDataResponse)
async def search_schools(
    region: str,
    reference_year: int,
    query: str = Query(min_length=1, max_length=80),
    school_stage: str = Query(pattern="^(junior|senior)$"),
    session: AsyncSession = Depends(get_session),
) -> ConsumerDataResponse:
    response = await DataService(session).search_schools(region, reference_year, query, school_stage)
    return _public_school_response(response)


def _public_school_response(response: ConsumerDataResponse) -> ConsumerDataResponse:
    """Return the public school view without internal evidence attachments or review metadata."""
    scope_fields = {'school_code', 'campus', 'batch', 'admission_type', 'admission_unit', 'evidence_kind',
                    'plan_category', 'source_page', 'source_row', 'kind', 'canonical_admission'}
    value_fields = {
        'school_stage', 'short_name', 'aliases', 'level', 'ownership', 'district', 'school_code', 'campus',
        'summary', 'address', 'phone', 'website', 'boarding', 'tuition', 'management', 'transport', 'tags',
        'batch', 'classes', 'note', 'cohort_year', 'sample_size', 'statistical_scope', 'first_tier_rate',
        'six_hundred_rate', 'high_score_count', 'double_first_class_rate', 'undergraduate_rate',
        'score', 'score_range', 'full_mark', 'rank', 'rank_kind', 'source', 'source_title', 'source_url',
        'published_on', 'total_plan', 'enrollment', 'plan', 'count', 'unified', 'directional',
        'featured_quota', 'featured_within_unified', 'directional_category', 'quota_to_school',
        'remaining_seats', 'filing_threshold', 'eligibility', 'application_date', 'application_hours', 'track',
        'round', 'partner', 'source_name_raw', 'quotaToSchool', 'featuredQuota', 'specialSports',
        'specialArts', 'otherPlan', 'featuredDescription', 'sports', 'arts', 'year', 'firstTierRate',
        'sixHundredRate', 'highScoreCount', 'doubleFirstClassRate', 'undergraduateRate',
    }
    for fact in response.facts:
        fact.scope = {key: value for key, value in fact.scope.items() if key in scope_fields}
        fact.value = {key: value for key, value in fact.value.items() if key in value_fields}
        for evidence in fact.evidence:
            evidence.file_path = None
            evidence.excerpt = None
    return response


@router.get("/consumer/schools/{school_name}", response_model=ConsumerDataResponse)
async def consume_school(
    school_name: str,
    region: str,
    reference_year: int,
    school_code: str | None = None,
    campus: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> ConsumerDataResponse:
    from app.services.evidence_calibration.guardrails import (
        CalibratedFactGuardrailResolver,
        build_school_guardrail,
        resolve_full_mark_for_year,
    )
    from app.services.position_engine import PositionEngine
    from app.services.school_reference import legacy_school

    service = DataService(session)
    response = await service.consume("school", region, reference_year, school_name)
    curves_by_year = await service.published_rank_curves_by_year(region, reference_year + 1)
    matching = [fact for fact in response.facts if
                (not school_code or (fact.scope.get('school_code') or fact.value.get('school_code')) in (None, school_code)) and
                (not campus or (fact.scope.get('campus') or fact.value.get('campus')) in (None, campus))]
    basic = next((fact for fact in matching if fact.field in ('学校基本信息','学校档案')), None)
    code = school_code or (basic.value.get('school_code') if basic else None)
    site = campus or (basic.value.get('campus') if basic else None)
    reference = legacy_school(school_name, code, site) if basic and region == '西安' else None
    canonical_years = {str(fact.reference_year) for fact in matching
                       if fact.field == '录取参考线' and fact.scope.get('canonical_admission') is True}
    if reference and canonical_years:
        reference = {**reference, 'lines': {year: score for year, score in reference.get('lines', {}).items()
                                            if str(year) not in canonical_years}}
    options = await service.school_options(region, reference_year, None, query=school_name, band='all') if basic else {}
    rank_range = next((row.get('rank_range') for row in options.get('schools', []) if row['name'] == school_name), None)

    admission_fact = next(
        (fact for fact in sorted(matching, key=lambda item: item.reference_year, reverse=True)
         if fact.field == '录取参考线'),
        None,
    )
    fallback_year = admission_fact.reference_year if admission_fact else (reference_year - 1 if reference_year > 2020 else reference_year)
    fallback_admission_type = (
        admission_fact.scope.get('admission_type') if admission_fact else None
    ) or '统招'
    explicit_fact_full_mark = (
        admission_fact.value.get('full_mark')
        if admission_fact and isinstance(admission_fact.value.get('full_mark'), (int, float))
        else None
    )
    fallback_full_mark = resolve_full_mark_for_year(
        fallback_year,
        region,
        explicit_full_mark=explicit_fact_full_mark,
    )

    calibrated_rows = await CalibratedFactGuardrailResolver(session).list_for_school(
        school_name=school_name,
        school_code=code,
        campus=site if site and site != '本部' else None,
        region=region,
        max_reference_year=reference_year,
    )
    calibrated_views = [
        build_school_guardrail(
            row,
            school_name=school_name,
            school_code=code,
            campus=site,
            region=region,
            fallback_year=fallback_year,
            fallback_admission_type=fallback_admission_type,
            fallback_full_mark=fallback_full_mark,
            audience='parent',
        )
        for row in calibrated_rows
    ]
    primary_view = (
        calibrated_views[0]
        if calibrated_views
        else build_school_guardrail(
            None,
            school_name=school_name,
            school_code=code,
            campus=site,
            region=region,
            fallback_year=fallback_year,
            fallback_admission_type=fallback_admission_type,
            fallback_full_mark=fallback_full_mark,
            audience='parent',
        )
    )
    if primary_view.ranking_excluded:
        # Defense-in-depth (N5): do not leak definite cutoff score/rank lines on D-grade schools.
        rank_range = None
        matching = [fact for fact in matching if fact.field != '录取参考线']
        if reference:
            reference = {**reference, 'lines': {}, 'estimate': None}

    basic_val = basic.value if basic else {}
    legacy_ref = reference or {}
    raw_district = basic_val.get('district')
    district = (
        legacy_ref.get('district')
        if raw_district == '雁塔区' and legacy_ref.get('district') == '高新区'
        else (raw_district or legacy_ref.get('district'))
    )
    ownership = basic_val.get('ownership') or (legacy_ref.get('plan') or {}).get('source')
    batch = basic_val.get('batch') or legacy_ref.get('batch') or next(
        (
            f.scope.get('batch')
            for f in sorted(matching, key=lambda item: item.reference_year, reverse=True)
            if f.field == '录取参考线'
            and f.scope.get('batch') in ('第一批次', '第二批次', '正常批', '普通批')
        ),
        None,
    )
    school_profile = {
        'name': school_name,
        'ownership': ownership,
        'batch': batch,
        'district': district,
        'level': basic_val.get('level'),
        'campus': site or legacy_ref.get('campus'),
        'school_code': code or legacy_ref.get('code'),
    }

    def _lookup_year_rank(
        year: int,
        score_val: float | None,
        score_range_val: list[float] | None,
        full_mark_val: float | None,
    ) -> tuple[int | None, list[int] | None]:
        curve_entry = curves_by_year.get(year)
        if not curve_entry:
            return None, None
        curve_max, points = curve_entry
        if curve_max is not None and full_mark_val is not None and abs(curve_max - full_mark_val) > 1.0:
            return None, None
        engine = PositionEngine(points)
        derived_range: list[int] | None = None
        if score_range_val and len(score_range_val) == 2 and score_range_val[0] < score_range_val[1]:
            r_lo = engine.estimate(score_range_val[1]).rank
            r_hi = engine.estimate(score_range_val[0]).rank
            if r_lo is not None and r_hi is not None:
                derived_range = [min(r_lo, r_hi), max(r_lo, r_hi)]
        mid_score = (
            score_val
            if score_val is not None
            else ((score_range_val[0] + score_range_val[1]) / 2.0 if score_range_val else None)
        )
        derived_rank = engine.estimate(mid_score).rank if mid_score is not None else None
        if derived_rank is None and derived_range:
            derived_rank = round((derived_range[0] + derived_range[1]) / 2)
        return derived_rank, derived_range

    admission_references: list[dict] = []
    if not primary_view.ranking_excluded:
        refs_by_year: dict[int, dict] = {}
        allowed_batches = (None, '', '第一批次', '第二批次', '正常批', '普通批')
        unified_types = (None, '', '统招', '统招参考', '历史录取参考', '录取参考')

        for view in calibrated_views:
            if not view.calibrated or view.ranking_excluded or view.reference_year is None:
                continue
            yr = int(view.reference_year)
            if yr >= reference_year or yr in refs_by_year:
                continue
            if (view.admission_type or '统招') not in unified_types:
                continue
            fm = view.score_full_mark or resolve_full_mark_for_year(yr, region)
            is_c = view.confidence_grade == 'C_medium' or view.display_value_mode == 'interval_only'
            s_range = (
                [float(view.display_interval[0]), float(view.display_interval[1])]
                if view.display_interval
                else None
            )
            s_val = (
                None
                if is_c
                else (
                    float(view.display_point_estimate)
                    if view.display_point_estimate is not None
                    else (round((s_range[0] + s_range[1]) / 2.0, 1) if s_range else None)
                )
            )
            r_range = list(view.display_rank_range) if view.display_rank_range else None
            r_val = round((r_range[0] + r_range[1]) / 2) if r_range else None
            if r_val is None:
                r_val, derived_range = _lookup_year_rank(yr, s_val, s_range, fm)
                if r_range is None:
                    r_range = derived_range
            refs_by_year[yr] = {
                'year': yr,
                'admission_type': '统招',
                'full_mark': int(fm) if fm and float(fm).is_integer() else fm,
                'score': s_val,
                'score_range': s_range,
                'display_mode': view.display_value_mode,
                'rank': r_val,
                'rank_range': r_range,
                'confidence_grade': view.confidence_grade,
            }

        for fact in sorted(matching, key=lambda item: item.reference_year, reverse=True):
            if fact.field != '录取参考线':
                continue
            yr = int(fact.reference_year)
            if yr >= reference_year:
                continue
            adm_type = fact.scope.get('admission_type')
            fact_batch = fact.scope.get('batch')
            if adm_type not in unified_types:
                continue
            if fact_batch not in allowed_batches and adm_type != '统招参考':
                continue
            val = fact.value or {}
            raw_rank = val.get('rank')
            valid_rank = (
                int(raw_rank)
                if isinstance(raw_rank, int)
                and not isinstance(raw_rank, bool)
                and raw_rank > 0
                and val.get('rank_kind') in ('curve_derived', 'verified_actual')
                else None
            )
            if yr in refs_by_year:
                if refs_by_year[yr]['rank'] is None and valid_rank is not None:
                    refs_by_year[yr]['rank'] = valid_rank
                continue
            raw_score = val.get('score')
            obs_range = val.get('score_range')
            valid_obs = (
                isinstance(obs_range, list)
                and len(obs_range) == 2
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in obs_range)
                and obs_range[0] <= obs_range[1]
            )
            if not isinstance(raw_score, (int, float)) and not valid_obs:
                continue
            fm = (
                float(val['full_mark'])
                if isinstance(val.get('full_mark'), (int, float)) and not isinstance(val.get('full_mark'), bool)
                else resolve_full_mark_for_year(yr, region)
            )
            is_c = val.get('confidence_grade') == 'C_medium' or val.get('interval_only_reference') is True
            s_range = [float(obs_range[0]), float(obs_range[1])] if valid_obs else None
            if is_c and not s_range and isinstance(raw_score, (int, float)):
                s_range = [round(max(0.0, float(raw_score) - 1.0), 1), round(float(raw_score) + 1.0, 1)]
            s_val = None if is_c else (float(raw_score) if isinstance(raw_score, (int, float)) else None)
            r_val = valid_rank
            r_range = None
            if r_val is None:
                r_val, r_range = _lookup_year_rank(yr, s_val, s_range, fm)
            refs_by_year[yr] = {
                'year': yr,
                'admission_type': '统招',
                'full_mark': int(fm) if fm and float(fm).is_integer() else fm,
                'score': s_val,
                'score_range': s_range,
                'display_mode': 'interval_only' if is_c else ('narrow_interval' if s_range and s_range[0] != s_range[1] else 'historical'),
                'rank': r_val,
                'rank_range': r_range,
                'confidence_grade': val.get('confidence_grade'),
            }

        for year_key, raw_score in (legacy_ref.get('lines') or {}).items():
            try:
                yr = int(year_key)
            except (TypeError, ValueError):
                continue
            if yr >= reference_year or yr in refs_by_year:
                continue
            if not isinstance(raw_score, (int, float)) or isinstance(raw_score, bool):
                continue
            fm = resolve_full_mark_for_year(yr, region)
            r_val, r_range = _lookup_year_rank(yr, float(raw_score), None, fm)
            refs_by_year[yr] = {
                'year': yr,
                'admission_type': '统招',
                'full_mark': int(fm) if fm and float(fm).is_integer() else fm,
                'score': float(raw_score),
                'score_range': None,
                'display_mode': 'historical',
                'rank': r_val,
                'rank_range': r_range,
                'confidence_grade': None,
            }

        ordered_years = sorted(refs_by_year.keys(), reverse=True)
        recent_years = [yr for yr in ordered_years if yr >= 2025]
        selected_years = recent_years if recent_years else ordered_years[:2]
        admission_references = [refs_by_year[yr] for yr in selected_years]

    primary_dumped = primary_view.model_dump(mode='json')
    return _public_school_response(ConsumerDataResponse(
        release=response.release,
        facts=matching,
        historical_school_reference=reference,
        school_rank_range=rank_range,
        school_profile=school_profile,
        admission_references=admission_references,
        confidence_grade=primary_view.confidence_grade,
        confidence_label=primary_view.confidence_label,
        display_value_mode=primary_view.display_value_mode,
        caliber_tags=primary_dumped['caliber_tags'],
        safety_anchor_eligible=primary_view.safety_anchor_eligible,
        safety_guardrail_warning=primary_view.safety_guardrail_warning,
        evidence_disclosure=primary_dumped['evidence_disclosure'],
        calibrated_fact=primary_dumped,
        calibrated_facts=[item.model_dump(mode='json') for item in calibrated_views],
    ))


@router.get("/consumer/admissions", response_model=ConsumerDataResponse)
async def consume_admissions(
    region: str,
    reference_year: int,
    session: AsyncSession = Depends(get_session),
) -> ConsumerDataResponse:
    return await DataService(session).consume("admission", region, reference_year)


@router.get("/consumer/policies", response_model=ConsumerDataResponse)
async def consume_policies(
    region: str,
    reference_year: int,
    session: AsyncSession = Depends(get_session),
) -> ConsumerDataResponse:
    return await DataService(session).consume("policy", region, reference_year)
