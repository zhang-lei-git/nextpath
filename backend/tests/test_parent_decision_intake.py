from uuid import uuid4

from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.services.prediction import BaselinePredictionEngine
from app.services.published_reference_data import PublishedReferenceData, PublishedSchoolReference


def test_current_level_keeps_uncertainty_instead_of_claiming_exact_rank():
    from app.services.prediction import PredictionInput
    from datetime import date
    data = PublishedReferenceData(reference_year=2025, rank_full_mark=820, candidate_count=50000,
        rank_points=((820,1),(700,15000),(610,50000)))
    forecast = BaselinePredictionEngine(data).predict(PredictionInput(
        total_score=529.5,total_full_mark=640,class_rank=None,target_school=None,analysis_year=2026,analysis_date=date(2026,3,20)))
    current=forecast.current_snapshot.estimated_rank_range
    assert current[0] < current[1]
    projected=forecast.reasonable_projection.estimated_rank_range
    assert projected[1]-projected[0] >= 7000


def test_school_options_reject_bad_filters():
    with TestClient(app) as client:
        assert client.get('/api/v1/data/consumer/school-options', params={
            'region':'西安','reference_year':2026,'rank':-1}).status_code == 422


def test_school_options_returns_nearby_names_without_student_profile(monkeypatch):
    from app.services.published_reference_data import PublishedReferenceDataService
    async def historical(self, region, year):
        return PublishedReferenceData(reference_year=2025, candidate_count=50000,rank_full_mark=820,
            rank_points=((820,1),(700,15000),(610,50000)),school_references=(
                PublishedSchoolReference('附近高中',650,'历史',reference_year=2025,rank=30000,candidate_count=50000),))
    monkeypatch.setattr(PublishedReferenceDataService,'load_historical_bundle',historical)
    with TestClient(app) as client:
        result=client.get('/api/v1/data/consumer/school-options',params={'region':'西安','reference_year':2026,'rank':30000})
        assert result.status_code == 200, result.text
        assert result.json()['schools'][0]['name']=='附近高中'
        result=client.get('/api/v1/data/consumer/school-options',params={'region':'西安','reference_year':2026,'rank':1000})
        assert result.json()['schools']==[]


def test_parent_gap_does_not_show_unactionably_wide_interval():
    assert BaselinePredictionEngine._gap_relation((5664, 15994)) == '距离目标仍有较大差距'
    assert BaselinePredictionEngine._gap_relation((1200, 1600)) == '还需前移约 1,400 名'
    assert BaselinePredictionEngine._gap_relation((-100, 300)) == '有机会冲刺，尚不稳妥'


def test_representatives_need_nearby_data_not_profile_completeness():
    data = PublishedReferenceData(reference_year=2025, candidate_count=50000, school_references=(
        PublishedSchoolReference('附近高中', 600, '历史', reference_year=2025, rank=30000, candidate_count=50000),
        PublishedSchoolReference('头部高中', 790, '历史', reference_year=2025, rank=1000, candidate_count=50000),
    ))
    engine = BaselinePredictionEngine(data)
    assert engine._representative_schools((29000, 31000), 50000) == ['附近高中']
    assert engine._representative_schools((40000, 41000), 50000) == []


def test_bulk_admissions_are_atomic_pending_and_never_overwrite(monkeypatch):
    monkeypatch.setattr(settings, 'data_admin_key', 'intake-test')
    headers = {'X-Data-Admin-Key': 'intake-test'}
    body = dict(title='公众号资料', published_on='2026-08-01', region='测试-'+uuid4().hex,
                reference_year=2026, rows=[dict(school='测试高中', score=529.5, full_mark=640,
                campus='本部', batch='第二批次', admission_type='统招')])
    with TestClient(app) as client:
        assert client.post('/api/v1/data/admissions/import', json=body).status_code in (401, 403)
        invalid = {**body, 'rows': [{**body['rows'][0], 'score': 700}]}
        assert client.post('/api/v1/data/admissions/import', headers=headers, json=invalid).status_code == 422
        duplicate = {**body, 'rows': body['rows'] * 2}
        assert client.post('/api/v1/data/admissions/import', headers=headers, json=duplicate).status_code == 422
        first = client.post('/api/v1/data/admissions/import', headers=headers, json=body)
        assert first.status_code == 201, first.text
        fact = first.json()[0]
        assert fact['status'] == 'pending_review'
        assert fact['confidence'] == 'observation'
        assert fact['value']['full_mark'] == 640
        second = client.post('/api/v1/data/admissions/import', headers=headers, json=body)
        assert second.status_code == 201, second.text
        assert second.json()[0]['id'] == fact['id']
        assert client.get('/api/v1/data/consumer/admissions', params={'region':body['region'], 'reference_year':2026}).json()['facts'] == []


def test_image_intake_keeps_original_evidence_and_extracts_text(monkeypatch):
    from types import SimpleNamespace
    from app.services import ocr_service
    monkeypatch.setattr(settings, 'data_admin_key', 'intake-test')
    monkeypatch.setattr(ocr_service, 'recognize_image', lambda content: SimpleNamespace(text='测试高中 529.5分'))
    with TestClient(app) as client:
        response = client.post('/api/v1/data/ingestions/documents', headers={'X-Data-Admin-Key':'intake-test'},
            data={'title':'学校录取截图'}, files={'file':('result.png', b'test-image', 'image/png')})
        assert response.status_code == 201, response.text
        assert response.json()['extraction_text'] == '测试高中 529.5分'
        assert response.json()['evidence_id']
