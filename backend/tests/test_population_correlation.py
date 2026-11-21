from dataclasses import replace
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.prediction import BaselinePredictionEngine, PredictionInput
from app.services.published_reference_data import PublishedReferenceData, PublishedReferenceDataService, PublishedSchoolReference


@pytest.mark.asyncio
async def test_missing_total_is_not_invented_from_truncated_curve():
    service = PublishedReferenceDataService(None)
    service.repository.latest_releases_before = AsyncMock(return_value=[SimpleNamespace(id='r',reference_year=2025)])
    service.repository.latest_release = AsyncMock(return_value=None)
    service._from_release = AsyncMock(return_value=PublishedReferenceData(reference_year=2025,release_id='r',
        rank_full_mark=820,candidate_count=49900,rank_points=((802,50),(700,27260),(607,50440)),
        school_references=(PublishedSchoolReference('测试高中',700,'历史',2025,27260,49900),)))
    bundle = await service.load_historical_bundle('西安',2027)
    assert bundle.candidate_count_range is None
    assert bundle.candidate_count_confidence == 'rank_coordinate_only'
    assert bundle.school_references[0].candidate_count == bundle.candidate_count
    assert bundle.rank_points[-1][1] == 50440


def test_shared_denominator_is_not_independently_resampled_in_scenario():
    reference = PublishedReferenceData(reference_year=2025,rank_full_mark=820,candidate_count=55484,
        rank_points=((802,50),(750,10929),(700,27260),(650,40030),(607,50440)))
    inputs = PredictionInput(total_score=529.5,total_full_mark=640,score_includes_pe=True,physical_score=60,
        class_rank=None,target_school=None,analysis_year=2027,analysis_date=date(2026,4,20),
        score_history=((490.5,640,2027,60,True),(515,640,2027,60,True),(529.5,640,2027,60,True)))
    base = BaselinePredictionEngine(reference).predict(inputs)
    uncertain = BaselinePredictionEngine(replace(reference,candidate_count_range=(50440,60528),
        candidate_count_confidence='lower_bound_estimate')).predict(inputs)
    for key in ('current_snapshot','reasonable_projection'):
        before, after = getattr(base,key),getattr(uncertain,key)
        assert before.estimated_rank_range == after.estimated_rank_range
        assert before.total_range == after.total_range
        assert before.estimated_percentile_range == after.estimated_percentile_range
    for scenario in uncertain.exam_outcomes:
        curve = BaselinePredictionEngine(reference)._annual_curve(inputs)
        assert tuple(sorted(curve.estimate(s).rank for s in scenario.total_range)) == scenario.estimated_rank_range


@pytest.mark.asyncio
@pytest.mark.parametrize('invalid', ['city', 'grade8', 'wrong_cohort', 'plan', 'research'])
async def test_population_requires_matching_unit_cohort_and_metric(invalid):
    service = PublishedReferenceDataService(None)
    release = SimpleNamespace(id='r', reference_year=2025)
    service.repository.latest_releases_before = AsyncMock(return_value=[release])
    service.repository.latest_release = AsyncMock(side_effect=lambda region, year, **kw: release if year == 2025 else None)
    service._from_release = AsyncMock(return_value=PublishedReferenceData(reference_year=2025, release_id='r',
        candidate_count=49900, rank_points=((802, 50), (607, 50440))))
    scope = {'admission_unit': '西安', 'grade': 9, 'cohort_year': 2025, 'metric': 'exam_participants'}
    field = '考生规模'
    if invalid == 'city': scope['admission_unit'] = '西安市全市'
    if invalid == 'grade8': scope['grade'] = 8
    if invalid == 'wrong_cohort': scope['cohort_year'] = 2026
    if invalid == 'plan': scope['metric'] = 'admission_plan'
    if invalid == 'research': field = '人数研究线索'
    fact = SimpleNamespace(field=field, scope=scope, value={'kind':'actual','count':117351}, evidence_ids=['e'])
    service.repository.facts_in_release = AsyncMock(return_value=[fact])
    bundle = await service.load_historical_bundle('西安', 2027)
    assert bundle.candidate_count_confidence == 'rank_coordinate_only'
    assert bundle.candidate_count_range is None
    assert bundle.population_evidence_ids == ()


@pytest.mark.asyncio
@pytest.mark.parametrize('historical_actual', [True, False])
async def test_target_population_can_scale_only_with_valid_historical_total(historical_actual):
    service = PublishedReferenceDataService(None)
    history = SimpleNamespace(id='h', reference_year=2025)
    target = SimpleNamespace(id='t', reference_year=2027)
    service.repository.latest_releases_before = AsyncMock(return_value=[history])
    service.repository.latest_release = AsyncMock(side_effect=lambda region, year, **kw: history if year == 2025 else target)
    service._from_release = AsyncMock(return_value=PublishedReferenceData(reference_year=2025, release_id='h',
        candidate_count=49900, rank_points=((802,50),(607,50440))))
    def facts(release_id, fact_type):
        year = 2025 if release_id == 'h' else 2027
        if year == 2025 and not historical_actual: return []
        return [SimpleNamespace(field='考生规模',
            scope={'admission_unit':'西安', 'grade':9, 'cohort_year':year, 'metric':'eligible_candidates'},
            value={'kind':'actual' if year == 2025 else 'reviewed_estimate', 'count':70000 if year == 2025 else 80000,
                   'range':[77000,83000] if year == 2027 else [70000,70000]}, evidence_ids=[release_id+'-e'])]
    service.repository.facts_in_release = AsyncMock(side_effect=facts)
    bundle = await service.load_historical_bundle('西安', 2027)
    assert bundle.target_candidate_count == (80000 if historical_actual else None)
    assert bundle.candidate_count_range == ((77000,83000) if historical_actual else None)
    assert 't' in bundle.release_ids


def test_rank_coordinate_fallback_does_not_apply_legacy_population_multiplier():
    reference = PublishedReferenceData(reference_year=2025,rank_full_mark=820,candidate_count=50440,
        candidate_count_confidence='rank_coordinate_only', rank_points=((802,50),(700,27260),(607,50440)))
    inputs = PredictionInput(total_score=529.5,total_full_mark=640,score_includes_pe=True,physical_score=60,
        class_rank=None,target_school=None,analysis_year=2027)
    engine = BaselinePredictionEngine(reference, annual_distribution_parameters={'candidate_count_multiplier':1.5})
    curve = engine._annual_curve(inputs)
    assert curve.candidate_count == 50440
    assert curve.candidate_count_range is None
    assert curve.points[-1][1] == 50440
    assert '预估全区排名' in engine.build_report(inputs).current_position
    forecast = engine.predict(inputs)
    assert forecast.current_snapshot.position_available
    assert not forecast.current_snapshot.range_usable
    assert forecast.prediction_level == 'basic'


@pytest.mark.asyncio
async def test_research_intake_is_idempotent_and_never_publishes(tmp_path, monkeypatch):
    import importlib.util
    import json
    from pathlib import Path
    from sqlalchemy import select, func
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from app.domain.models import Base, DataFact, DataEvidence, DataRelease

    spec = importlib.util.spec_from_file_location('research_intake', Path(__file__).parents[1] / 'scripts/register_population_research.py')
    intake = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(intake)
    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "research.db"}')
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(intake, 'SessionLocal', factory)
    evidence_path = Path(__file__).parents[2] / 'docs/internal/population-evidence-20261120.json'
    expected = sum(bool(source.get('url')) for source in json.loads(evidence_path.read_text())['sources'])
    try:
        await intake.main(evidence_path)
        await intake.main(evidence_path)
        async with factory() as session:
            facts = list(await session.scalars(select(DataFact)))
            assert len(facts) == expected
            assert all(fact.status == 'pending_review' and fact.scope['research_only'] for fact in facts)
            assert await session.scalar(select(func.count()).select_from(DataEvidence)) == expected
            assert await session.scalar(select(func.count()).select_from(DataRelease)) == 0
    finally:
        await engine.dispose()
