from pathlib import Path
from runpy import run_path

import pytest

SCRIPT = run_path(str(Path(__file__).parents[1] / 'scripts/evaluate_phase_two_public_references.py'))


def test_cross_source_school_diagnostic_excludes_material_conflicts_and_sparse_evidence():
    read = SCRIPT['read']
    source = SCRIPT['RESEARCH']
    baseline = read(SCRIPT['BASELINE'])
    result = SCRIPT['evaluate_schools'](source, baseline, read(SCRIPT['XHS_MATCHES']))
    rows = {row['school']: row for row in result['rows']}
    anchor = rows['西北工业大学附属中学']
    assert anchor['observed_range'] == [604, 623.7]
    assert anchor['decision'] == 'conflicting'
    assert 'error' not in anchor
    eligible = [row for row in rows.values() if 'error' in row]
    assert len(eligible) == result['metrics']['samples'] == 39
    assert all(row['school_code'] and len(row['observations']) >= 2 for row in eligible)
    assert all(row['spread'] <= 2 for row in eligible)
    assert result['metrics']['any_source_covered'] == 0
    assert result['formal_observed_ranks'] == 0
    baseline['cutoff'] = '2026-12-31'
    with pytest.raises(ValueError, match='content hash'):
        SCRIPT['frozen_predictions'](baseline)


def test_curve_diagnostic_keeps_anchor_and_holdout_rows_separate():
    result = SCRIPT['evaluate_curve'](SCRIPT['RESEARCH'])
    assert result['cross_read_points'] == 57
    assert result['same_year_interpolation']['anchors'] + len(result['rows']) == 123
    assert result['historical_raw_scaling']['reference_overlap'] < len(result['rows'])
    assert result['reported_school_ranks'] == result['school_ranks_equal_to_a_distribution_anchor'] == 103
    assert result['max_percentile_difference_pp'] < 0.004


def test_coordinate_sensitivity_compares_the_same_schools_under_both_population_assumptions():
    read = SCRIPT['read']
    source = SCRIPT['RESEARCH']
    result = SCRIPT['evaluate_schools'](source, read(SCRIPT['BASELINE']), read(SCRIPT['XHS_MATCHES']))
    sensitivity = SCRIPT['score_coordinate_sensitivity'](result['rows'], source)
    for scenario in sensitivity['scenarios']:
        assert scenario['baseline_on_same_rows']['samples'] == scenario['observed_curve_mapping']['samples'] == 39
        assert scenario['baseline_on_same_rows']['mae'] == result['metrics']['mae']
        assert scenario['observed_curve_mapping']['mae'] < 4
