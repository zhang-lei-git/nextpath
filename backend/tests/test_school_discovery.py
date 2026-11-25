from dataclasses import replace
from datetime import date

from fastapi.testclient import TestClient

from app.main import app
from app.services.prediction import BaselinePredictionEngine, PredictionInput
from app.services.published_reference_data import PublishedReferenceData, PublishedReferenceDataService, PublishedSchoolReference


def reference():
    return PublishedReferenceData(reference_year=2025, rank_full_mark=820, candidate_count=50440,
        candidate_count_confidence='rank_coordinate_only',
        rank_points=((802,50),(750,10929),(700,27260),(650,40030),(607,50440)),
        school_references=tuple(PublishedSchoolReference(name,650,'已发布历史资料',2025,rank,50440)
            for name,rank in [('区间前端高中',33500),('区间中间高中',37000),('区间后端高中',41000),
                              ('预测前端高中',22000),('预测中间高中',28000),('预测后端高中',34000),('无关高中',1000)]))


def inputs():
    return PredictionInput(total_score=529.5,total_full_mark=640,score_includes_pe=True,physical_score=60,
        class_rank=None,target_school=None,analysis_year=2027,analysis_date=date(2026,4,20),
        score_history=((490.5,640,2027,60,True),(515,640,2027,60,True),(529.5,640,2027,60,True)))


def test_discovery_covers_full_interval_and_is_independent_of_precision_gate():
    engine = BaselinePredictionEngine(reference())
    names = engine._representative_schools((33000,42000),50440)
    assert names == ['区间前端高中','区间中间高中','区间后端高中']
    forecast = engine.predict(inputs())
    assert forecast.current_snapshot.representative_schools
    assert forecast.reasonable_projection.representative_schools
    for scenario in [forecast.current_snapshot,forecast.reasonable_projection,*forecast.exam_outcomes]:
        assert scenario.position_available
        assert not scenario.range_usable
        if scenario in [forecast.current_snapshot,forecast.reasonable_projection]:
            assert any(scenario.school_tiers.values())
            assert '无关高中' not in sum(scenario.school_tiers.values(), [])
        else:
            assert scenario.school_tiers == {'reach':[],'match':[],'safe':[]}
        assert '无关高中' not in scenario.representative_schools
    no_schools = BaselinePredictionEngine(replace(reference(),school_references=())).predict(inputs())
    assert forecast.current_snapshot.estimated_rank_range == no_schools.current_snapshot.estimated_rank_range
    assert forecast.reasonable_projection.estimated_rank_range == no_schools.reasonable_projection.estimated_rank_range


def test_discovery_empty_reasons_distinguish_missing_data_from_no_overlap():
    missing = BaselinePredictionEngine(replace(reference(),school_references=())).predict(inputs())
    assert '学校录取资料正在补充' in missing.current_snapshot.school_discovery_message
    far = BaselinePredictionEngine(replace(reference(),school_references=(reference().school_references[-1],))).predict(inputs())
    assert not far.current_snapshot.representative_schools
    assert '暂未找到对应学校' in far.current_snapshot.school_discovery_message
    unavailable = BaselinePredictionEngine().predict(inputs())
    assert not unavailable.current_snapshot.representative_schools
    assert '先完成升学位置估算' in unavailable.current_snapshot.school_discovery_message


def test_target_comparison_uses_available_broad_position_without_precise_tiers():
    forecast = BaselinePredictionEngine(reference()).predict(replace(inputs(),target_school='预测前端高中'))
    assert not forecast.current_snapshot.range_usable
    assert forecast.target_comparison.current_gap_rank_range is not None
    assert forecast.target_comparison.projected_gap_rank_range is not None
    assert forecast.target_comparison.risk != '数据不足'
    assert forecast.target_comparison.current_relation
    missing = BaselinePredictionEngine(reference()).predict(replace(inputs(),target_school='未收录高中'))
    assert missing.target_rank is None


def test_school_list_uses_full_interval_and_shared_curve(monkeypatch):
    async def historical(self, region, year, **kwargs):
        return reference()
    monkeypatch.setattr(PublishedReferenceDataService,'load_historical_bundle',historical)
    with TestClient(app) as client:
        params={'region':'西安','reference_year':2027,'rank_low':33000,'rank_high':42000,'rank':37500}
        result=client.get('/api/v1/data/consumer/school-options',params=params)
        assert result.status_code==200, result.text
        rows=result.json()['schools']
        assert {'区间前端高中','区间中间高中','区间后端高中'} <= {row['name'] for row in rows}
        assert '无关高中' not in {row['name'] for row in rows}
        engine=BaselinePredictionEngine(reference())
        for row in rows:
            assert row['rank_range'] == list(engine._school_boundary(row['name'],50440).rank_range)
        for changes in ({'rank_high':32000},{'rank_high':None},{'rank_low':0}):
            response=client.get('/api/v1/data/consumer/school-options',params={**params,**changes})
            assert response.status_code==422
