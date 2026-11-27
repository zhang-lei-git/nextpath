"""Compare 2027 pre-exam scenarios from frozen inputs. Writes only the requested report."""
import argparse
import hashlib
import json
from collections import Counter
from dataclasses import replace
from datetime import date
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.curve_calibration import validate_curve
from app.services.model_artifacts import capture_artifact, replay, replay_context
from app.services.position_engine import CalibrationPoint, PositionEngine
from app.services.prediction import BaselinePredictionEngine, PredictionInput
from app.services.published_reference_data import PublishedReferenceData, PublishedSchoolReference
from app.services.scoring_scheme import ScoringScheme, _scheme_overrides


def read(path):
    return json.loads(path.read_text())


def normalized(name):
    return re.sub(r'\s+|[（(](?:省示范|省标|普高)(?:，营利性)?[)）]', '', name)


def plan_rows(folder, filename, year, unit):
    document = read(folder / filename)
    if document.get('year', document.get('reference_year')) != year or document['admission_unit'] != unit:
        raise ValueError('学校计划年度或招生单元不一致')
    rows = {}
    for source in document['sources']:
        if hashlib.sha256((folder / source['source_file']).read_bytes()).hexdigest() != source['sha256']:
            raise ValueError('学校计划原件校验失败')
        for row in source['rows']:
            key = (normalized(row['school_name_raw']), source['ownership'])
            if key in rows:
                raise ValueError(f'学校计划身份重复：{key}')
            rows[key] = dict(row, url=source['url'], year=year)
    return rows


def prepare_reference(package, review, folder):
    year = package['year']
    unit = package['admission_unit'].replace('西安市城六区', '西安城六区')
    if review['year'] != year or review['admission_unit'] != unit:
        raise ValueError('公开统招复核的招生单元或年度不一致')
    curve = package['curve']
    points = tuple(tuple(point) for point in curve['points'])
    if validate_curve(points, curve['max_score'], curve['candidate_count']):
        raise ValueError('历史分段或人数参考无效')
    old = plan_rows(folder, '2025-school-plan-extracted.json', year - 1, unit)
    new = plan_rows(folder, '2026-school-plan-extracted-candidates.json', year, unit)
    identities = {(row['matched_code'], row['matched_campus']): row
                  for row in read(folder / '2026-plan-school-identity-review.json')
                  if row['status'] == 'exact_name_and_ownership'}
    review_by_code = {(row['school_code'], row['campus']): row for row in review['school_rows']}
    engine = PositionEngine(points)
    references, rows = [], []
    for school in package['schools']:
        key = (school['code'], school['campus'])
        identity = identities.get(key)
        audited = review_by_code[key]
        if audited['school'] != school['school']:
            raise ValueError(f'学校与公开参考复核姓名不一致：{key}')
        if audited['review'] != 'public_reference_diagnostic':
            continue
        if not identity or identity['matched_name'] != school['school']:
            raise ValueError(f'学校参考与官方身份对照不一致：{key}')
        rank = engine.estimate(school['score']).rank
        if rank is None:
            continue
        plan_key = normalized(identity['source_name']), identity['ownership']
        prev, recent = old.get(plan_key), new.get(plan_key)
        prev_count = prev['unified_category'] if prev else None
        recent_count = recent['unified_category'] if recent else None
        test_plan = None
        reason = '缺少同校区的两年统招生类计划'
        if prev_count and recent_count:
            if prev['special_curriculum_within_unified'] != recent['special_curriculum_within_unified']:
                reason = '两年特色班子类构成变化'
            elif recent_count + (recent_count - prev_count) <= 0:
                reason = '复用历史名额差会得到无效计划'
            else:
                test_plan = recent_count + (recent_count - prev_count)
                reason = '将已核对的历史统招生类名额差应用一次，作为敏感性情景'
        rows.append(dict(school=school['school'], school_code=key[0], campus=key[1], reference_score=school['score'],
                         source_score_range=school['range'], reference_observations=school['observations'],
                         historical_rank=rank, rank_basis='历史分段推算', plan_2025=prev_count, plan_2026=recent_count,
                         scenario_plan=test_plan, plan_reason=reason,
                         plan_sources=[dict(year=r['year'], url=r['url'], page=r['page'], row=r['ordinal']) for r in (prev, recent) if r]))
        references.append(PublishedSchoolReference(
            name=school['school'], score=school['score'], source=package['version'], reference_year=year,
            rank=rank, candidate_count=curve['candidate_count'], plan=recent_count, previous_year_plan=prev_count,
            school_code=key[0], campus=key[1], admission_type='统招', rank_kind='curve_derived',
        ))
    if not references:
        raise ValueError('缺少可对齐的学校参考')
    reference = PublishedReferenceData(reference_year=year, rank_points=points, rank_source=curve['source'],
        rank_full_mark=curve['max_score'], candidate_count=curve['candidate_count'],
        candidate_count_confidence='historical_working_estimate', school_references=tuple(references))
    return reference, rows


def compact(forecast):
    result = {}
    for label, key in (('current', 'current_snapshot'), ('projected', 'reasonable_projection')):
        group = forecast[key]
        result[label] = dict(scores=group['total_range'],
            ranks=group['estimated_rank_range'] if group['position_available'] else None,
            tiers=group['school_candidates'] or {'reach': [], 'match': [], 'safe': []},
            note='' if group['position_available'] else group['school_discovery_message'])
    result['target'] = forecast['target_comparison']
    return result


def differences(before, after):
    def by_school(group):
        return {name: tier for tier, names in group['tiers'].items() for name in names}
    changes = {}
    for group in ('current', 'projected'):
        old, new = by_school(before[group]), by_school(after[group])
        changes[group] = [{'school': name, 'before': old.get(name), 'after': new.get(name)}
                          for name in sorted(old.keys() | new.keys()) if old.get(name) != new.get(name)]
    return changes


def compare(cases, package, review, population_input, folder):
    reference, schools = prepare_reference(package, review, folder)
    year = population_input['cohort_year']
    source_year = population_input['historical_reference_year']
    if reference.reference_year != source_year or source_year >= year:
        raise ValueError('历史资料须早于预测届别')
    if population_input['historical_reference_denominator'] != reference.candidate_count:
        raise ValueError('历史人数口径不一致')
    if population_input['admission_unit'] != package['admission_unit'].replace('西安市城六区', '西安城六区'):
        raise ValueError('人数情景与历史资料的招生单元不一致')
    counts = [row['population'] for row in population_input['hypotheses']]
    if len(set(counts)) != len(counts) or any(n <= 0 for n in counts):
        raise ValueError('人数情景须为不同的正人数')
    artifact = capture_artifact()
    plan_by_school = {row['school']: row for row in schools}
    plan_refs = tuple(replace(row, target_plan=plan_by_school[row.name]['scenario_plan'], target_plan_base=row.plan)
                      for row in reference.school_references)
    reverse_plan_refs = tuple(replace(row, target_plan=2 * row.target_plan_base - row.target_plan)
        if row.target_plan and 2 * row.target_plan_base > row.target_plan
        else replace(row, target_plan=None) for row in plan_refs)
    scenarios = [
        dict(key='historical_reference', title='历史参考基线', population=None, with_plan=False),
        dict(key='plan_only', title='只变计划', population=None, with_plan=True),
        dict(key='reverse_plan', title='只变计划 · 反向压力测试', population=None, with_plan=True, reverse_plan=True),
        *[dict(key=f'population_{n}', title=f'只变人数 · {n:,}', population=n, with_plan=False) for n in counts],
        *[dict(key=f'combined_{n}', title=f'人数及计划 · {n:,}', population=n, with_plan=True) for n in counts],
    ]
    output = []
    school_boundaries = None
    for case in cases:
        context = case['replay_context']
        baseline = replay(case['artifact_id'], context)
        persisted = case['persisted_forecast']
        for field in ('reference_year', 'current_snapshot', 'reasonable_projection', 'target_comparison'):
            if baseline[field] != persisted[field]:
                raise ValueError(f'{case["case"]} 未复现线上 {field}')
        fields = dict(context['inputs'])
        if fields.get('analysis_date'):
            fields['analysis_date'] = date.fromisoformat(fields['analysis_date'])
        inputs = PredictionInput(**fields)
        if inputs.analysis_year != year or inputs.admission_region != population_input['admission_unit']:
            raise ValueError('固定输入届别或招生区域不匹配')
        calibration = tuple(CalibrationPoint(**point) for point in context['calibration_points'])
        schemes = {}
        for saved in context['schemes']:
            item = dict(saved)
            region = item.pop('region')
            item['published_on'] = date.fromisoformat(item['published_on'])
            schemes[(region, item['year'])] = ScoringScheme(**item)
        scored = {}
        bounds_for_case = {}
        token = _scheme_overrides.set(schemes)
        try:
            for scenario in scenarios:
                count = scenario['population']
                scenario_refs = reverse_plan_refs if scenario.get('reverse_plan') else plan_refs if scenario['with_plan'] else reference.school_references
                candidate = replace(reference, target_candidate_count=count,
                    candidate_count_range=(count, count) if count else None,
                    school_references=scenario_refs)
                engine = BaselinePredictionEngine(candidate, calibration_points=calibration,
                    position_parameters=context['position_parameters'], model_version=context['model_version'],
                    annual_distribution_parameters={**context['annual_parameters'], 'require_compatible_curve': True},
                    annual_distribution_version=context['annual_version'],
                    school_boundary_parameters={**context['boundary_parameters'], 'legacy_historical_plan_adjustment': False},
                    school_boundary_version=context['boundary_version'])
                forecast = engine.predict(inputs).model_dump(mode='json')
                snapshot = replay_context(candidate, inputs, engine, calibration)
                if replay(artifact, snapshot) != forecast:
                    raise ValueError(f'{case["case"]} 情景未复现：{scenario["key"]}')
                curve = engine._annual_curve(inputs)
                if not curve or validate_curve(curve.points, curve.target_full_mark, curve.candidate_count):
                    raise ValueError('情景曲线超出适用范围')
                bounds_for_case[scenario['key']] = {}
                for s in schools:
                    boundary = engine._school_boundary(s['school'], curve.candidate_count)
                    if boundary:
                        bounds_for_case[scenario['key']][s['school']] = dict(ranks=boundary.rank_range,
                            percentiles=boundary.percentile_range, reasons=boundary.reasons)
                scored[scenario['key']] = compact(forecast)
        finally:
            _scheme_overrides.reset(token)
        if school_boundaries is None:
            school_boundaries = bounds_for_case
        elif school_boundaries != bounds_for_case:
            raise ValueError('固定输入使用不同的学校边界参数')
        for plan_key, variants in (('plan_only', plan_refs), ('reverse_plan', reverse_plan_refs)):
            for ref in variants:
                base_boundary = bounds_for_case['historical_reference'][ref.name]
                adjusted = bounds_for_case[plan_key][ref.name]
                historical_center = sum(base_boundary['percentiles'])
                adjusted_center = sum(adjusted['percentiles'])
                movement = ref.target_plan - ref.target_plan_base if ref.target_plan else 0
                if (not movement and adjusted['ranks'] != base_boundary['ranks']
                        or movement > 0 and adjusted_center < historical_center
                        or movement < 0 and adjusted_center > historical_center):
                    raise ValueError(f'学校边界与计划变动方向不一致：{ref.name}')
            for key in ('current', 'projected'):
                if scored[plan_key][key]['ranks'] != scored['historical_reference'][key]['ranks']:
                    raise ValueError('单独变动招生计划时学生位次发生变化')
        for count in counts:
            combined = scored[f'combined_{count}']
            for key in ('current', 'projected'):
                if combined[key]['ranks'] != scored[f'population_{count}'][key]['ranks']:
                    raise ValueError('招生计划反馈到了学生位次')
            for s in schools:
                name = s['school']
                if bounds_for_case[f'combined_{count}'][name]['percentiles'] != bounds_for_case['plan_only'][name]['percentiles']:
                    raise ValueError('招生计划变化在相对位次中被重复计算')
        comparison = compact(baseline)
        for scenario_key, row in scored.items():
            row['changes_from_reference'] = differences(scored['historical_reference'], row)
            if scenario_key == 'historical_reference':
                row['changes_from_production'] = differences(comparison, row)
        output.append(dict(case=case['case'], observed_score=case['observed_score'], frozen_at=case['run_at'],
                           data_cutoff_at=case['data_cutoff_at'], baseline_release_ids=context['reference']['release_ids'],
                           baseline_models=case['model_versions'], baseline_artifact=case['artifact_id'],
                           production=comparison, scenarios=scored))
    count_examples = []
    source_curve = PositionEngine(reference.rank_points)
    for score in (511, 530, 550, 580, 600, 633):
        source_rank = source_curve.estimate(score).rank
        count_examples.append(dict(score=score, historical_rank=source_rank,
            hypothetical_ranks={str(count): round(source_rank * count / reference.candidate_count) for count in counts}))
    for school, ref in zip(schools, reverse_plan_refs):
        school['reverse_scenario_plan'] = ref.target_plan
    return dict(cohort_year=year, historical_year=source_year, admission_unit=population_input['admission_unit'],
                historical_score_range=[reference.rank_points[-1][0], reference.rank_points[0][0]],
                historical_denominator=reference.candidate_count, historical_reference_version=package['version'],
                production_model_changed=False, precision_status='independent_evidence_pending',
                scenario_artifact=artifact, scenarios=scenarios, population_examples=count_examples,
                schools=schools, school_boundaries=school_boundaries,
                cases=output, verification={'production_replayed': len(output), 'scenario_replays': len(output) * len(scenarios),
                'school_plan_scenarios': dict(Counter('扩招' if s['scenario_plan'] > s['plan_2026'] else
                    '缩招' if s['scenario_plan'] < s['plan_2026'] else '持平' for s in schools if s['scenario_plan'] is not None))})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    docs = Path(__file__).resolve().parents[2] / 'docs'
    tests = docs / 'testing'
    cases = read(args.cases)['cases']
    if not cases:
        parser.error('至少提供一个已冻结考试')
    result = compare(cases, read(tests / 'phase-two-low-score-20261126/public-reference-v2.json'),
        read(tests / 'phase-two-2026-evidence-review-20261127/evidence-review.json'),
        read(tests / 'phase-two-outcomes-20261127/population-scenarios.json'),
        docs / 'business/evidence/phase2-20261125')
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')


if __name__ == '__main__':
    main()
