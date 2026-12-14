from dataclasses import replace
from datetime import date
from pathlib import Path
from runpy import run_path

import pytest

from app.core.config import settings
from app.services.model_artifacts import capture_artifact, replay, replay_context
from app.services.prediction import BaselinePredictionEngine, PredictionInput
from app.services.published_reference_data import PublishedReferenceData, PublishedSchoolReference


def inputs(score, year=2027):
    return PredictionInput(total_score=score, class_rank=None, target_school='示例高中', analysis_year=year,
                           analysis_date=date(year, 5, 1), total_full_mark=640, physical_score=55,
                           score_includes_pe=True)


def reference():
    return PublishedReferenceData(
        reference_year=2026, rank_full_mark=640, candidate_count=80547,
        candidate_count_confidence='historical_working_estimate', rank_points=((633, 86), (550, 35740), (511, 50541)),
        school_references=(
            PublishedSchoolReference('示例高中', 550, '公开参考', 2026, 35740, 80547,
                                     admission_type='统招', school_code='001', campus='本部'),
            PublishedSchoolReference('旧记录高中', 700, '旧资料', 2025, 20000, 50440),
        ),
    )


def test_candidate_refuses_incompatible_or_incomplete_score_coordinate():
    old = replace(reference(), reference_year=2025, rank_full_mark=820,
                  candidate_count=50000, candidate_count_confidence='declared',
                  rank_points=((802, 100), (650, 30000)))
    engine = BaselinePredictionEngine(old, annual_distribution_parameters={'require_compatible_curve': True})
    assert engine._annual_curve(inputs(550, 2026)) is None
    assert engine.predict(inputs(550, 2026)).current_snapshot.estimated_rank_range == (0, 0)
    legacy = BaselinePredictionEngine(old)
    assert legacy._annual_curve(inputs(550, 2026))
    assert legacy.predict(inputs(550, 2026)).current_snapshot.position_available

    candidate = BaselinePredictionEngine(reference(), annual_distribution_parameters={'require_compatible_curve': True})
    assert candidate._annual_curve(inputs(550, 2026)) is None
    curve = candidate._annual_curve(inputs(550))
    assert curve.estimate(550).rank == 35740
    assert curve.candidate_count_range is None
    assert curve.estimate(510).rank is None
    bridge = candidate._score_bridge(inputs(550), (510, 550))
    assert candidate._score_percentile(bridge, (510, 550), curve) is None
    assert candidate._school_boundary('示例高中', 80547)
    assert candidate._school_boundary('旧记录高中', 80547) is None
    assert candidate.predict(replace(inputs(550), target_school='旧记录高中')).target_rank is None
    report = candidate.build_report(replace(inputs(550), target_school='旧记录高中'))
    assert '已记录目标 旧记录高中' in report.target_summary
    assert '目标校暂缺可比录取资料' in report.data_sources


def test_published_reference_can_require_compatibility_without_changing_the_active_model(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, 'upload_dir', tmp_path)
    engine = BaselinePredictionEngine(replace(reference(), require_compatible_curve=True))
    case = inputs(510)
    result = engine.predict(case)
    assert not result.current_snapshot.position_available
    assert engine._school_boundary('旧记录高中', 80547) is None
    assert replay(capture_artifact(), replay_context(engine.reference_data, case, engine, ())) == result.model_dump(mode='json')


def test_population_estimate_preserves_missing_target_and_replays(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, 'upload_dir', tmp_path)
    historical = reference()
    parameters = {'require_compatible_curve': True, 'candidate_count_multiplier': 1.2}
    engine = BaselinePredictionEngine(historical, annual_distribution_parameters=parameters)
    case = inputs(550)
    provisional = engine._annual_curve(case)
    assert provisional.candidate_count == 80547
    assert provisional.candidate_count_range is None
    target = replace(historical, target_candidate_count=85000, candidate_count_range=(83500, 86500))
    projected = BaselinePredictionEngine(target, annual_distribution_parameters=parameters)._annual_curve(case)
    assert projected.candidate_count == 85000 and projected.candidate_count_range == (83500, 86500)
    assert projected.estimate(550).rank == 37716
    expected = engine.predict(case).model_dump(mode='json')
    assert replay(capture_artifact(), replay_context(historical, case, engine, ())) == expected
    assert expected['candidate_count_range'] is None


@pytest.mark.parametrize('score,available', [(510, False), (511, True), (633, True), (634, False)])
def test_truncated_reference_has_explicit_score_bounds(score, available):
    candidate = BaselinePredictionEngine(reference(), annual_distribution_parameters={'require_compatible_curve': True})
    forecast = candidate.predict(inputs(score))
    assert forecast.current_snapshot.position_available is available
    if not available:
        assert '511–633' in forecast.position_note
        assert '按学校名称查看' in forecast.current_snapshot.school_discovery_message
        assert forecast.current_snapshot.estimated_rank_range == (0, 0)
        assert not any(forecast.current_snapshot.school_tiers.values())


def test_supplement_keeps_curve_and_removes_only_disputed_prior_references():
    root = Path(__file__).resolve().parents[2]
    staging = run_path(str(root / 'backend/scripts/stage_2026_public_reference.py'))
    build = staging['build_package']
    v1 = build(staging['DEFAULT_BUNDLE'], staging['DEFAULT_RESULTS'])
    v2 = build(staging['DEFAULT_BUNDLE'], staging['DEFAULT_RESULTS'],
               root / 'docs/testing/phase-two-low-score-20261126/evidence.json')
    prior = {school['school'] for school in v1['schools']}
    current = {school['school'] for school in v2['schools']}
    assert current - prior == {'西安西港花园高级中学', '西安市第五十三中学', '西安市第十中学', '西安市第六十二中学'}
    assert prior - current == set(v2['withdrawn_prior_references']) == {'西安市东方中学', '西安市第五十八中学'}
    assert v2['curve'] == v1['curve']
    assert len(current) == 41 and len({row['code'] for row in v2['schools']}) == 41


def test_parent_report_rank_note_states_estimate_and_unavailable_scope():
    from types import SimpleNamespace
    from app.services.report_service import StudentReportService

    note = StudentReportService._scenario_rank_note
    available = SimpleNamespace(position_available=True, estimated_rank_range=(42859, 55747))
    assert note(available, 2026) == '参照 2026 年历史资料，估算全区约第 42,859–55,747 名。'
    missing = SimpleNamespace(position_available=False, estimated_rank_range=(0, 0))
    assert note(missing, 2026) == '区域位次资料不足，暂无法判断冲稳保。'
