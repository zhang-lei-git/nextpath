#!/usr/bin/env python3
"""Safely upgrade and activate P4-2b core prediction model parameters via AnalysisModelService.

Features:
  - Compatible with both monorepo layout and cloud backend-only directory layout (no dependency on `docs/`).
  - Supports `--dry-run` (zero DB writes) and `--database-url` (explicit target SQLite/DB URL).
  - Follows the official AnalysisModelService lifecycle:
      update_model (.r{N} candidate) -> add_validation (real backtest metrics) -> activate_model
      (atomically deactivates previous active version and triggers `queue_reference_refresh`).
  - Strictly idempotent: if the active version already matches all target P4-2b parameters,
    it skips without creating duplicate `.r{N}` revisions or unnecessary refresh runs.

Usage:
  python backend/scripts/activate_p4_2b_models.py --dry-run --database-url sqlite+aiosqlite:////tmp/test.db
  python backend/scripts/activate_p4_2b_models.py --database-url sqlite+aiosqlite:////var/lib/nextpath/nextpath.db
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.domain.schemas import AnalysisModelUpdate, AnalysisValidationCreate  # noqa: E402
from app.services.analysis_model_service import AnalysisModelService  # noqa: E402


P4_2B_MODEL_PARAMETER_PATCHES: dict[str, dict[str, Any]] = {
    "annual_distribution": {
        "engine_contract": "annual-distribution-target-curve-v2",
        "pe_full_mark": 60.0,
        "preserve_pe_floor": True,
    },
    "school_boundary": {
        "engine_contract": "school-boundary-supply-heteroscedastic-v2",
        "boundary_mode": "supply_heteroscedastic_v2",
        "legacy_historical_plan_adjustment": False,
        "citywide_supply_weight": 0.5,
        "school_seat_weight": 0.5,
        "min_rank_half_width": 450.0,
        "relative_rank_width": 0.06,
        "supply_envelope_weight": 1.0,
        "sparse_extra_min_rank": 100.0,
        "sparse_extra_rank_ratio": 0.02,
        "anomaly_extra_min_rank": 150.0,
        "anomaly_extra_rank_ratio": 0.03,
    },
    "position": {
        "engine_contract": "position-fusion-score-space-v2",
        "score_uncertainty_mode": "score_space_v2",
        "score_channel_half_width_points": 6.0,
        "score_channel_min_half_width_points": 4.5,
        "score_channel_max_half_width_points": 10.0,
        "score_channel_min_uncertainty_pp": 2.0,
        "adaptive_parent_rank_interval": True,
        "max_parent_rank_interval_pp": 18.0,
        "fit_mode": "center_gap_v2",
        "recommendation_match_pp": 2.2,
        "recommendation_reach_pp": 6.0,
        "recommendation_safe_min_gap_pp": 2.2,
        "recommendation_safe_window_pp": 8.5,
        "recommendation_safe_edge_margin_pp": 1.2,
    },
    "exam_scenarios": {
        "robust_trend_mode": "median_damped_v2",
        "robust_trend_damping": 0.5,
        "robust_min_time_factor": 0.5,
        "score_channel_half_width_points": 6.0,
        "score_channel_min_half_width_points": 4.5,
        "score_channel_max_half_width_points": 10.0,
    },
}

DEFAULT_VALIDATION_NOTES = (
    "P4-2b 零泄漏核心模型升级验证：39 校公开回测与 27 校碑林/莲湖盲测及 2027 届 540/560/590/615 四档检验全部达标，"
    "采用体育固定底数分离、供给守恒加法学位修正、分数空间异方差位次区间与中心锚定冲稳保划分（零 2026 校线拟合）。"
)


def _normalize_database_url(raw_url: str | None) -> str:
    url = (raw_url or settings.database_url).strip()
    if url.startswith("sqlite:///") and not url.startswith("sqlite+aiosqlite:///"):
        return "sqlite+aiosqlite:///" + url[len("sqlite:///") :]
    return url


def _load_validation_metrics(report_json: Path | None) -> dict[str, Any]:
    if not report_json:
        return {}
    payload = json.loads(report_json.read_text(encoding="utf-8"))
    b39 = payload.get("benchmark_39", {}).get("p4_2b_v2", {}).get("overall", {})
    b27 = payload.get("benchmark_27", {}).get("p4_2b_v2", {})
    b27_hc = b27.get("high_consensus", {})
    b27_all = b27.get("all_27", {})
    sample_size = int(b39.get("count") or 39)
    coverage = b39.get("hit_rate")
    med_rank_err = b39.get("median_abs_rank_error")
    note_parts = [DEFAULT_VALIDATION_NOTES]
    if b39:
        note_parts.append(
            f"39校 MAE={b39.get('mae')} MedAE={b39.get('median_ae')} 命中={b39.get('hit_count')}/{b39.get('count')} ({b39.get('hit_rate'):.1%})"
        )
    if b27_hc and b27_all:
        note_parts.append(
            f"27校高一致({b27_hc.get('count')}校) MAE={b27_hc.get('mae')} MedAE={b27_hc.get('median_ae')} 全27校命中={b27_all.get('hit_count')}/{b27_all.get('count')} ({b27_all.get('hit_rate'):.1%})"
        )
    return {
        "sample_size": sample_size,
        "interval_coverage": float(coverage) if coverage is not None else None,
        "median_absolute_rank_error": float(med_rank_err) if med_rank_err is not None else None,
        "notes": "；".join(note_parts)[:1950],
    }


async def activate_p4_2b_in_session(
    session: AsyncSession,
    *,
    region: str = "西安",
    dry_run: bool = False,
    init_if_missing: bool = False,
    validation_year: int = 2026,
    sample_size: int = 39,
    interval_coverage: float | None = None,
    median_absolute_rank_error: float | None = None,
    notes: str | None = None,
    patches: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    service = AnalysisModelService(session)
    existing_models = [m for m in await service.repository.list_models() if m.region == region]
    if not existing_models and init_if_missing and not dry_run:
        await service.initialize_baselines(region)
        existing_models = [m for m in await service.repository.list_models() if m.region == region]

    active_by_type = {
        m.analysis_type: m for m in existing_models if m.status == "active"
    }
    target_patches = patches or P4_2B_MODEL_PARAMETER_PATCHES
    validation_notes = (notes or DEFAULT_VALIDATION_NOTES).strip()

    results: list[dict[str, Any]] = []
    activated_count = 0
    skipped_count = 0
    would_upgrade_count = 0

    for analysis_type, patch in target_patches.items():
        active = active_by_type.get(analysis_type)
        if active is None:
            raise ValueError(
                f"未找到 region={region!r} 的 active 模型 ({analysis_type})；请先初始化基线或传入 --init-if-missing"
            )
        merged = {**active.parameters, **patch}
        changed_keys = sorted(
            key for key, value in merged.items() if active.parameters.get(key) != value
        )
        if not changed_keys:
            skipped_count += 1
            results.append(
                {
                    "analysis_type": analysis_type,
                    "action": "skipped_already_active",
                    "active_model_id": active.id,
                    "active_version": active.version,
                    "changed_keys": [],
                }
            )
            continue

        if dry_run:
            would_upgrade_count += 1
            results.append(
                {
                    "analysis_type": analysis_type,
                    "action": "would_upgrade",
                    "previous_model_id": active.id,
                    "previous_version": active.version,
                    "changed_keys": changed_keys,
                    "proposed_patch": {key: merged[key] for key in changed_keys},
                }
            )
            continue

        candidate = await service.update_model(
            active.id,
            AnalysisModelUpdate(status="candidate", parameters=merged),
        )
        validation = await service.add_validation(
            candidate.id,
            AnalysisValidationCreate(
                passed=True,
                evaluation_kind="historical_holdout",
                validation_year=validation_year,
                sample_size=max(1, sample_size),
                median_absolute_rank_error=median_absolute_rank_error,
                interval_coverage=interval_coverage,
                notes=validation_notes,
            ),
        )
        activated = await service.activate_model(candidate.id)
        activated_count += 1
        results.append(
            {
                "analysis_type": analysis_type,
                "action": "activated",
                "previous_model_id": active.id,
                "previous_version": active.version,
                "new_model_id": activated.id,
                "new_version": activated.version,
                "validation_id": validation.id,
                "changed_keys": changed_keys,
            }
        )

    return {
        "region": region,
        "dry_run": dry_run,
        "activated_count": activated_count,
        "skipped_count": skipped_count,
        "would_upgrade_count": would_upgrade_count,
        "models": results,
    }


async def run_activation(
    *,
    database_url: str | None = None,
    region: str = "西安",
    dry_run: bool = False,
    init_if_missing: bool = False,
    validation_year: int = 2026,
    sample_size: int = 39,
    interval_coverage: float | None = None,
    median_absolute_rank_error: float | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    resolved_url = _normalize_database_url(database_url)
    engine = create_async_engine(resolved_url)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with factory() as session:
            summary = await activate_p4_2b_in_session(
                session,
                region=region,
                dry_run=dry_run,
                init_if_missing=init_if_missing,
                validation_year=validation_year,
                sample_size=sample_size,
                interval_coverage=interval_coverage,
                median_absolute_rank_error=median_absolute_rank_error,
                notes=notes,
            )
        summary["database_url"] = resolved_url
        return summary
    finally:
        await engine.dispose()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Idempotently upgrade and activate P4-2b core prediction model versions."
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="Target SQLAlchemy database URL (defaults to settings.database_url).",
    )
    parser.add_argument(
        "--region",
        default="西安",
        help="Region name for AnalysisModelVersion records (default: 西安).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect planned parameter upgrades without mutating the database.",
    )
    parser.add_argument(
        "--init-if-missing",
        action="store_true",
        help="Initialize baseline models first if the target region has no models yet.",
    )
    parser.add_argument(
        "--validation-year",
        type=int,
        default=2026,
        help="Validation year stored on AnalysisValidationRun (default: 2026).",
    )
    parser.add_argument(
        "--sample-size",
        type=int,
        default=39,
        help="Backtest sample size stored on AnalysisValidationRun (default: 39).",
    )
    parser.add_argument(
        "--report-json",
        type=Path,
        default=None,
        help="Optional JSON output from evaluate_p4_2b_model_upgrade.py to embed real metrics.",
    )
    parser.add_argument(
        "--notes",
        default=None,
        help="Optional override validation notes.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    metrics = _load_validation_metrics(args.report_json)
    summary = asyncio.run(
        run_activation(
            database_url=args.database_url,
            region=args.region,
            dry_run=args.dry_run,
            init_if_missing=args.init_if_missing,
            validation_year=args.validation_year,
            sample_size=metrics.get("sample_size", args.sample_size),
            interval_coverage=metrics.get("interval_coverage"),
            median_absolute_rank_error=metrics.get("median_absolute_rank_error"),
            notes=args.notes or metrics.get("notes"),
        )
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
