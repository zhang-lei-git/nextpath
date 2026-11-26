"""Reproduce the offline checks against publicly reported 2026 references."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from statistics import mean, median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.annual_distribution import AnnualDistributionProjection
from app.services.curve_calibration import fit_holdout, metrics, validate_curve
from app.services.position_engine import PositionEngine

ROOT = Path(__file__).resolve().parents[2]
RESEARCH = ROOT / 'docs/business/evidence/phase2-20261125'
BASELINE = ROOT / 'docs/internal/2026-school-baseline-frozen.json'
XHS_MATCHES = ROOT / 'docs/testing/phase-two-20261125/school-candidate-diagnostics.json'
MIN_SUPPORT = 2
COMPARABLE_SPREAD = 2
LARGE_CONFLICT = 5
XHS = 'https://www.xiaohongshu.com/explore/6acb48ed000000001a02940a'
ANCHOR_SCHOOLS = {
    '西北工业大学附属中学', '西安市铁一中学', '西安高新第一中学',
    '西安交通大学附属中学', '陕西师范大学附属中学',
}


def read(path):
    return json.loads(path.read_text())


def frozen_predictions(baseline):
    payload = {key: value for key, value in baseline.items() if key != 'snapshot_sha256'}
    digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    if baseline['snapshot_sha256'] != digest:
        raise ValueError('Frozen baseline content hash does not match')
    predictions = {}
    for prediction in baseline['schools']:
        name = prediction['school']
        if name in predictions:
            raise ValueError(f'Duplicate school in frozen baseline: {name}')
        predictions[name] = prediction
    return predictions


def evaluate_schools(research, baseline, xhs_matches):
    table = read(research / '2026-wechat-school-table.json')
    pilot = read(research / 'social-public-source-pilot.json')
    mapped = {row['matched_name']: row for row in read(research / '2026-plan-school-identity-review.json')
              if row['status'] == 'exact_name_and_ownership'}
    observations = defaultdict(list)

    def add(name, value, origin, url, row_number=None):
        observations[name].append(dict(source=origin, url=url, row=row_number, score=value))

    for item in table['rows']:
        add(item['school'], item['score'], table['publisher'], table['source_url'], item['row'])
    for source in (pilot['sources'][0], pilot['sources'][2]):
        for number, (name, value, *_) in enumerate(source['rows'], 1):
            add(name, value, source['publisher'], source['url'], number)
    for match in xhs_matches['pairs']:
        add(match['school'], match['reported'], '小红书图表', XHS)

    predictions = frozen_predictions(baseline)
    schools = []
    for name, sources in sorted(observations.items()):
        scores = [row['score'] for row in sources]
        if len({row['source'] for row in sources}) != len(sources):
            raise ValueError(f'Repeated source for {name}')
        low, high = min(scores), max(scores)
        spread = round(high - low, 3)
        identity = mapped.get(name)
        prediction = predictions.get(name)
        if spread >= LARGE_CONFLICT:
            decision = 'conflicting'
        elif not identity or not prediction:
            decision = 'identity_or_baseline_unmatched'
        elif len(sources) < MIN_SUPPORT:
            decision = 'single_source'
        elif spread > COMPARABLE_SPREAD:
            decision = 'wide_reference'
        else:
            decision = 'use_for_public_reference_diagnostic'
        row = dict(school=name, school_code=identity['matched_code'] if identity else None,
                   observed_range=[low, high], spread=spread, observations=sources, decision=decision,
                   potential_expert_case=decision == 'conflicting' and name in ANCHOR_SCHOOLS)
        if decision == 'use_for_public_reference_diagnostic':
            score = median(scores)
            predicted = prediction['predicted_score']
            score_range = prediction['predicted_score_range']
            row.update(reference_center=score, predicted_score=predicted, predicted_score_range=score_range,
                       historical_rank=prediction.get('historical_rank'),
                       error=round(predicted - score, 4), error_low=round(predicted - high, 4),
                       error_high=round(predicted - low, 4),
                       center_covered=bool(score_range and score_range[0] <= score <= score_range[1]),
                       any_source_covered=bool(score_range and low <= score_range[1] and high >= score_range[0]),
                       width=round(score_range[1] - score_range[0], 4) if score_range else None)
        schools.append(row)

    eligible = [row for row in schools if row['decision'] == 'use_for_public_reference_diagnostic']
    strata = {}
    for label, minimum, maximum in [('600及以上', 600, 640), ('570–599.9', 570, 600), ('570以下', 0, 570)]:
        rows = [row for row in eligible if minimum <= row['reference_center'] < maximum]
        strata[label] = school_metrics(rows)
    return dict(observations=sum(len(records) for records in observations.values()), distinct_school_labels=len(schools),
                multi_publisher=sum(len(items) > 1 for items in observations.values()),
                thresholds=dict(minimum_publishers=MIN_SUPPORT, comparison_spread=COMPARABLE_SPREAD,
                                material_conflict_spread=LARGE_CONFLICT),
                baseline_snapshot=baseline['snapshot_sha256'], metrics=school_metrics(eligible),
                strata=strata, decisions={state: sum(row['decision']==state for row in schools)
                                          for state in sorted({row['decision'] for row in schools})},
                expert_candidates=[r['school'] for r in schools if r['potential_expert_case']],
                comparison_note='两个发布者为筛选条件，彼此的原始数据链未核实。每校以观察值中位数计中心误差，使用完整观察范围做敏感性分析。',
                formal_verified_scores=0, formal_observed_ranks=0, rows=schools)


def school_metrics(rows):
    summary = metrics(rows, 'error')
    widths = [row['width'] for row in rows if row['width'] is not None]
    summary.update(interval_count=len(widths), center_covered=sum(r['center_covered'] for r in rows),
                   any_source_covered=sum(r['any_source_covered'] for r in rows),
                   average_interval_width=round(mean(widths), 2) if widths else None,
                   mae_lower_bound=round(mean(
                       0 if r['error_low'] <= 0 <= r['error_high'] else min(abs(r['error_low']), abs(r['error_high']))
                       for r in rows), 2) if rows else None,
                   mae_upper_bound=round(mean(
                       max(abs(r['error_low']), abs(r['error_high'])) for r in rows), 2) if rows else None)
    return summary


def evaluate_curve(research):
    legacy = {item['year']: item for item in read(research / 'legacy-reference-candidates.json')['curve_candidates']}
    audit = read(research / '2026-curve-public-crosscheck.json')
    evaluation = tuple((row['score'], row['rank']) for row in legacy[2026]['points'])
    historical = tuple((row['score'], row['rank']) for row in legacy[2025]['points'])
    denominators = [audit['legacy_reported_denominator'], audit['denominator_from_published_rounded_percentages']]
    old_warnings = validate_curve(historical, 820, legacy[2025]['totalRankBase'])
    for denominator in denominators:
        if validate_curve(evaluation, 640, denominator):
            raise ValueError('2026 working reference fails structural validation')
    by_score = dict(evaluation)
    if not all(by_score[row['score']] == row['cumulative'] for row in audit['observations']):
        raise ValueError('Cross-source distribution no longer agrees')
    table = read(research / '2026-wechat-school-table.json')
    rank_values = set(by_score.values())
    published_ranks = [r['reported_rank'] for r in table['rows'] if r['reported_rank']]
    model, points = fit_holdout(evaluation, target_year=2026, release_id='public-reference-2026', stride=10)
    projected_points = tuple((round(score * 640 / 820, 2), rank) for score, rank in historical)
    baseline = PositionEngine(projected_points)
    ranks = PositionEngine(model.anchors)
    rows = []
    for score, actual in points:
        prediction = ranks.estimate(score)
        old = baseline.estimate(score).rank
        rows.append(dict(score=score, reference_rank=actual, error=prediction.rank-actual,
                         interval_covered=prediction.rank_range[0] <= actual <= prediction.rank_range[1],
                         old_raw_rank_error=old-actual if old is not None else None))
    paired = [row for row in rows if row['old_raw_rank_error'] is not None]
    return dict(coverage=[evaluation[-1][0], evaluation[0][0]], population_estimates=denominators,
                max_percentile_difference_pp=round(max(abs(rank/denominators[0]-rank/denominators[1])*100
                                                       for _,rank in evaluation), 5),
                historical_2025_warnings=old_warnings, cross_read_points=len(audit['observations']),
                reported_school_ranks=len(published_ranks),
                school_ranks_equal_to_a_distribution_anchor=sum(rank in rank_values for rank in published_ranks),
                same_year_interpolation=dict(anchors=len(model.anchors), results=metrics(rows, 'error'),
                                             covered=sum(row['interval_covered'] for row in rows)),
                historical_raw_scaling=dict(
                    reference_overlap=len(paired), evaluation_points=len(rows),
                    results=metrics(paired, 'old_raw_rank_error'),
                    note='只按满分比例缩放分数，原始累计位次不做人口归一化，反映口径和模型的混合偏差。'),
                rows=rows)


def score_coordinate_sensitivity(schools, research):
    legacy = {row['year']: row for row in read(research / 'legacy-reference-candidates.json')['curve_candidates']}
    audit = read(research / '2026-curve-public-crosscheck.json')
    target_count = audit['denominator_from_published_rounded_percentages']
    curve = AnnualDistributionProjection(
        region=audit['admission_unit'], target_year=2026, reference_year=2026,
        model_version='observed-reference', target_full_mark=640, candidate_count=target_count,
        points=tuple((point['score'], point['rank']) for point in legacy[2026]['points']),
    )
    scenarios = []
    for historical_population in (73783, 75850):
        pairs = []
        for row in schools:
            if row.get('historical_rank') is None:
                continue
            score = curve.score_for_percentile(row['historical_rank'] / historical_population * 100)
            if score is None:
                continue
            pairs.append({'school': row['school'], 'score': score, 'baseline_error': row['error'],
                          'mapped_error': round(score - row['reference_center'], 4)})
        scenarios.append({'historical_population_assumption': historical_population,
                          'baseline_on_same_rows': metrics(pairs, 'baseline_error'),
                          'observed_curve_mapping': metrics(pairs, 'mapped_error'), 'pairs': pairs})
    return {'note': '把网上两个2025规模线索当作敏感性情景，并使用2026出分后分段表重新换算历史位次；用于定位误差，不能用于考前评价或模型启用。',
            'scenarios': scenarios}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    school = evaluate_schools(RESEARCH, read(BASELINE), read(XHS_MATCHES))
    result = dict(status='offline_public_reference_evaluation', school=school, curve=evaluate_curve(RESEARCH),
                  score_coordinate_sensitivity=score_coordinate_sensitivity(school['rows'], RESEARCH))
    encoded = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
    if args.output:
        args.output.write_text(encoded)
    else:
        print(encoded, end='')


if __name__ == '__main__':
    main()
