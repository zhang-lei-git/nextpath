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
        assert set(scenario.school_tiers) == {'reach', 'match', 'safe'}
        flat=sum(scenario.school_tiers.values(),[]);assert len(flat)==len(set(flat))
        full=sum(scenario.school_candidates.values(),[])
        assert len(full)==len(set(full))<14
        assert all(scenario.school_candidates[tier][:len(names)]==names for tier,names in scenario.school_tiers.items())


def test_recommendation_levels_have_relevance_and_safety_limits():
    engine = BaselinePredictionEngine()
    student = (26000, 34000)
    axis = 50000
    assert engine._school_fit(student, (1000, 2000), axis) is None
    assert engine._school_fit((9000, 51000), (1000, 2000), axis) is None
    assert engine._school_fit(student, (27000, 28900), axis)[0] == 'reach'
    assert engine._school_fit(student, (27700, 29900), axis)[2] == '接近录取边缘'
    assert engine._school_fit(student, (28900, 31100), axis)[2] == '近期水平基本匹配'
    assert engine._school_fit(student, (30200, 31800), axis)[2] == '正常发挥有一定余量'
    first = engine._school_fit(student, (34500, 36700), axis)
    second = engine._school_fit(student, (36000, 38000), axis)
    assert first[0] == second[0] == 'safe' and first[1] < second[1]
    assert engine._school_fit(student, (46000, 47000), axis) is None


def test_published_junior_cohort_estimates_class_rank_and_refreshes_report(monkeypatch):
    from asyncio import run
    from app.core.database import SessionLocal
    from app.services.student_service import StudentService

    monkeypatch.setattr(settings, 'data_admin_key', 'junior-structure')
    admin = {'X-Data-Admin-Key':'junior-structure'}
    family = {'X-Demo-User':uuid4().hex}
    school = f'初中验收{uuid4().hex[:8]}'
    with TestClient(app) as client:
        client.put('/api/v1/profile', headers=family, json={'student_name':'验收','junior_school':school, 'class_type_standard':'平行'})
        exam = client.post('/api/v1/exams',headers=family,json={'name':'一模','exam_date':'2027-03-01',
            'total_score':500,'total_full_mark':640,'class_rank':25}).json()
        before = client.get('/api/v1/dashboard', headers=family).json()
        evidence = client.post('/api/v1/data/evidence',headers=admin,json={'title':'隔离年级结构证明'}).json()['id']
        value = {'cohort_year':2027,'campus':'本部','grade_size':500,'groups':[
            {'name':'普通班','standard':'平行','classes':8,'class_size_min':50,'class_size_max':50},
            {'name':'实验班','standard':'重点','classes':2,'class_size_min':50,'class_size_max':50,'ahead_share':[.65,.85]},
        ]}
        payload = {'fact_type':'school','field':'初中年级与班型结构','entity_name':school,'reference_year':2026,
                   'region':'西安','scope':{'campus':'本部'},'value':value,'evidence_ids':[evidence],'confidence':'verified'}
        assert client.post('/api/v1/data/facts',headers=admin,json={**payload,'value':{**value,'grade_size':999}}).status_code == 422
        fact = client.post('/api/v1/data/facts',headers=admin,json=payload).json()
        assert client.get('/api/v1/dashboard',headers=family).json()['report_id'] == before['report_id']
        assert client.post('/api/v1/data/facts/'+fact['id']+'/review',headers=admin,json={'decision':'approved'}).status_code == 200
        release = client.post('/api/v1/data/releases',headers=admin,json={'name':'隔离结构发布','reference_year':2026,
            'region':'西安','data_purpose':'school_directory','usable_for_prediction':False,'fact_ids':[fact['id']]})
        assert release.status_code == 201, release.text
        queued = client.get('/api/v1/dashboard',headers=family).json()
        assert queued['latest_exam']['analysis_status'] == 'pending'
        assert queued['report_id'] == before['report_id']

        async def process():
            async with SessionLocal() as session:
                await StudentService(session).process_exam(family['X-Demo-User'], exam['id'])
        run(process())
        after = client.get('/api/v1/dashboard',headers=family).json()
        assert after['report_id'] != before['report_id']
        assert '校内位置约第 216–320 / 500 名' in after['parent_analysis']['local_note']
        assert after['latest_exam']['grade_rank'] is None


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
        assert c.post('/api/v1/dashboard/refresh',headers=other,params={'exam_id':b['id']}).status_code==404
        refresh_old=c.post('/api/v1/dashboard/refresh',headers=h,params={'exam_id':a['id']})
        assert refresh_old.status_code==200 and refresh_old.json()['exam_id']==a['id']
        assert c.post('/api/v1/dashboard/refresh',headers=h).status_code==200
        assert c.get('/api/v1/reports/'+result['report_id']+'/html',headers=h).text==old


def test_report_uses_rank_stability_and_sustained_subject_decline(monkeypatch):
    async def historical(*args, **kwargs):
        return reference()

    monkeypatch.setattr(PublishedReferenceDataService, 'load_historical_bundle', historical)
    headers = {'X-Demo-User': uuid4().hex}
    with TestClient(app) as client:
        client.put('/api/v1/profile', headers=headers, json={'student_name':'验收', 'junior_school':'隔离初中'})
        for month, total, math_score in ((3, 530, 104), (4, 518, 94), (5, 505, 84)):
            response = client.post('/api/v1/exams', headers=headers, json={
                'name':f'{month}月模考', 'exam_date':f'2027-0{month}-01', 'total_score':total,
                'total_full_mark':640, 'grade_rank':400, 'grade_size':900,
                'participant_scope':'年级', 'scores':{'math':math_score},
            })
            assert response.status_code == 201
        dashboard = client.get('/api/v1/dashboard', headers=headers).json()
        assert '年级相对位置变化较小' in dashboard['change_summary']['summary']
        assert any('年级排名接近' in line for line in dashboard['forecast']['reasonable_projection']['parent_reasons'])
        analysis = dashboard['parent_analysis']
        assert [row['total_score'] for row in analysis['history']] == [530, 518, 505]
        assert analysis['subjects'][0]['trend'] == '连续回落'
        assert analysis['actions'][0]['title'] == '这周和数学老师核实变化'


def test_failed_recalculation_preserves_last_successful_report(monkeypatch):
    from app.services.student_service import StudentService

    headers = {'X-Demo-User': uuid4().hex}
    with TestClient(app) as client:
        client.put('/api/v1/profile', headers=headers, json={'student_name':'验收', 'junior_school':'隔离初中'})
        client.post('/api/v1/exams', headers=headers, json={'name':'一模','exam_date':'2027-03-01','total_score':530,'total_full_mark':640})
        before = client.get('/api/v1/dashboard', headers=headers).json()
        assert before['report_id'] and before['parent_analysis']

        async def fail(*args, **kwargs):
            raise RuntimeError('隔离回归')

        monkeypatch.setattr(StudentService, '_analyze_exam', fail)
        assert client.post('/api/v1/dashboard/refresh', headers=headers).status_code == 200
        after = client.get('/api/v1/dashboard', headers=headers).json()
        assert after['latest_exam']['analysis_status'] == 'failed'
        assert after['report_id'] == before['report_id']
        assert after['parent_analysis'] == before['parent_analysis']


def test_validated_model_queues_current_reports_once(monkeypatch):
    from app.core.database import SessionLocal
    from app.services.student_service import StudentService
    import asyncio

    monkeypatch.setattr(settings, 'data_admin_key', 'isolated-report-refresh')
    admin = {'X-Data-Admin-Key': 'isolated-report-refresh'}
    family = {'X-Demo-User': uuid4().hex}
    with TestClient(app) as client:
        client.put('/api/v1/profile', headers=family, json={'student_name':'验收', 'junior_school':'隔离初中'})
        client.post('/api/v1/exams', headers=family, json={'name':'一模','exam_date':'2027-03-01','total_score':530,'total_full_mark':640})
        before = client.get('/api/v1/dashboard', headers=family).json()
        models = client.get('/api/v1/analysis/models', headers=admin).json()
        model = next(row for row in models if row['analysis_type'] == 'school_boundary' and row['status'] == 'active')
        candidate = client.put('/api/v1/analysis/models/' + model['id'], headers=admin, json={'parameters':{'year_decay':.71}}).json()
        url = '/api/v1/analysis/models/' + candidate['id']
        assert client.post(url + '/validations', headers=admin, json={
            'validation_year':2026,'sample_size':2,'passed':True,'evaluation_kind':'contract_regression','notes':'隔离流程验证',
        }).status_code == 201
        assert client.post(url + '/activate', headers=admin).status_code == 200
        queued = client.get('/api/v1/dashboard', headers=family).json()
        assert queued['latest_exam']['analysis_status'] == 'pending'
        assert queued['report_id'] == before['report_id']
        async def process():
            async with SessionLocal() as session:
                await StudentService(session).process_exam(family['X-Demo-User'], queued['latest_exam']['id'])

        asyncio.run(process())
        current = client.get('/api/v1/dashboard', headers=family).json()
        assert current['report_id'] != before['report_id']
        assert not current['report_update']  # Both runs are missing an applicable position curve.
        assert len(client.get('/api/v1/reports', headers=family).json()) == 1
        assert client.post(url + '/activate', headers=admin).status_code == 200
        assert client.get('/api/v1/dashboard', headers=family).json()['latest_exam']['analysis_status'] == 'completed'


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
