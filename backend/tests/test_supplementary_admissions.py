from copy import deepcopy
import json
from pathlib import Path
from runpy import run_path
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.core.config import settings
from app.main import app


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = run_path(str(ROOT / 'backend/scripts/publish_2026_supplementary_admissions.py'))


def notice_data():
    return json.loads((ROOT / 'docs/testing/phase-two-supplement-20261126/official-supplementary-admissions.json').read_text())


def test_official_notices_validate_each_track_and_totals():
    data = notice_data()
    validate = SCRIPT['validate_notices']
    validate(data)
    wrong_threshold = deepcopy(data)
    wrong_threshold['rounds'][1]['threshold'] = 492
    with pytest.raises(ValueError, match='threshold'):
        validate(wrong_threshold)
    wrong_seats = deepcopy(data)
    wrong_seats['rounds'][2]['schools'][0]['remaining'] += 1
    with pytest.raises(ValueError, match='reconcile'):
        validate(wrong_seats)


def test_two_supplementary_rounds_keep_their_thresholds_seats_and_school_code(monkeypatch):
    monkeypatch.setattr(settings, 'data_admin_key', 'supplement-test')
    auth = {'X-Data-Admin-Key': 'supplement-test'}
    region = '补录隔离-' + uuid4().hex
    with TestClient(app) as client:
        ids = []
        for notice, school_code, seats in [
            ('普通高中第一次征集志愿', '010421', 47),
            ('普通高中第二次征集志愿', '010421', 46),
            ('试点综合高中班征集志愿', '010482', 49),
        ]:
            evidence = client.post('/api/v1/data/evidence', headers=auth, json={'title': notice}).json()
            payload = {'fact_type': 'school', 'entity_name': '同名测试校', 'field': notice,
                       'region': region, 'reference_year': 2026, 'evidence_ids': [evidence['id']],
                       'scope': {'school_code': school_code, 'batch': notice, 'admission_type': '征集志愿'},
                       'value': {'remaining_seats': seats, 'filing_threshold': 492 if seats == 47 else 465}}
            fact = client.post('/api/v1/data/facts', json=payload, headers=auth)
            assert fact.status_code == 201, fact.text
            ids.append(fact.json()['id'])
            assert client.post('/api/v1/data/facts/' + ids[-1] + '/review',
                               json={'decision': 'approved'}, headers=auth).status_code == 200
        release = client.post('/api/v1/data/releases', headers=auth, json={
            'name': region, 'region': region, 'reference_year': 2026, 'fact_ids': ids,
            'data_purpose': 'school_directory', 'usable_for_prediction': False,
        })
        assert release.status_code == 201, release.text
        result = client.get('/api/v1/data/consumer/schools/同名测试校',
                            params={'region': region, 'reference_year': 2027, 'school_code': '010421'})
        assert result.status_code == 200, result.text
        assert {f['field']: (f['value']['remaining_seats'], f['value']['filing_threshold'])
                for f in result.json()['facts']} == {
                    '普通高中第一次征集志愿': (47, 492), '普通高中第二次征集志愿': (46, 465),
                }
        admissions = client.get('/api/v1/data/consumer/admissions', params={'region': region, 'reference_year': 2026})
        assert admissions.json()['facts'] == []
