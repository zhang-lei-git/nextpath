from types import SimpleNamespace
from uuid import uuid4
from fastapi.testclient import TestClient
from app.main import app
from app.core.config import settings


def test_budget_rejection_does_not_create_fake_provider_calls(monkeypatch):
    from app.services import student_service
    monkeypatch.setattr(settings,'data_admin_key','usage-qa')
    monkeypatch.setattr(settings,'ocr_daily_call_limit',0)
    monkeypatch.setattr(student_service,'ocr_is_configured',lambda:True)
    def forbidden(content):raise AssertionError('provider must not be called')
    monkeypatch.setattr(student_service,'recognize_image',forbidden)
    h={'X-Demo-User':'usage-'+uuid4().hex};admin={'X-Data-Admin-Key':'usage-qa'}
    with TestClient(app) as client:
        before=client.get('/api/v1/data/usage-ledger',headers=admin).json()['items']
        result=client.post('/api/v1/score-imports',headers=h,files={'image':('score.png',b'quota-image','image/png')})
        assert result.status_code==201
        after=client.get('/api/v1/data/usage-ledger',headers=admin).json()['items']
        assert after==before


def test_ocr_trace_pricing_and_reuse_are_visible_without_content(monkeypatch):
    from app.services import student_service
    monkeypatch.setattr(settings,'data_admin_key','usage-trace-qa')
    monkeypatch.setattr(settings,'ocr_daily_call_limit',10000)
    monkeypatch.setattr(settings,'ocr_price_per_image',.01)
    monkeypatch.setattr(student_service,'ocr_is_configured',lambda:True)
    calls=[]
    def recognize(content):
        calls.append(content);return SimpleNamespace(text='总分：520',provider='aliyun-general',request_id='provider-test-id')
    monkeypatch.setattr(student_service,'recognize_image',recognize)
    h={'X-Demo-User':'trace-'+uuid4().hex};admin={'X-Data-Admin-Key':'usage-trace-qa'}
    with TestClient(app) as client:
        args=dict(headers=h,files={'image':('score.png',uuid4().hex.encode(),'image/png')})
        first=client.post('/api/v1/score-imports',**args);second=client.post('/api/v1/score-imports',**args)
        assert first.status_code==201 and first.json()['import_id']==second.json()['import_id']
        assert len(calls)==1
        ledger=client.get('/api/v1/data/usage-ledger',headers=admin).json()
        row=next(r for r in ledger['items'] if r['request_id']=='provider-test-id')
        assert row['duration_ms']>=0 and row['cost_scope']=='family' and row['input_units']==1
        assert row['estimated_cost'] is not None
        assert 'text' not in row


def test_entry_defaults_follow_last_saved_record_including_backfill():
    h = {'X-Demo-User': 'defaults-' + uuid4().hex}
    with TestClient(app) as client:
        assert client.get('/api/v1/exams/entry-defaults', headers=h).json()['physical_score'] == 60
        for day, pe in [('2027-04-01', 52), ('2027-03-01', 48)]:
            response = client.post('/api/v1/exams', headers=h, json={'name': '模考-' + day[2:].replace('-', ''), 'exam_date': day, 'total_score': 500, 'physical_score': pe, 'grade_size': 680})
            assert response.status_code == 201
        defaults = client.get('/api/v1/exams/entry-defaults', headers=h).json()
        assert defaults == {'physical_score': 48, 'grade_size': 680, 'has_exams': True}
        response = client.post('/api/v1/exams', headers=h, json={'name': '模考-270301', 'exam_date': '2027-03-01', 'total_score': 500, 'physical_score': 54})
        assert response.json()['name'] == '模考-270301-2'
        assert client.get('/api/v1/exams/entry-defaults', headers=h).json()['physical_score'] == 54
