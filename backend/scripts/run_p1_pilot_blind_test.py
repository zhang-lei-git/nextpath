#!/usr/bin/env python3
"""Reproducible CLI runner for P1-2 pilot ingestion, Evaluation A stress test, and Evaluation B blind test.

Runs strictly inside an isolated temporary SQLite database (never touches `backend/var`).

Usage:
  backend/.venv/bin/python backend/scripts/run_p1_pilot_blind_test.py \
    --report docs/testing/p1-2-pilot-blind-test-report.md
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys


REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.evidence_calibration.pilot_blind_test import (  # noqa: E402
    render_pilot_markdown_report,
    run_full_pilot_pipeline,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run P1-2 Beilin/Lianhu 27-school pilot calibration & strict masked-2026 blind test."
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=None,
        help="Optional output path for Markdown diagnostic report (e.g. docs/testing/p1-2-pilot-blind-test-report.md).",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Optional output path for full machine-readable JSON results.",
    )
    parser.add_argument(
        "--no-alembic",
        action="store_true",
        help="Use SQLAlchemy metadata.create_all instead of Alembic upgrade head in isolated SQLite.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    result = asyncio.run(
        run_full_pilot_pipeline(
            repo_root=REPO_ROOT,
            use_alembic=not args.no_alembic,
        )
    )

    if args.report is not None:
        report_path = args.report if args.report.is_absolute() else (REPO_ROOT / args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(render_pilot_markdown_report(result), encoding="utf-8")

    if args.json_out is not None:
        json_path = args.json_out if args.json_out.is_absolute() else (REPO_ROOT / args.json_out)
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    ev_a = result["evaluation_a"]
    stress = ev_a["adversarial_stress_metrics"]
    ev_b = result["evaluation_b"]
    b_hc = ev_b["high_consensus_benchmark_summary"]
    b_all = ev_b["all_27_schools_summary"]

    summary = {
        "pilot_schools": ev_a["total_pilot_schools"],
        "real_raw_evidence_ingested": ev_a["total_real_raw_evidence_ingested"],
        "eval_a": {
            "grade_distribution": ev_a["grade_distribution"],
            "conflict_distribution": ev_a["conflict_distribution"],
            "repost_and_agency_combined_rate": stress["repost_and_agency_combined_rate"],
            "overall_noise_filtering_rate": stress["overall_noise_filtering_rate"],
            "l4_leakage_to_ab_count": stress["l4_leakage_to_ab_count"],
            "safety_anchor_interception_rate": ev_a["safety_anchor_interception_rate"],
        },
        "eval_b": {
            "zero_leakage_verified": ev_b["zero_leakage_verified"],
            "high_consensus_count": b_hc["count"],
            "high_consensus_hit_rate": b_hc["interval_hit_rate"],
            "high_consensus_median_ae_score": b_hc["median_ae_score"],
            "high_consensus_mae_score": b_hc["mae_score"],
            "high_consensus_median_ae_percentile_pp": b_hc["median_ae_percentile_pp"],
            "all_27_hit_rate": b_all["interval_hit_rate"],
            "all_27_median_ae_score": b_all["median_ae_score"],
            "all_27_mae_score": b_all["mae_score"],
        },
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
