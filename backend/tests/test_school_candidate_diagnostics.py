import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "candidate_diagnostics", Path(__file__).parents[1] / "scripts/diagnose_school_candidates.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_snippets_never_become_formal_rank_or_score_metrics():
    baseline = {"input_quality": ["bad denominator"], "schools": [
        {"school": "甲校", "predicted_score": 600, "predicted_rank": 1000, "predicted_score_range": [598, 602]},
        {"school": "乙校", "predicted_score": 590, "predicted_rank": 2000, "predicted_score_range": [588, 592]},
    ]}
    evidence = {"sources": {"s": {"source_url": "https://example.com"}}, "candidates": [
        {"school": "甲校", "score": 610, "article_approximate_rank": 1200, "source_id": "s"},
        {"school": "乙校", "score": 602, "article_approximate_rank": 2200, "source_id": "s", "risks": ["conflicting_score"]},
    ]}
    result = module.diagnose(baseline, evidence)
    assert result["formal_verified_score_samples"] == 0
    assert result["formal_observed_rank_samples"] == 0
    assert result["candidate_source_count"] == 1
    assert result["candidate_score_differences"]["mae"] == 11
    assert result["screened_candidate_score_differences"]["samples"] == 1
    assert result["same_year_offset_diagnostic"]["fitted_offset"] == 11
    assert result["same_year_offset_diagnostic"]["leave_one_school_out"]["mae"] == 2
    assert result["rows"][0]["observed_actual_rank"] is None


def test_duplicate_school_baselines_are_not_fuzzy_matched():
    baseline = {"schools": [{"school": "甲校"}, {"school": "甲校"}]}
    evidence = {"sources": {}, "candidates": [{"school": "甲校", "score": 600}]}
    result = module.diagnose(baseline, evidence)
    assert result["matched_candidates"] == 0
    assert result["same_year_offset_diagnostic"]["fitted_offset"] is None
