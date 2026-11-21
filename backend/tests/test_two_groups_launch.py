from uuid import uuid4
from datetime import date
from dataclasses import replace
from fastapi.testclient import TestClient
from app.main import app
from app.core.config import settings
from app.services.ocr_service import parse_score_text
from app.services.published_reference_data import PublishedReferenceData,PublishedSchoolReference,PublishedReferenceDataService
from app.services.prediction import BaselinePredictionEngine,PredictionInput
from app.services.position_engine import CalibrationPoint


def reference():
    return PublishedReferenceData(reference_year=2025,rank_full_mark=640,candidate_count=60000,
        rank_points=((640,1),(600,3000),(550,15000),(500,30000),(400,55000),(350,60000)),
        school_references=tuple(PublishedSchoolReference('验收高中'+str(i),600-i*15,'隔离证据',2025,3000+i*3500,60000) for i in range(14)))


def test_pe_explicit_and_unknown():
    for text,mode,total in [('总分571 含体育 体育60',True,571),('总分511 不含体育 体育60',False,511),('总分571 体育60',None,571),('总分559 已含体育 体育48',True,559)]:
        value=parse_score_text(text)
        assert value['score_includes_pe'] is mode and value['total_score']==total
        assert value['pe_confirmation_required'] is (mode is None)


def test_two_groups_three_tiers_and_stable_rank_despite_score_gain():
    points=(CalibrationPoint(100,1000,10000,60000),CalibrationPoint(900,1000,50000,60000))
    engine=BaselinePredictionEngine(reference(),position_parameters={'rank_channel_min_samples':2},calibration_points=points)
    args=PredictionInput(total_score=520,total_full_mark=640,score_includes_pe=True,class_rank=None,target_school=None,
        junior_school='验收初中',grade_rank=500,grade_size=1000,class_type_standard='平行',analysis_year=2027,
        analysis_date=date(2027,3,1),rank_history=((500,1000),(500,1000)),score_history=((500,640,2027,60,True),(520,640,2027,60,True)))
    first=engine.predict(args);second=engine.predict(replace(args,total_score=540,score_history=((520,640,2027,60,True),(540,640,2027,60,True))))
    assert first.reasonable_projection.estimated_rank_range==second.reasonable_projection.estimated_rank_range
    for scenario in (second.current_snapshot,second.reasonable_projection):
        assert all(scenario.school_tiers.values())
        flat=sum(scenario.school_tiers.values(),[]);assert len(flat)==len(set(flat))


def test_special_comparison_result_snapshot_refresh_and_family_access(monkeypatch):
    async def historical(*args,**kwargs):return reference()
    monkeypatch.setattr(PublishedReferenceDataService,'load_historical_bundle',historical)
    h={'X-Demo-User':uuid4().hex};other={'X-Demo-User':uuid4().hex}
    with TestClient(app) as c:
        c.put('/api/v1/profile',headers=h,json={'student_name':'验收','junior_school':'隔离初中','cohort_year':2027})
        a=c.post('/api/v1/exams',headers=h,json={'name':'一模','exam_date':'2027-03-01','total_score':490,'total_full_mark':640}).json()
        c.post('/api/v1/exams',headers=h,json={'name':'专项','exam_date':'2027-03-15','total_score':270,'total_full_mark':400,'comparison_mode':'special'})
        b=c.post('/api/v1/exams',headers=h,json={'name':'二模','exam_date':'2027-04-01','total_score':500,'total_full_mark':640}).json()
        result=c.get('/api/v1/dashboard',headers=h).json()
        assert result['change_summary']['previous_exam_name']=='一模' and result['change_summary']['total_delta']==10
        assert result['analysis_run_id'] and result['report_id']
        detail=c.get('/api/v1/reports/'+result['report_id'],headers=h).json()
        assert len(detail['content']['outcomes'])==2
        old=c.get('/api/v1/reports/'+result['report_id']+'/html',headers=h).text
        run=result['analysis_run_id']
        assert c.get('/api/v1/dashboard',headers=h).json()['analysis_run_id']==run
        assert c.get('/api/v1/dashboard',headers=h,params={'exam_id':a['id']}).json()['latest_exam']['id']==a['id']
        assert c.get('/api/v1/dashboard',headers=other,params={'exam_id':b['id']}).status_code==404
        assert c.post('/api/v1/dashboard/refresh',headers=h).status_code==200
        assert c.get('/api/v1/reports/'+result['report_id']+'/html',headers=h).text==old


def test_dataset_freeze_activation_and_invalid_sample_block(monkeypatch):
    monkeypatch.setattr(settings,'data_admin_key','sample-qa');h={'X-Data-Admin-Key':'sample-qa'}
    with TestClient(app) as c:
        region='样本隔离'+uuid4().hex
        e=c.post('/api/v1/data/evidence',headers=h,json={'title':'人工样本原始依据','excerpt':'同学生前后记录'}).json()['id']
        sample={'region':region,'junior_school':'隔离初中','assessment_stage':'一模','cohort_year':2025,
            'class_type_standard':'平行','grade_rank':100,'grade_size':1000,'final_city_rank':15000,'final_candidate_count':60000,
            'mock_total_score':500,'mock_full_mark':640,'final_total_score':530,'final_full_mark':640,
            'anonymous_group':'qa-1','evidence_ids':[e],'source_note':'独立匿名样本核对'}
        a=c.post('/api/v1/analysis/calibration-samples',headers=h,json=sample).json()['id']
        body={'name':'隔离数据集','region':region,'sample_ids':[a],'note':'冻结核验样本'}
        assert c.post('/api/v1/analysis/calibration-datasets',headers=h,json=body).status_code==422
        c.post(f'/api/v1/analysis/calibration-samples/{a}/review',headers=h,json={'decision':'approved','note':'原件核对'})
        data=c.post('/api/v1/analysis/calibration-datasets',headers=h,json=body)
        assert data.status_code==201,data.text
        assert data.json()['sample_count']==1
        assert c.post('/api/v1/analysis/calibration-datasets/'+data.json()['id']+'/activate',headers=h,json={'note':'适用地区确认'}).json()['status']=='active'
        bad=c.post('/api/v1/analysis/calibration-samples',headers=h,json={**sample,'final_city_rank':70000})
        assert bad.status_code==422


def test_paired_score_calibration_requires_comparable_marks():
    from app.services.forecast_calibration import score_profile
    rows=[{'mock_total_score':500+i,'final_total_score':530+i,'mock_full_mark':640,'final_full_mark':640} for i in range(16)]
    assert score_profile(rows)['score_gain']==30
    assert score_profile([{**row,'final_full_mark':820} for row in rows]) is None
    assert score_profile(rows[:2]) is None


def test_active_frozen_dataset_filters_year_before_sample_threshold(tmp_path):
    import asyncio
    from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
    from app.domain.models import Base,CalibrationDataset
    from app.services.analysis_model_service import AnalysisModelService
    async def scenario():
        engine=create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "sample.db"}')
        async with engine.begin() as connection:await connection.run_sync(Base.metadata.create_all)
        factory=async_sessionmaker(engine,expire_on_commit=False)
        async with factory() as session:
            rows=[{'id':str(i),'cohort_year':2025 if i<2 else 2027,'junior_school':'甲','class_type_standard':'平行','assessment_stage':'一模'} for i in range(4)]
            session.add(CalibrationDataset(name='冻结',region='西安',status='active',content_hash='f'*64,samples=rows,created_by='qa',note='合成'))
            await session.commit()
            samples,level=await AnalysisModelService(session).calibration_samples_for_prediction(region='西安',junior_school='甲',class_type_standard='平行',assessment_stage='一模',minimum_samples=3,target_year=2027)
            assert level=='insufficient_prior' and len(samples)==2
        await engine.dispose()
    asyncio.run(scenario())


def test_released_sample_dataset_is_consumed_and_replay_is_reproducible(monkeypatch):
    async def historical(*args,**kwargs):return reference()
    monkeypatch.setattr(PublishedReferenceDataService,'load_historical_bundle',historical)
    monkeypatch.setattr(settings,'data_admin_key','paired-integration');admin={'X-Data-Admin-Key':'paired-integration'}
    family={'X-Demo-User':uuid4().hex}
    with TestClient(app) as c:
        e=c.post('/api/v1/data/evidence',headers=admin,json={'title':'集成验证匿名配对'}).json()['id']
        ids=[]
        for i in range(15):
            row=c.post('/api/v1/analysis/calibration-samples',headers=admin,json={
                'region':'西安','junior_school':'集成验收初中','class_type_standard':'平行','school_level':'合成层级',
                'anonymous_group':'independent-'+str(i),'assessment_stage':'一模','cohort_year':2025,
                'grade_rank':400+i*10,'grade_size':1000,'final_city_rank':20000+i*500,'final_candidate_count':60000,
                'mock_total_score':500+i,'mock_full_mark':640,'final_total_score':530+i,'final_full_mark':640,
                'evidence_ids':[e],'source_note':'合成独立个体，只用于隔离回归'})
            assert row.status_code==201,row.text
            identity=row.json()['id'];ids.append(identity)
            assert c.post('/api/v1/analysis/calibration-samples/'+identity+'/review',headers=admin,json={'decision':'approved','note':'合成验证'}).status_code==200
        dataset=c.post('/api/v1/analysis/calibration-datasets',headers=admin,json={'name':'集成验证','region':'西安','sample_ids':ids,'note':'合成固定数据集'})
        assert dataset.status_code==201,dataset.text
        assert c.post('/api/v1/analysis/calibration-datasets/'+dataset.json()['id']+'/activate',headers=admin,json={'note':'隔离集成验证'}).status_code==200
        c.put('/api/v1/profile',headers=family,json={'student_name':'测试','junior_school':'集成验收初中','cohort_year':2027,'class_type_standard':'平行'})
        c.post('/api/v1/exams',headers=family,json={'name':'一模','exam_date':'2027-03-01','total_score':510,'total_full_mark':640,'grade_rank':500,'grade_size':1000})
        dashboard=c.get('/api/v1/dashboard',headers=family).json()
        assert dashboard['forecast']['position_channels']['score_forecast']['calibration']['score_gain']==30
        score_model=next(m for m in c.get('/api/v1/analysis/models',headers=admin).json() if m['analysis_type']=='score_forecast' and m['status']=='active')
        replay=c.post('/api/v1/analysis/models/'+score_model['id']+'/shadow-compare',headers=admin,json={'analysis_run_id':dashboard['analysis_run_id']})
        assert replay.status_code==200,replay.text
        assert replay.json()['persisted_forecast_matches']
