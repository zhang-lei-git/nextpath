from uuid import uuid4
from fastapi.testclient import TestClient
from app.core.config import settings
from app.main import app
from app.services.annual_distribution import AnnualDistributionModel
from app.services.school_boundary import SchoolAdmissionObservation, SchoolBoundaryModel


def test_score_only_sample_can_be_frozen_but_not_counted_as_rank(monkeypatch):
    monkeypatch.setattr(settings,'data_admin_key','p2-test')
    h={'X-Data-Admin-Key':'p2-test'}
    region='p2-'+uuid4().hex
    with TestClient(app) as c:
        evidence=c.post('/api/v1/data/evidence',headers=h,json={'title':'隔离分数证据'}).json()['id']
        sample=c.post('/api/v1/analysis/calibration-samples',headers=h,json={'region':region,'junior_school':'测试初中','assessment_stage':'一模','cohort_year':2026,'mock_total_score':500,'mock_full_mark':640,'final_total_score':520,'final_full_mark':640,'anonymous_group':'sample-one','evidence_ids':[evidence],'source_note':'隔离测试'})
        assert sample.status_code==201,sample.text
        row=sample.json();assert row['grade_rank'] is None and row['final_city_rank'] is None
        assert c.post('/api/v1/analysis/calibration-samples/'+row['id']+'/review',headers=h,json={'decision':'approved','note':'核验测试'}).status_code==200
        dataset=c.post('/api/v1/analysis/calibration-datasets',headers=h,json={'name':'分数数据集','region':region,'sample_ids':[row['id']],'note':'隔离测试'})
        assert dataset.status_code==201,dataset.text
        assert dataset.json()['score_sample_count']==1 and dataset.json()['rank_sample_count']==0


def test_source_and_task_lifecycle_preserves_history(monkeypatch):
    monkeypatch.setattr(settings,'data_admin_key','p2-source')
    h={'X-Data-Admin-Key':'p2-source'}
    from app.services.data_service import DataService
    monkeypatch.setattr(DataService,'_validate_collect_url',lambda *args:None)
    with TestClient(app) as c:
        source=c.post('/api/v1/data/sources',headers=h,json={'name':'隔离来源','source_type':'manual'}).json()
        identity=source['id']
        job=c.post('/api/v1/data/collection-jobs',headers=h,json={'name':'隔离任务','source_id':identity,'target_url':'https://example.com','is_active':True}).json()
        assert c.delete('/api/v1/data/sources/'+identity,headers=h).status_code==409
        refs=c.get('/api/v1/data/sources/'+identity+'/references',headers=h).json();assert refs['jobs']==1
        response=c.patch('/api/v1/data/sources/'+identity,headers=h,json={'name':'修订名称','source_type':'manual','is_active':False})
        assert response.status_code==200 and not response.json()['is_active']
        assert c.patch('/api/v1/data/collection-jobs/'+job['id'],headers=h,json={'is_active':True}).status_code==409
        assert c.delete('/api/v1/data/collection-jobs/'+job['id'],headers=h).json()['deleted']
        assert c.delete('/api/v1/data/sources/'+identity,headers=h).json()['deleted']


def test_target_plan_changes_boundary_and_invalid_denominator_is_rejected():
    model=SchoolBoundaryModel({'legacy_historical_plan_adjustment':False})
    base=SchoolAdmissionObservation('测试校',2026,10000,50000,plan=100,previous_year_plan=80)
    expanded=SchoolAdmissionObservation('测试校',2026,10000,50000,plan=100,previous_year_plan=80,target_plan=120,target_plan_base=100)
    assert sum(model.estimate('测试校',(expanded,),50000).rank_range)>sum(model.estimate('测试校',(base,),50000).rank_range)
    curve=AnnualDistributionModel().project(region='西安',target_year=2027,reference_year=2026,historical_points=((630,1),(500,55000)),historical_full_mark=640,historical_candidate_count=50000,target_full_mark=640)
    assert curve is None


def test_target_year_published_plan_consumption_and_future_result_exclusion(monkeypatch):
    import asyncio
    from app.core.database import SessionLocal
    from app.services.published_reference_data import PublishedReferenceDataService
    monkeypatch.setattr(settings,'data_admin_key','p2-plan')
    h={'X-Data-Admin-Key':'p2-plan'}
    region='plan-'+uuid4().hex
    with TestClient(app) as c:
        evidence=c.post('/api/v1/data/evidence',headers=h,json={'title':'隔离官方计划'}).json()['id']
        scope={'school_code':'QA01','campus':'本部','admission_type':'统招','batch':'第一批次'}
        def publish(year,items):
            ids=[]
            for field,value,fields in items:
                f=c.post('/api/v1/data/facts',headers=h,json={'fact_type':'admission','entity_name':'测试校','region':region,'reference_year':year,'field':field,'value':value,'scope':fields,'confidence':'official','evidence_ids':[evidence]}).json()
                assert c.post('/api/v1/data/facts/'+f['id']+'/review',headers=h,json={'decision':'approved','note':'隔离测试'}).status_code==200
                ids.append(f['id'])
            r=c.post('/api/v1/data/releases',headers=h,json={'name':str(year),'reference_year':year,'region':region,'fact_ids':ids});assert r.status_code==201,r.text
        publish(2026,[('一分一段参考点',{'points':[[630,100],[500,30000]],'max_score':640,'candidate_count':50000},{}),('录取参考线',{'score':600,'rank':10000,'rank_kind':'verified_actual'},scope),('招生计划',{'plan':100},scope)])
        publish(2027,[('招生计划',{'plan':120},scope),('录取参考线',{'score':620,'rank':1,'rank_kind':'verified_actual'},scope)])
        async def load():
            async with SessionLocal() as session:
                return await PublishedReferenceDataService(session).load_historical_bundle(region,2027)
        result=asyncio.run(load());assert len(result.school_references)==1
        school=result.school_references[0];assert school.reference_year==2026 and school.rank==10000 and school.target_plan==120 and school.target_plan_base==100


def test_school_detail_and_prediction_share_the_published_rank_fact(monkeypatch):
    import asyncio
    from app.core.database import SessionLocal
    from app.services.published_reference_data import PublishedReferenceDataService

    monkeypatch.setattr(settings, 'data_admin_key', 'rank-fact-test')
    headers = {'X-Data-Admin-Key': 'rank-fact-test'}
    region = 'rank-fact-' + uuid4().hex
    scope = dict(admission_unit=region, school_code='QA01', campus='本部',
                 admission_type='统招', batch='第二批次', canonical_admission=True)
    with TestClient(app) as client:
        evidence = client.post('/api/v1/data/evidence', headers=headers, json={'title': '隔离位次原件'}).json()['id']

        def fact(field, value, fields, kind='admission', name='测试校'):
            response = client.post('/api/v1/data/facts', headers=headers, json=dict(
                fact_type=kind, entity_name=name, region=region, reference_year=2026,
                field=field, value=value, scope=fields, evidence_ids=[evidence]))
            assert response.status_code == 201, response.text
            identity = response.json()['id']
            response = client.post(f'/api/v1/data/facts/{identity}/review', headers=headers,
                                   json={'decision': 'approved', 'note': '隔离测试'})
            assert response.status_code == 200, response.text
            return identity

        def publish(ids, **kwargs):
            return client.post('/api/v1/data/releases', headers=headers, json=dict(
                name='隔离发布', reference_year=2026, region=region, fact_ids=ids, **kwargs))

        curve_value = dict(points=[[600, 1000], [500, 11000]], max_score=640, candidate_count=12000)
        curve = fact('一分一段参考点', curve_value, {'admission_unit': region}, name=region)
        old = fact('录取参考线', {'score': 516}, {'school_code': 'QA01', 'campus': '本部', 'admission_type': '统招参考'}, kind='school')
        assert publish([old], data_purpose='school_directory', usable_for_prediction=False).status_code == 201
        values = dict(score=550, full_mark=640, rank=6000, rank_kind='curve_derived', rank_curve_fact_id=curve)
        record = fact('录取参考线', values, scope)
        rejected = fact('录取参考线', {**values, 'rank': 6001}, scope)
        assert publish([curve, rejected]).status_code == 422
        assert publish([curve, record, rejected]).status_code == 422
        response = publish([curve, record])
        assert response.status_code == 201, response.text
        release_id = response.json()['id']
        new_curve = fact('一分一段参考点', {**curve_value, 'points': [[600, 1000], [500, 9000]]},
                         {'admission_unit': region}, name=region)
        assert publish([new_curve], base_release_id=release_id).status_code == 422

        async def read():
            async with SessionLocal() as session:
                return await PublishedReferenceDataService(session).load_historical_bundle(region, 2027)

        references = asyncio.run(read()).school_references
        assert [(r.fact_id, r.rank, r.rank_kind) for r in references] == [(record, 6000, 'curve_derived')]
        response = client.get('/api/v1/data/consumer/schools/测试校', params={'region': region, 'reference_year': 2027})
        assert response.status_code == 200, response.text
        facts = response.json()['facts']
        assert [(f['id'], f['value']['rank']) for f in facts] == [(record, 6000)]
        assert facts[0]['scope']['canonical_admission'] is True


def test_admin_account_update_cannot_disable_current_admin(tmp_path,monkeypatch):
    import os
    from admin_portal.main import app as admin_app
    monkeypatch.setenv('NEXT_PATH_ADMIN_DATA_DIR',str(tmp_path))
    monkeypatch.setenv('NEXT_PATH_ADMIN_USERNAME','admin_qa')
    monkeypatch.setenv('NEXT_PATH_ADMIN_PASSWORD','test-password-1')
    monkeypatch.setenv('NEXT_PATH_ADMIN_SESSION_SECRET','test-session-secret')
    with TestClient(admin_app) as c:
        assert c.post('/api/auth/login',json={'username':'admin_qa','password':'test-password-1'}).status_code==200
        admin=c.get('/api/users').json()[0]
        assert c.patch('/api/users/'+str(admin['id']),json={'role':'viewer','is_active':False}).status_code==409
        user=c.post('/api/users',json={'username':'viewer_qa','password':'test-password-2','role':'viewer'}).json()
        assert c.patch('/api/users/'+str(user['id']),json={'role':'collector','is_active':False}).status_code==200
    with TestClient(admin_app) as c:
        assert c.post('/api/auth/login',json={'username':'viewer_qa','password':'test-password-2'}).status_code==401


def test_task_with_run_is_archived_and_history_remains(monkeypatch):
    import asyncio
    from app.core.database import SessionLocal
    from app.domain.models import CollectionRun
    from app.services.data_service import DataService
    monkeypatch.setattr(settings,'data_admin_key','p2-archive')
    monkeypatch.setattr(DataService,'_validate_collect_url',lambda *args:None)
    h={'X-Data-Admin-Key':'p2-archive'}
    with TestClient(app) as c:
        job=c.post('/api/v1/data/collection-jobs',headers=h,json={'name':'隔离归档','target_url':'https://example.com'}).json()
        async def create_history():
            async with SessionLocal() as s:
                run=CollectionRun(job_id=job['id'],status='failed',trigger_type='manual',idempotency_key=uuid4().hex)
                s.add(run);await s.commit();return run.id
        identity=asyncio.run(create_history())
        result=c.delete('/api/v1/data/collection-jobs/'+job['id'],headers=h).json()
        assert result=={'deleted':False,'archived':True,'runs':1}
        assert c.get('/api/v1/data/collection-runs/'+identity,headers=h).status_code==200
        assert c.post('/api/v1/data/collection-jobs/'+job['id']+'/run',headers=h).status_code==409
