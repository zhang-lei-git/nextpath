from datetime import date
from uuid import uuid4
from fastapi.testclient import TestClient
from app.main import app
from app.core.config import settings
from app.services.prediction import BaselinePredictionEngine, PredictionInput
from app.services.published_reference_data import PublishedReferenceData


def family(client):
    headers = {'X-Demo-User': 'phase-one-' + uuid4().hex}
    assert client.put('/api/v1/profile', headers=headers, json={
        'student_name': '验收孩子', 'junior_school': '验收初中', 'cohort_year': 2027}).status_code == 200
    return headers


def test_partial_subjects_retry_and_immutable_report():
    with TestClient(app) as client:
        headers = family(client)
        body = dict(name='一模', exam_date='2027-03-10', total_score=520, total_full_mark=640,
                    scores={'math': 100}, submission_key=uuid4().hex)
        first = client.post('/api/v1/exams', headers=headers, json=body)
        assert first.status_code == 201, first.text
        assert first.json()['total_score'] == 520
        exam_id = first.json()['id']
        duplicate = client.post('/api/v1/exams', headers=headers, json=body)
        assert duplicate.json()['id'] == exam_id
        assert len(client.get('/api/v1/exams', headers=headers).json()) == 1
        reports = client.get('/api/v1/reports', headers=headers).json()
        old_id = next(r['id'] for r in reports if r['report_type'] == 'exam')
        old_html = client.get(f'/api/v1/reports/{old_id}/html', headers=headers).text
        updated = client.put(f'/api/v1/exams/{exam_id}', headers=headers, json={**body, 'total_score': 530})
        assert updated.status_code == 200
        assert updated.json()['revision'] == 2
        assert client.get(f'/api/v1/reports/{old_id}/html', headers=headers).text == old_html
        latest = next(r for r in client.get('/api/v1/reports', headers=headers).json() if r['report_type'] == 'exam')
        assert latest['id'] != old_id
        detail = client.get(f"/api/v1/reports/{latest['id']}", headers=headers).json()
        assert detail['content']['revisions'][-1]['id'] == old_id


def test_analysis_failure_preserves_score_and_can_retry(monkeypatch):
    from app.services.student_service import StudentService
    original = StudentService._analyze_exam
    async def fail(*args, **kwargs):
        raise RuntimeError('injected failure')
    with TestClient(app) as client:
        headers = family(client)
        monkeypatch.setattr(StudentService, '_analyze_exam', fail)
        created = client.post('/api/v1/exams', headers=headers, json=dict(name='月考', exam_date='2026-11-10', total_score=510))
        assert created.status_code == 201
        exam_id = created.json()['id']
        assert client.get(f'/api/v1/exams/{exam_id}', headers=headers).json()['analysis_status'] == 'failed'
        monkeypatch.setattr(StudentService, '_analyze_exam', original)
        assert client.post(f'/api/v1/exams/{exam_id}/retry', headers=headers).status_code == 200
        assert client.get(f'/api/v1/exams/{exam_id}', headers=headers).json()['analysis_status'] == 'completed'
        assert len(client.get('/api/v1/exams', headers=headers).json()) == 1


def test_scenarios_follow_nonlinear_curve_and_current_keeps_latest():
    reference = PublishedReferenceData(reference_year=2026, candidate_count=50000, rank_full_mark=640,
        rank_points=((640,1), (600,1000), (550,15000), (500,40000), (450,50000)))
    engine = BaselinePredictionEngine(reference)
    args = dict(total_score=550, total_full_mark=640, score_includes_pe=True, class_rank=None,
                target_school=None, analysis_year=2027, analysis_date=date(2027,3,1))
    single = engine.predict(PredictionInput(**args))
    history = engine.predict(PredictionInput(**args, score_history=((500,640,2027,60,True),(550,640,2027,60,True))))
    assert single.current_snapshot.current_percentile == history.current_snapshot.current_percentile
    assert single.reasonable_projection.total_range != history.reasonable_projection.total_range
    curve = engine._annual_curve(PredictionInput(**args))
    assert len(single.exam_outcomes) == 3
    for scenario in single.exam_outcomes:
        mapped = sorted(curve.estimate(score).rank for score in scenario.total_range)
        assert list(scenario.estimated_rank_range) == mapped
        assert scenario.clarity == '初步估算'


def test_preexam_projection_accepts_historical_denominator_estimate():
    reference = PublishedReferenceData(reference_year=2025, candidate_count=58000,
        candidate_count_range=(50440, 75850), candidate_count_confidence='lower_bound_estimate',
        rank_full_mark=820, rank_points=((820, 1), (700, 15000), (610, 50440)))
    forecast = BaselinePredictionEngine(reference).predict(PredictionInput(
        total_score=500, total_full_mark=640, score_includes_pe=True, class_rank=None,
        target_school=None, analysis_year=2027))
    assert forecast.current_snapshot is not None
    assert forecast.prediction_level in {'basic', 'complete'}
    assert '考生人数和招生计划发布后，会用于更新预估' in forecast.basis[0]


def test_model_candidate_requires_validation_and_activation_is_independent(monkeypatch):
    monkeypatch.setattr(settings, 'data_admin_key', 'phase-model-test')
    headers = {'X-Data-Admin-Key': 'phase-model-test'}
    with TestClient(app) as client:
        models = client.get('/api/v1/analysis/models', headers=headers).json()
        original = next(m for m in models if m['analysis_type'] == 'school_boundary' and m['status'] == 'active')
        others = {m['id'] for m in models if m['status'] == 'active' and m['analysis_type'] != 'school_boundary'}
        candidate = client.put(f"/api/v1/analysis/models/{original['id']}", headers=headers,
            json={'parameters': {'year_decay': .74}}).json()
        assert candidate['status'] == 'candidate'
        path = f"/api/v1/analysis/models/{candidate['id']}"
        assert client.post(path + '/activate', headers=headers).status_code == 422
        assert client.post(path + '/validations', headers=headers, json={
            'validation_year': 2026, 'sample_size': 2, 'passed':True, 'evaluation_kind':'contract_regression', 'notes': '隔离测试生命周期，非模型质量证明'}).status_code == 201
        assert client.post(path + '/activate', headers=headers).status_code == 200
        after = client.get('/api/v1/analysis/models', headers=headers).json()
        assert others <= {m['id'] for m in after if m['status'] == 'active'}
        # restore the baseline without changing other model types
        assert client.post(f"/api/v1/analysis/models/{original['id']}/validations", headers=headers,
            json={'validation_year':2026,'sample_size':2,'passed':True,'evaluation_kind':'contract_regression','notes':'生命周期回滚测试'}).status_code == 201
        assert client.post(f"/api/v1/analysis/models/{original['id']}/activate", headers=headers).status_code == 200
        assert client.get('/api/v1/data/usage-summary').status_code == 403
        assert client.get('/api/v1/data/usage-summary', headers=headers).status_code == 200


def test_scanned_pdf_runs_ocr_and_duplicate_upload_is_reused(monkeypatch):
    from io import BytesIO
    from PIL import Image
    from types import SimpleNamespace
    from app.services import ocr_service
    image = Image.new('RGB',(200,100),'white')
    pdf = BytesIO(); image.save(pdf, format='PDF')
    calls = []
    def recognize(content):
        calls.append(len(content))
        return SimpleNamespace(text='2026年录取\n验收中学：510分',provider='aliyun-general')
    monkeypatch.setattr(ocr_service,'recognize_image',recognize)
    monkeypatch.setattr(settings,'data_admin_key','pdf-test')
    with TestClient(app) as client:
        args = dict(headers={'X-Data-Admin-Key':'pdf-test'},data={'title':'扫描验收'},files={'file':('scan.pdf',pdf.getvalue(),'application/pdf')})
        first=client.post('/api/v1/data/ingestions/documents',**args)
        assert first.status_code == 201,first.text
        assert '验收中学' in first.json()['extraction_text']
        second=client.post('/api/v1/data/ingestions/documents',**args)
        assert second.json()['id'] == first.json()['id']
        assert len(calls)==1


def test_corrected_data_release_preserves_base_and_restore(monkeypatch):
    monkeypatch.setattr(settings,'data_admin_key','release-qa')
    h={'X-Data-Admin-Key':'release-qa'}
    region='发布验收-'+uuid4().hex
    with TestClient(app) as client:
        def fact(name, score):
            item=client.post('/api/v1/data/facts',headers=h,json=dict(fact_type='admission',entity_name=name,field='录取参考线',
                region=region,reference_year=2025,value={'score':score})).json()
            assert client.post(f"/api/v1/data/facts/{item['id']}/review",headers=h,json={'decision':'approved'}).status_code==200
            return item['id']
        a,b=fact('甲高中',600),fact('乙高中',580)
        body=dict(name='基线',region=region,reference_year=2025,fact_ids=[a,b])
        base=client.post('/api/v1/data/releases',headers=h,json=body).json()
        a2=fact('甲高中',610)
        successor=client.post('/api/v1/data/releases',headers=h,json={**body,'name':'修正','fact_ids':[a2],'base_release_id':base['id']})
        assert successor.status_code==201,successor.text
        rows=client.get('/api/v1/data/consumer/admissions',params={'region':region,'reference_year':2025}).json()['facts']
        assert {r['id'] for r in rows}=={a2,b}
        assert client.post(f"/api/v1/data/releases/{base['id']}/restore",headers=h).status_code==200
        rows=client.get('/api/v1/data/consumer/admissions',params={'region':region,'reference_year':2025}).json()['facts']
        assert {r['id'] for r in rows}=={a,b}
