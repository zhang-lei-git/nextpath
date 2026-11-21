"""Offline diagnostics for unverified observations; never publishes parameters.

Approximate ranks in article summaries are not observed admission ranks. A
same-year offset experiment diagnoses residuals, not future forecast accuracy.
"""
import argparse
import json
import math
import statistics
from pathlib import Path


def summarize(errors):
    return {
        "samples": len(errors),
        "mae": round(statistics.mean(abs(x) for x in errors), 3) if errors else None,
        "bias": round(statistics.mean(errors), 3) if errors else None,
        "rmse": round(math.sqrt(statistics.mean(x * x for x in errors)), 3) if errors else None,
    }


def diagnose(baseline, evidence):
    by_name = {}
    for prediction in baseline["schools"]:
        by_name.setdefault(prediction["school"], []).append(prediction)
    rows = []
    for candidate in evidence["candidates"]:
        matches = by_name.get(candidate["school"], [])
        if len(matches) != 1:
            continue
        prediction = matches[0]
        if prediction.get("predicted_score") is None:
            continue
        error = prediction["predicted_score"] - candidate["score"]
        interval = prediction.get("predicted_score_range")
        risks = list(candidate.get("risks", []))
        source = evidence["sources"][candidate["source_id"]]
        risks.extend(["unverified_search_snippet", "campus_batch_admission_type_unaligned"])
        row = {
            "school": candidate["school"],
            "source_id": candidate["source_id"],
            "source_url": source["source_url"],
            "predicted_score": prediction["predicted_score"],
            "candidate_score": candidate["score"],
            "score_difference": round(error, 3),
            "predicted_score_range": interval,
            "candidate_in_score_range": interval[0] <= candidate["score"] <= interval[1] if interval else None,
            "predicted_rank": prediction.get("predicted_rank"),
            "article_approximate_rank": candidate.get("article_approximate_rank"),
            "observed_actual_rank": None,
            "risks": risks,
        }
        rows.append(row)
    errors = [r["score_difference"] for r in rows]
    # Remove known conflicts/scope ambiguity, without promoting remaining snippets
    # to reviewed evidence or independent sources.
    screened = [r for r in rows if not any(x in r["risks"] for x in ("conflicting_score", "region_scope_unverified"))]
    screened_errors = [r["score_difference"] for r in screened]
    shift_grid = [{"target_score_shift": shift, **summarize([e + shift for e in errors])}
                  for shift in (0, 5, 10, 11, 12, 15)]
    loo_errors = [e - statistics.mean(errors[:i] + errors[i + 1:]) for i, e in enumerate(errors)] if len(errors) > 1 else []
    return {
        "status": "diagnostic_only_not_approved",
        "baseline_sha256": baseline.get("snapshot_sha256"),
        "baseline_input_quality": baseline.get("input_quality", []),
        "formal_verified_score_samples": 0,
        "formal_observed_rank_samples": 0,
        "matched_candidates": len(rows),
        "unmatched_candidates": len(evidence["candidates"]) - len(rows),
        "candidate_source_count": len({r["source_id"] for r in rows}),
        "candidate_score_differences": summarize(errors),
        "screened_candidate_score_differences": summarize(screened_errors),
        "candidate_interval_coverage": {
            "covered": sum(r["candidate_in_score_range"] is True for r in rows),
            "samples": sum(r["candidate_in_score_range"] is not None for r in rows),
        },
        "same_year_offset_diagnostic": {
            "grid": shift_grid,
            "fitted_offset": round(-statistics.mean(errors), 3) if errors else None,
            "leave_one_school_out": summarize(loo_errors),
            "warning": "同年、同汇总来源、仅头部分段；留一学校不等于独立年度验证，禁止直接用于发布参数。",
        },
        "parameter_identifiability": {
            "year_decay": "当前每校仅一年输入，无法辨识；改变衰减不改变加权中心。",
            "plan_elasticity": "冻结输入未传入学校招生计划，系数不产生影响，无法验证。",
            "candidate_count_multiplier": "需独立核实同招生单元人数；不能用学校摘要排名反推人数。",
            "target_score_shift": "可诊断分数系统偏差；需分段与跨年验证，不能全分段统一加分。",
            "minimum_boundary_width_pp": "区间覆盖偏低；先纠正中心及数据口径，再验证区间，不能靠扩大区间掩盖偏差。",
        },
        "rows": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--evidence", required=True)
    args = parser.parse_args()
    print(json.dumps(diagnose(json.loads(Path(args.baseline).read_text()),
                              json.loads(Path(args.evidence).read_text())), ensure_ascii=False, indent=2))
