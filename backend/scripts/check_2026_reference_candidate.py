"""Run shadow checks and record an inactive candidate in a temporary database."""
import argparse
import asyncio
from dataclasses import replace
from datetime import date
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import desc, select

from app.core.config import settings
from app.core.database import SessionLocal
from app.domain.models import AnalysisRun
from app.domain.schemas import AnalysisModelUpdate, AnalysisValidationCreate
from app.services.analysis_model_service import AnalysisModelService
from app.services.model_artifacts import capture_artifact, replay, replay_context
from app.services.prediction import BaselinePredictionEngine, PredictionInput
from app.services.published_reference_data import (
    PublishedReferenceData,
    PublishedReferenceDataService,
    PublishedSchoolReference,
)

CANDIDATE_PARAMETERS = {'require_compatible_curve': True}


def summarized(forecast):
    groups = {
        title: {
            'scores': group['total_range'],
            'ranks': group['estimated_rank_range'],
            'position_available': group['position_available'],
            'recommendation_counts': {tier: len(names) for tier, names in (group['school_candidates'] or {}).items()},
            **({'discovery_message': group['school_discovery_message']} if not group['position_available'] else {}),
        }
        for title, group in [('current', forecast['current_snapshot']), ('projected', forecast['reasonable_projection'])]
    }
    return {'reference_year': forecast['reference_year'], 'groups': groups,
            'population_basis': forecast['candidate_count_confidence']}


async def run(holdout_source):
    async with SessionLocal() as session:
        service = PublishedReferenceDataService(session)
        candidate_reference = await service.load_historical_bundle('西安', 2027)
        if not candidate_reference or candidate_reference.reference_year != 2026:
            raise ValueError('Run against the isolated 2026 reference release')
        if candidate_reference.candidate_count_confidence != 'historical_working_estimate':
            raise ValueError('Candidate reference must preserve the population basis')
        old_reference = await service.load_historical_bundle('西安', 2026)
        annual_service = AnalysisModelService(session)
        active = await annual_service.active_annual_distribution_model('西安')
        parameters = {**active.parameters, **CANDIDATE_PARAMETERS}
        artifact = capture_artifact()
        all_runs = list(await session.scalars(select(AnalysisRun).order_by(desc(AnalysisRun.created_at))))
        saved = {}
        for result in all_runs:
            context = result.input_snapshot.get('replay_context')
            if context and context['inputs'].get('analysis_year') == 2027:
                saved.setdefault(result.exam_id, (context, result.result.get('forecast')))

        profiles = []
        for index, (context, original) in enumerate(saved.values(), 1):
            fields = dict(context['inputs'])
            if fields.get('analysis_date'):
                fields['analysis_date'] = date.fromisoformat(fields['analysis_date'])
            inputs = PredictionInput(**fields)
            common = {'position_parameters': context['position_parameters'],
                      'school_boundary_parameters': context['boundary_parameters'],
                      'model_version': context['model_version'],
                      'school_boundary_version': context['boundary_version']}
            reference_fields = dict(context['reference'])
            reference_fields['school_references'] = tuple(
                PublishedSchoolReference(**row) for row in reference_fields['school_references']
            )
            reference_fields['rank_points'] = tuple(tuple(point) for point in reference_fields['rank_points'])
            prior = PublishedReferenceData(**reference_fields)
            baseline_engine = BaselinePredictionEngine(prior, annual_distribution_parameters=context['annual_parameters'],
                                                       annual_distribution_version=context['annual_version'], **common)
            data_engine = BaselinePredictionEngine(candidate_reference, annual_distribution_parameters=active.parameters, **common)
            candidate = BaselinePredictionEngine(candidate_reference, annual_distribution_parameters=parameters, **common)
            versions = {'prior_reference': baseline_engine, '2026_data_only': data_engine, 'candidate': candidate}
            outputs = {key: engine.predict(inputs).model_dump(mode='json') for key, engine in versions.items()}
            snapshot = replay_context(candidate_reference, inputs, candidate, ())
            if replay(artifact, snapshot) != outputs['candidate']:
                raise ValueError('Candidate replay differs from its original result')
            if baseline_engine.predict(inputs).model_dump(mode='json') != outputs['prior_reference']:
                raise ValueError('Prior model replay is unstable')
            baseline_summary = summarized(outputs['prior_reference'])
            original_groups = {
                'current': original['current_snapshot']['estimated_rank_range'],
                'projected': original['reasonable_projection']['estimated_rank_range'],
            } if original else {}
            saved_ranks_match = all(baseline_summary['groups'][group]['ranks'] == ranks
                                    for group, ranks in original_groups.items())
            if not original_groups or not saved_ranks_match:
                raise ValueError('Prior model does not reproduce saved rank intervals')
            profiles.append({'case': index, **{key: summarized(value) for key, value in outputs.items()},
                             'replay_equal': True, 'saved_baseline_ranks_match': True})
        if not profiles:
            raise ValueError('No prior fixed 2027 mock-exam cases')
        test_input = PredictionInput(total_score=550, class_rank=None, target_school=None, analysis_year=2027,
                                     total_full_mark=640, score_includes_pe=True, physical_score=60)
        engine = BaselinePredictionEngine(candidate_reference, annual_distribution_parameters=parameters)
        base_curve = engine._annual_curve(test_input)
        cases = {}
        for score in (490.5, 492, 500, 510, 511, 515, 529.5, 550, 600, 633, 634):
            forecast = engine.predict(replace(test_input, total_score=score))
            cases[str(score)] = {'direct_rank': base_curve.estimate(score).rank,
                                 'current_position_available': forecast.current_snapshot.position_available,
                                 'projected_position_available': forecast.reasonable_projection.position_available}
        supplied = replace(candidate_reference, target_candidate_count=85000, candidate_count_range=(83500, 86500))
        growth = BaselinePredictionEngine(supplied, annual_distribution_parameters=parameters)
        growth_curve = growth._annual_curve(test_input)
        prior_cycle = BaselinePredictionEngine(old_reference, annual_distribution_parameters=parameters)
        historical_cycle_has_curve = prior_cycle._annual_curve(replace(test_input, analysis_year=2026)) is not None
        source = json.loads(holdout_source.read_text())
        unseen = [row for row in source['rows'] if not row['used_in_previous_diagnostic']]
        scoped = [row for row in unseen if row['route'] == '统招']
        return {'status': 'shadow_only', 'active_annual_model': active.version, 'candidate_parameters': parameters,
                'artifact': artifact, 'fixed_input_replays': profiles, 'curve_range_cases': cases,
                'population_sensitivity_550': {'historical_normalizer': base_curve.candidate_count,
                    'historical_rank': base_curve.estimate(550).rank, 'scenario_population': growth_curve.candidate_count,
                    'scenario_rank': growth_curve.estimate(550).rank, 'scenario_population_range': growth_curve.candidate_count_range},
                'holdout': {'source': source['url'], 'new_source_claims': len(source['rows']),
                    'outside_previous_school_diagnostic': len({row['school'] for row in unseen}),
                    'outside_previous_with_explicit_unified_route': len(scoped),
                    'evidence_independence_verified': False,
                    'actual_rank_samples': 0, 'paired_student_samples': 0,
                    'candidate_2025_to_2026_supported': historical_cycle_has_curve,
                    '2027_outcomes_available': False, 'passes_release_gate': False}}


async def register_isolated(result):
    async with SessionLocal() as session:
        service = AnalysisModelService(session)
        active = await service.active_annual_distribution_model('西安')
        candidate = await service.update_model(active.id, AnalysisModelUpdate(parameters=CANDIDATE_PARAMETERS))
        await service.add_validation(candidate.id, AnalysisValidationCreate(
            validation_year=2027, sample_size=len(result['fixed_input_replays']), passed=False,
            evaluation_kind='contract_regression', notes='固定输入重放通过；独立真实留出集及个人配对样本不足，模型暂不启用。',
        ))
        return candidate.version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--holdout-source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--database', type=Path, required=True)
    args = parser.parse_args()
    requested = args.database.resolve()
    if (Path(urlsplit(settings.database_url).path).resolve() != requested
        or not requested.is_file() or not requested.is_relative_to(Path('/tmp').resolve())):
        parser.error('candidate check requires DATABASE_URL matching an existing file below /tmp')
    result = asyncio.run(run(args.holdout_source))
    result['candidate_version'] = asyncio.run(register_isolated(result))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')


if __name__ == '__main__':
    main()
