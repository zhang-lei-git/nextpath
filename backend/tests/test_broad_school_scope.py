from datetime import date
from uuid import uuid4

from fastapi.testclient import TestClient

from app.main import app
from app.services.prediction import BaselinePredictionEngine, PredictionInput
from app.services.published_reference_data import PublishedReferenceData, PublishedReferenceDataService


def reference():
    return PublishedReferenceData(reference_year=2025, rank_full_mark=820,
        candidate_count=55484, candidate_count_range=(50440, 60528),
        candidate_count_confidence='lower_bound_estimate',
        rank_points=((802, 1), (750, 10929), (700, 27260), (650, 40030), (607, 50440)))


def test_wide_interval_keeps_numeric_position_and_scope_without_precise_school_tiers():
    engine = BaselinePredictionEngine(reference(), position_parameters={'max_parent_rank_interval': 100})
    forecast = engine.predict(PredictionInput(total_score=529.5, total_full_mark=640,
        score_includes_pe=True, physical_score=60, class_rank=20, target_school=None,
        analysis_year=2027, analysis_date=date(2026, 4, 20),
        score_history=((490.5,640,2027,60,True),(515,640,2027,60,True),(529.5,640,2027,60,True))))
    for scenario in (forecast.current_snapshot, forecast.reasonable_projection):
        assert scenario.estimated_rank_range[1] - scenario.estimated_rank_range[0] > 500
        assert scenario.position_available
        assert not scenario.range_usable
        assert scenario.school_scope != '学校层次暂时无法判断'
        assert scenario.school_tiers == {'reach': [], 'match': [], 'safe': []}
    assert len(forecast.exam_outcomes) == 3
    for scenario in forecast.exam_outcomes:
        assert scenario.position_available
        assert scenario.school_scope != '学校层次暂时无法判断'
        assert scenario.school_tiers == {'reach': [], 'match': [], 'safe': []}


def test_2027_family_with_three_2026_exams_receives_home_scope(monkeypatch):
    async def historical(self, region, year, **kwargs):
        assert year == 2027
        return reference()
    monkeypatch.setattr(PublishedReferenceDataService, 'load_historical_bundle', historical)
    headers = {'X-Demo-User': 'broad-scope-' + uuid4().hex}
    with TestClient(app) as client:
        assert client.put('/api/v1/profile', headers=headers, json={
            'student_name': '回归', 'junior_school': '示例初中', 'cohort_year': 2027}).status_code == 200
        for day, score in [('2026-03-10',490.5), ('2026-03-30',515), ('2026-04-20',529.5)]:
            response = client.post('/api/v1/exams', headers=headers, json={
                'name':'模考', 'exam_date':day, 'total_score':score,'total_full_mark':640})
            assert response.status_code == 201, response.text
        result = client.get('/api/v1/dashboard', headers=headers).json()
        assert result['cohort_year'] == 2027
        assert result['latest_exam']['exam_date'] == '2026-04-20'
        assert result['first_screen']['school_scope'] != '学校层次暂时无法判断'
        assert '预估全区排名' in result['first_screen']['rank_text']
        assert len(result['forecast']['exam_outcomes']) == 3


def test_no_curve_does_not_invent_scope_or_outcomes():
    forecast = BaselinePredictionEngine().predict(PredictionInput(total_score=529.5,
        total_full_mark=640, class_rank=None, target_school=None, analysis_year=2027))
    assert not forecast.current_snapshot.position_available
    assert forecast.current_snapshot.school_scope == '学校层次暂时无法判断'
    assert forecast.exam_outcomes == []
