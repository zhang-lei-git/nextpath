import json
from uuid import uuid4
from dataclasses import replace
from datetime import date
from fastapi.testclient import TestClient
from app.main import app
from app.core.config import settings
from app.services.prediction import BaselinePredictionEngine, PredictionInput
from app.services.published_reference_data import PublishedReferenceData
from app.services.model_artifacts import capture_artifact,replay,replay_context


def test_saved_artifact_replays_after_live_source_changes(monkeypatch,tmp_path):
    monkeypatch.setattr(settings,'upload_dir',tmp_path)
    reference=PublishedReferenceData(reference_year=2025,rank_full_mark=820,candidate_count=50440,
        candidate_count_confidence='rank_coordinate_only',rank_points=((820,1),(700,20000),(610,50440)))
    inputs=PredictionInput(total_score=520,class_rank=None,target_school=None,analysis_year=2027,
        total_full_mark=640,physical_score=60,score_includes_pe=True,analysis_date=date(2027,3,1))
    engine=BaselinePredictionEngine(reference)
    expected=engine.predict(inputs).model_dump(mode='json')
    artifact=capture_artifact(); context=replay_context(reference,inputs,engine,())
    monkeypatch.setattr(BaselinePredictionEngine,'predict',lambda *args:None)
    assert replay(artifact,context)==expected
    path=tmp_path/'model-artifacts'/f'{artifact}.json'
    path.write_text(path.read_text()+' ')
    import pytest
    with pytest.raises(ValueError,match='校验失败'):replay(artifact,context)


def test_backfill_correction_and_target_update_regenerate_without_overwriting(monkeypatch):
    from app.services.published_reference_data import PublishedReferenceDataService
    async def historical(self,*args,**kwargs):
        return PublishedReferenceData(reference_year=2025,rank_full_mark=820,candidate_count=50440,
            candidate_count_confidence='rank_coordinate_only',rank_points=((820,1),(700,20000),(610,50440)))
    monkeypatch.setattr(PublishedReferenceDataService,'load_historical_bundle',historical)
    h={'X-Demo-User':'continuity-'+uuid4().hex}
    profile={'student_name':'验收','junior_school':'示例初中','cohort_year':2027}
    with TestClient(app) as client:
        client.put('/api/v1/profile',headers=h,json=profile)
        new=client.post('/api/v1/exams',headers=h,json={'name':'二模','exam_date':'2027-04-01','total_score':520,'total_full_mark':640}).json()
        old_report=client.get('/api/v1/reports',headers=h).json()[0]
        html=client.get('/api/v1/reports/'+old_report['id']+'/html',headers=h).text
        backfill=client.post('/api/v1/exams',headers=h,json={'name':'一模','exam_date':'2027-03-01','total_score':480,'total_full_mark':640}).json()
        assert client.get('/api/v1/dashboard',headers=h).json()['latest_exam']['id']==new['id']
        reports=client.get('/api/v1/reports',headers=h).json()
        assert next(r for r in reports if r['exam_id']==new['id'])['id']!=old_report['id']
        old_snapshot=client.get('/api/v1/reports/'+old_report['id'],headers=h).json()
        assert old_snapshot['content']['is_latest_revision'] is False
        current_snapshot=client.get('/api/v1/reports/'+next(r for r in reports if r['exam_id']==new['id'])['id'],headers=h).json()
        assert current_snapshot['content']['is_latest_revision'] is True
        assert client.get('/api/v1/reports/'+old_report['id']+'/html',headers=h).text==html
        update={key:backfill[key] for key in ('name','exam_date','total_score','total_full_mark')};update['total_score']=490
        latest_report=next(r for r in reports if r['exam_id']==new['id'])['id']
        client.put('/api/v1/exams/'+backfill['id'],headers=h,json=update)
        assert next(r for r in client.get('/api/v1/reports',headers=h).json() if r['exam_id']==new['id'])['id']!=latest_report
        target_change=client.put('/api/v1/profile',headers=h,json={**profile,'target_school':'目标高中'})
        assert target_change.status_code==200
        assert client.get('/api/v1/dashboard',headers=h).json()['latest_exam']['analysis_status']=='completed'
        assert client.get('/api/v1/reports/'+old_report['id']+'/html',headers=h).text==html
        # Once the target is unchanged, saving it again must not queue analysis.
        ids=[r['id'] for r in client.get('/api/v1/reports',headers=h).json()]
        client.put('/api/v1/profile',headers=h,json={**profile,'target_school':'目标高中'})
        assert [r['id'] for r in client.get('/api/v1/reports',headers=h).json()]==ids


def test_shadow_comparison_readonly_and_independent_model_lifecycle(monkeypatch):
    monkeypatch.setattr(settings,'data_admin_key','shadow-qa')
    admin={'X-Data-Admin-Key':'shadow-qa'}
    with TestClient(app) as client:
        h={'X-Demo-User':'shadow-'+uuid4().hex}
        client.put('/api/v1/profile',headers=h,json={'student_name':'验收','junior_school':'示例初中','cohort_year':2027})
        client.post('/api/v1/exams',headers=h,json={'name':'一模','exam_date':'2027-03-01','total_score':520,'total_full_mark':640})
        runs=client.get('/api/v1/analysis/runs',headers=admin).json()
        assert runs[0]['artifact_available']
        models=client.get('/api/v1/analysis/models',headers=admin).json()
        source=next(m for m in models if m['analysis_type']=='current_level' and m['status']=='active')
        candidate=client.put('/api/v1/analysis/models/'+source['id'],headers=admin,json={'parameters':{'current_history_decay':.65}}).json()
        reports=client.get('/api/v1/reports',headers=h).json()
        compared=client.post('/api/v1/analysis/models/'+candidate['id']+'/shadow-compare',headers=admin,json={'analysis_run_id':runs[0]['id']})
        assert compared.status_code==200, compared.text
        assert compared.json()['persisted_forecast_matches']
        assert client.get('/api/v1/reports',headers=h).json()==reports
        assert client.get('/api/v1/analysis/models',headers=admin).json()==client.get('/api/v1/analysis/models',headers=admin).json()
        assert client.get('/api/v1/analysis/runs').status_code==403


def test_reading_missing_models_does_not_create_or_resurrect(monkeypatch,tmp_path):
    import asyncio
    from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
    from app.domain.models import Base
    from app.services.analysis_model_service import AnalysisModelService
    from fastapi import HTTPException
    async def scenario():
        engine=create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "models.db"}')
        async with engine.begin() as connection:await connection.run_sync(Base.metadata.create_all)
        factory=async_sessionmaker(engine,expire_on_commit=False)
        async with factory() as session:
            service=AnalysisModelService(session)
            assert await service.list_models()==[]
            import pytest
            with pytest.raises(HTTPException):await service.active_position_model('西安')
            assert await service.list_models()==[]
            await service.initialize_baselines();models=await service.repository.list_models()
            assert len(models)==7
            for model in models:model.status='inactive'
            await session.commit();await service.initialize_baselines()
            assert all(m.status=='inactive' for m in await service.repository.list_models())
        await engine.dispose()
    asyncio.run(scenario())
