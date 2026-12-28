"""Comprehensive isolated test suite for P4-2b core prediction model zero-leakage upgrade.

Covers:
  1. Unit tests for all 4 upgraded core files (PE-floor separation & score_range_for_score_band,
     supply_heteroscedastic_v2 additive seats + heteroscedastic width, score_space_v2 anti-left-truncation,
     center_gap_v2 _school_fit, adaptive _range_usable with explicit override, median_damped_v2 trend).
  2. AnalysisModelService v2 parameter validation (422 on invalid modes/ranges/types).
  3. Zero-leakage 39-school & 27-school blind backtest threshold assertions.
  4. Miniprogram 2027 4-score (540/560/590/615) end-to-end assertions (range_usable, width, no inversion/gap).
  5. Historical AnalysisRun isolated replay compatibility + activate_p4_2b_models.py dry-run, idempotency,
     and rollback verification (strictly inside tmp_path SQLite DBs; never touches backend/var).
"""

from __future__ import annotations

import asyncio
from datetime import date
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from activate_p4_2b_models import (  # noqa: E402
    P4_2B_MODEL_PARAMETER_PATCHES,
    activate_p4_2b_in_session,
    run_activation,
)
from evaluate_p4_2b_model_upgrade import (  # noqa: E402
    V2_ANNUAL_PARAMS,
    V2_BOUNDARY_PARAMS,
    V2_POSITION_PARAMS,
    evaluate_27_schools_blind,
    evaluate_39_schools,
    evaluate_miniprogram_4_scores,
)

from app.domain.models import AnalysisModelVersion, AnalysisValidationRun, Base  # noqa: E402
from app.domain.schemas import AnalysisModelUpdate, AnalysisValidationCreate  # noqa: E402
from app.services.analysis_model_service import (  # noqa: E402
    AnalysisModelService,
    DEFAULT_ANNUAL_DISTRIBUTION_PARAMETERS,
    DEFAULT_POSITION_PARAMETERS,
    DEFAULT_SCHOOL_BOUNDARY_PARAMETERS,
)
from app.services.annual_distribution import AnnualDistributionModel, AnnualDistributionProjection  # noqa: E402
from app.services.model_artifacts import capture_artifact, replay, replay_context  # noqa: E402
from app.services.position_fusion import PositionFusionEngine  # noqa: E402
from app.services.prediction import (  # noqa: E402
    BaselinePredictionEngine,
    FORECAST_CONTRACT,
    PredictionInput,
)
from app.services.published_reference_data import PublishedReferenceData, PublishedSchoolReference  # noqa: E402
from app.services.school_boundary import SchoolAdmissionObservation, SchoolBoundaryModel  # noqa: E402


# ---------------------------------------------------------------------------
# 1. Core Algorithm Unit Tests (All 4 Files)
# ---------------------------------------------------------------------------


def test_annual_distribution_pe_floor_separation_and_score_band() -> None:
    historical_points = ((820.0, 1), (780.0, 2000), (700.0, 15000), (610.0, 49900))
    v1_curve = AnnualDistributionModel().project(
        region="西安",
        target_year=2026,
        reference_year=2025,
        historical_points=historical_points,
        historical_full_mark=820.0,
        historical_candidate_count=49900,
        target_full_mark=640.0,
        target_candidate_count=49900,
    )
    v2_curve = AnnualDistributionModel({"pe_full_mark": 60.0, "preserve_pe_floor": True}).project(
        region="西安",
        target_year=2026,
        reference_year=2025,
        historical_points=historical_points,
        historical_full_mark=820.0,
        historical_candidate_count=49900,
        target_full_mark=640.0,
        target_candidate_count=49900,
    )
    assert v1_curve is not None and v2_curve is not None
    # Top mark stays at 640 while lower scores preserve the 60-point PE floor instead of compressing it
    assert v2_curve.points[0] == (640.0, 1)
    assert v2_curve.points[2][0] == round(60.0 + (700.0 - 60.0) / 760.0 * 580.0, 2)
    assert v2_curve.points[2][0] > v1_curve.points[2][0]
    assert v2_curve.points[3][0] > v1_curve.points[3][0]

    # score_range_for_score_band produces natural heteroscedastic rank bands
    nonlinear = AnnualDistributionProjection(
        region="西安",
        target_year=2027,
        reference_year=2026,
        model_version="v2-test",
        target_full_mark=640.0,
        candidate_count=80547,
        points=((633.0, 50), (621.0, 1845), (615.0, 3690), (609.0, 6062), (596.0, 12289), (590.0, 15419), (584.0, 18589)),
    )
    top_band = nonlinear.score_range_for_score_band(615.0, 6.0)
    mid_band = nonlinear.score_range_for_score_band(590.0, 6.0)
    assert top_band == (1845, 6062)
    assert mid_band == (12289, 18589)
    assert (top_band[1] - top_band[0]) < (mid_band[1] - mid_band[0])
    # Clamps smoothly near the upper curve edge without returning None when center is in range
    near_top = nonlinear.score_range_for_score_band(630.0, 6.0)
    assert near_top is not None and near_top[0] == 50
    # Out-of-curve score still returns None
    assert nonlinear.score_range_for_score_band(500.0, 6.0) is None


def test_school_boundary_supply_heteroscedastic_v2_physics() -> None:
    v1 = SchoolBoundaryModel(DEFAULT_SCHOOL_BOUNDARY_PARAMETERS)
    v2 = SchoolBoundaryModel(V2_BOUNDARY_PARAMS)

    # Low-rank school (+35 seats on 350 = +10% plan growth):
    # v1 multiplicative elasticity pushes center by ~2,800 ranks, while v2 additive seat shift moves ~17.5 ranks!
    obs_low_base = SchoolAdmissionObservation("保底校", 2025, 40000, 80547, target_plan=350, target_plan_base=350)
    obs_low_plus35 = SchoolAdmissionObservation("保底校", 2025, 40000, 80547, target_plan=385, target_plan_base=350)
    v1_base = v1.estimate("保底校", (obs_low_base,), 80547)
    v1_plus = v1.estimate("保底校", (obs_low_plus35,), 80547)
    v2_base = v2.estimate("保底校", (obs_low_base,), 80547)
    v2_plus = v2.estimate("保底校", (obs_low_plus35,), 80547)
    assert v1_base and v1_plus and v2_base and v2_plus
    v1_shift = sum(v1_plus.rank_range) / 2 - sum(v1_base.rank_range) / 2
    v2_shift = sum(v2_plus.rank_range) / 2 - sum(v2_base.rank_range) / 2
    assert v1_shift > 2000
    assert 10 <= v2_shift <= 30

    # Heteroscedastic width: top school (rank 1500) is much tighter than bottom school (rank 35000)
    obs_top = SchoolAdmissionObservation("头部校", 2025, 1500, 80547, citywide_plan_ratio=1.1355)
    obs_bot = SchoolAdmissionObservation("保底校", 2025, 35000, 80547, citywide_plan_ratio=1.1355)
    b_top = v2.estimate("头部校", (obs_top,), 80547)
    b_bot = v2.estimate("保底校", (obs_bot,), 80547)
    assert b_top and b_bot
    top_width = b_top.rank_range[1] - b_top.rank_range[0]
    bot_width = b_bot.rank_range[1] - b_bot.rank_range[0]
    assert top_width < 1600
    assert bot_width > top_width * 3

    # Multi-source interval (rank_low, rank_high) widens boundary compared to single point
    obs_spread = SchoolAdmissionObservation(
        "多源校", 2025, 10000, 80547, rank_low=9200, rank_high=10800, citywide_plan_ratio=1.10
    )
    obs_point = SchoolAdmissionObservation("多源校", 2025, 10000, 80547, citywide_plan_ratio=1.10)
    b_spread = v2.estimate("多源校", (obs_spread,), 80547)
    b_point = v2.estimate("多源校", (obs_point,), 80547)
    assert b_spread and b_point
    assert (b_spread.rank_range[1] - b_spread.rank_range[0]) > (b_point.rank_range[1] - b_point.rank_range[0])


def test_position_fusion_score_space_v2_eliminates_left_truncation_bias() -> None:
    # 615 score: true rank 3690 / 80547 = 4.58%, natural ±6pt band = (2.29%, 7.53%)
    v1_fusion = PositionFusionEngine(DEFAULT_POSITION_PARAMETERS)
    v1_ch = v1_fusion.score_channel((4.58, 4.58), junior_school=None, assessment_stage=None, apply_difficulty=False)
    assert v1_ch is not None
    # Left-clamped at 0.1% and extends to 12.58% -> midpoint biased up to 6.34% (+1,417 ranks)!
    assert v1_ch.percentile_range == (0.1, 12.58)
    assert round((v1_ch.percentile_range[0] + v1_ch.percentile_range[1]) / 2, 2) == 6.34

    v2_fusion = PositionFusionEngine(V2_POSITION_PARAMS)
    v2_ch = v2_fusion.score_channel(
        (2.29, 7.53),
        junior_school=None,
        assessment_stage=None,
        apply_difficulty=False,
        center_override=4.58,
    )
    assert v2_ch is not None
    fused = v2_fusion.fuse(v2_ch, None)
    assert fused.percentile_range == (2.29, 7.53)
    assert fused.center == 4.58


def test_prediction_center_gap_v2_range_usable_and_robust_trend() -> None:
    assert FORECAST_CONTRACT == "two-groups-score-rank-v11"
    assert BaselinePredictionEngine.version == "historical-preexam-2026.5"

    # center_gap_v2 uses true student_center and prevents inversion
    v2_engine = BaselinePredictionEngine(position_parameters=V2_POSITION_PARAMS)
    axis = 80547
    student_range = (1845, 6065)
    true_center = 3690
    assert v2_engine._school_fit(student_range, (700, 1700), axis, student_center=true_center)[0] == "reach"
    assert v2_engine._school_fit(student_range, (2900, 4000), axis, student_center=true_center)[0] == "match"
    assert v2_engine._school_fit(student_range, (5500, 6700), axis, student_center=true_center)[0] == "safe"
    assert v2_engine._school_fit(student_range, (25000, 28000), axis, student_center=true_center) is None

    # Adaptive _range_usable scales with candidate_count while honoring explicit max_parent_rank_interval override
    assert v2_engine._range_usable((15.0, 27.0), (12082, 21748), 80547) is True
    strict_override = BaselinePredictionEngine(
        position_parameters={**V2_POSITION_PARAMS, "max_parent_rank_interval": 3000}
    )
    assert strict_override._range_usable((15.0, 27.0), (12082, 21748), 80547) is False

    # robust_trend_mode = "median_damped_v2" resists single hard-paper drop (e.g. 五模 crash)
    v1_eng = BaselinePredictionEngine()
    inp_crash = PredictionInput(
        total_score=520.0,
        total_full_mark=640.0,
        physical_score=60.0,
        score_includes_pe=True,
        class_rank=None,
        target_school=None,
        analysis_year=2027,
        analysis_date=date(2027, 5, 1),
        score_history=(
            (580.0, 640.0, 2027, 60.0, True),
            (585.0, 640.0, 2027, 60.0, True),
            (520.0, 640.0, 2027, 60.0, True),
        ),
    )
    v1_proj = v1_eng.predict(inp_crash).reasonable_projection.total_range
    v2_proj = v2_engine.predict(inp_crash).reasonable_projection.total_range
    # Weighted median anchor stays near 580 instead of diving below 520!
    assert sum(v2_proj) / 2 > sum(v1_proj) / 2 + 40.0
    assert 560.0 <= sum(v2_proj) / 2 <= 590.0


# ---------------------------------------------------------------------------
# 2. AnalysisModelService v2 Parameter Validation Tests
# ---------------------------------------------------------------------------


def test_analysis_model_service_validates_v2_parameters(monkeypatch) -> None:
    service = AnalysisModelService(None)

    async def fake_model(model_id: str):
        kind = model_id
        defaults = {
            "annual_distribution": DEFAULT_ANNUAL_DISTRIBUTION_PARAMETERS,
            "school_boundary": DEFAULT_SCHOOL_BOUNDARY_PARAMETERS,
            "position": DEFAULT_POSITION_PARAMETERS,
        }
        return SimpleNamespace(
            id=model_id,
            name=model_id,
            version=f"{model_id}-v1",
            region="西安",
            analysis_type=kind,
            status="active",
            parameters=defaults[kind],
            quality_metrics={},
        )

    monkeypatch.setattr(service.repository, "model_by_id", fake_model)

    invalid_cases = [
        ("annual_distribution", {"preserve_pe_floor": "yes"}),
        ("annual_distribution", {"pe_full_mark": -5}),
        ("annual_distribution", {"pe_full_mark": 250}),
        ("school_boundary", {"boundary_mode": "unknown_v9"}),
        ("school_boundary", {"citywide_supply_weight": 2.5}),
        ("school_boundary", {"min_rank_half_width": 10}),
        ("school_boundary", {"relative_rank_width": 0.9}),
        ("position", {"score_uncertainty_mode": "bad_mode"}),
        ("position", {"fit_mode": "bad_fit"}),
        ("position", {"robust_trend_mode": "bad_trend"}),
        ("position", {"adaptive_parent_rank_interval": 1}),
        ("position", {"score_channel_half_width_points": 0.5}),
        ("position", {"score_channel_min_half_width_points": 12.0, "score_channel_max_half_width_points": 8.0}),
    ]
    for model_kind, bad_params in invalid_cases:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(service.update_model(model_kind, AnalysisModelUpdate(status="candidate", parameters=bad_params)))
        assert exc.value.status_code == 422, f"Expected 422 for {model_kind} {bad_params}"


# ---------------------------------------------------------------------------
# 3. Zero-Leakage 39-School & 27-School Backtest Threshold Assertions
# ---------------------------------------------------------------------------


def test_39_school_zero_leakage_backtest_meets_all_p4_2a_thresholds() -> None:
    result = evaluate_39_schools(REPO_ROOT)
    assert result["zero_leakage_verified"] is True
    assert result["all_thresholds_passed"] is True, result["thresholds"]

    v2 = result["p4_2b_v2"]["overall"]
    strata = result["p4_2b_v2"]["strata"]
    assert v2["count"] == 39
    assert v2["mae"] <= 3.20
    assert v2["median_ae"] <= 2.20
    assert v2["hit_rate"] >= 0.85
    assert strata["600及以上"]["avg_width"] <= 6.00
    assert strata["600及以上"]["hit_rate"] >= 0.875
    assert strata["570以下"]["mae"] <= 4.50
    assert strata["570以下"]["hit_rate"] >= 0.80
    # PE-floor standalone ablation beats frozen linear scaling on the 2025 curve
    assert result["pe_floor_ablation_2025_curve"]["overall"]["mae"] < result["frozen_baseline"]["overall"]["mae"] - 1.5


@pytest.mark.asyncio
async def test_27_school_blind_backtest_zero_leakage_and_thresholds() -> None:
    result = await evaluate_27_schools_blind(REPO_ROOT, use_alembic=False)
    assert result["zero_leakage_verified"] is True
    assert result["leaked_2026_cutoff_rows"] == 0
    assert result["all_thresholds_passed"] is True, result["thresholds"]

    hc = result["p4_2b_v2"]["high_consensus"]
    all_27 = result["p4_2b_v2"]["all_27"]
    assert hc["count"] == 24
    assert hc["mae"] <= 3.00
    assert hc["median_ae"] <= 2.00
    assert all_27["count"] == 27
    assert all_27["hit_rate"] >= 0.85


# ---------------------------------------------------------------------------
# 4. Miniprogram 2027 4-Score (540/560/590/615) End-to-End Assertions
# ---------------------------------------------------------------------------


def test_miniprogram_4_scores_2027_end_to_end_thresholds() -> None:
    result = evaluate_miniprogram_4_scores(REPO_ROOT)
    assert result["all_thresholds_passed"] is True, result["thresholds"]
    for case in result["cases"]:
        s3 = case["stage3_p4_2b_v2"]
        assert s3["range_usable"] is True
        assert 3500 <= s3["rank_width"] <= 7000
        assert s3["all_tiers_non_empty"] is True
        assert s3["no_inversion"] is True
        assert s3["match_to_safe_gap_points"] is not None and s3["match_to_safe_gap_points"] < 10.0
        assert abs(s3["center_bias_ranks"]) <= 100


# ---------------------------------------------------------------------------
# 5. Isolated Replay Compatibility + Activation Script Idempotency & Rollback
# ---------------------------------------------------------------------------


def test_historical_and_v2_replay_isolated_consistency() -> None:
    reference = PublishedReferenceData(
        reference_year=2026,
        release_id="isolated-replay-2026",
        rank_source="隔离重放 640 分制测试曲线",
        rank_full_mark=640.0,
        candidate_count=80547,
        candidate_count_confidence="historical_working_estimate",
        rank_points=(
            (633.0, 50),
            (621.0, 1845),
            (615.0, 3690),
            (609.0, 6062),
            (590.0, 15419),
            (560.0, 30996),
            (540.0, 40097),
            (511.0, 50541),
        ),
        school_references=(
            PublishedSchoolReference("测试头部高中", 622.0, "隔离测试", 2026, 1500, 80547, admission_type="统招"),
            PublishedSchoolReference("测试匹配高中", 615.0, "隔离测试", 2026, 3690, 80547, admission_type="统招"),
            PublishedSchoolReference("测试保底高中", 609.0, "隔离测试", 2026, 6062, 80547, admission_type="统招"),
        ),
    )
    inputs = PredictionInput(
        total_score=615.0,
        total_full_mark=640.0,
        physical_score=60.0,
        score_includes_pe=True,
        class_rank=None,
        target_school="测试保底高中",
        analysis_year=2027,
        analysis_date=date(2026, 12, 28),
    )
    artifact_id = capture_artifact()

    # Both v1 (legacy defaults) and v2 (upgraded parameters) must replay identically
    for label, engine in (
        ("v1", BaselinePredictionEngine(reference)),
        (
            "v2",
            BaselinePredictionEngine(
                reference,
                position_parameters=V2_POSITION_PARAMS,
                annual_distribution_parameters=V2_ANNUAL_PARAMS,
                school_boundary_parameters=V2_BOUNDARY_PARAMS,
            ),
        ),
    ):
        expected = engine.predict(inputs).model_dump(mode="json")
        replayed = replay(artifact_id, replay_context(reference, inputs, engine, ()))
        assert replayed == expected, f"Replay mismatch for {label}"


@pytest.mark.asyncio
async def test_activate_p4_2b_models_dry_run_idempotent_and_rollback(tmp_path: Path) -> None:
    db_path = tmp_path / f"p4_2b_activation_{uuid4().hex}.db"
    db_url = f"sqlite+aiosqlite:///{db_path}"
    engine = create_async_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with factory() as session:
            await AnalysisModelService(session).initialize_baselines("西安")
            initial_active = {
                m.analysis_type: (m.id, m.version)
                for m in await AnalysisModelService(session).repository.list_models()
                if m.region == "西安" and m.status == "active"
            }

        # 1. Dry-run makes zero mutations
        dry = await run_activation(database_url=db_url, region="西安", dry_run=True)
        assert dry["dry_run"] is True
        assert dry["activated_count"] == 0
        assert dry["would_upgrade_count"] == len(P4_2B_MODEL_PARAMETER_PATCHES)

        async with factory() as session:
            count_after_dry = await session.scalar(select(func.count()).select_from(AnalysisModelVersion))
            assert count_after_dry == 7  # unchanged from initialize_baselines

        # 2. Live activation creates .r2 candidates, writes validation records, and activates them
        first = await run_activation(
            database_url=db_url,
            region="西安",
            dry_run=False,
            validation_year=2026,
            sample_size=39,
            interval_coverage=0.9487,
            median_absolute_rank_error=840.0,
        )
        assert first["activated_count"] == len(P4_2B_MODEL_PARAMETER_PATCHES)
        assert first["skipped_count"] == 0

        async with factory() as session:
            models = await AnalysisModelService(session).repository.list_models()
            active_v2 = {m.analysis_type: m for m in models if m.region == "西安" and m.status == "active"}
            assert active_v2["annual_distribution"].parameters["preserve_pe_floor"] is True
            assert active_v2["annual_distribution"].parameters["pe_full_mark"] == 60.0
            assert active_v2["school_boundary"].parameters["boundary_mode"] == "supply_heteroscedastic_v2"
            assert active_v2["position"].parameters["score_uncertainty_mode"] == "score_space_v2"
            assert active_v2["position"].parameters["fit_mode"] == "center_gap_v2"
            assert active_v2["exam_scenarios"].parameters["robust_trend_mode"] == "median_damped_v2"
            val_count = await session.scalar(select(func.count()).select_from(AnalysisValidationRun))
            assert val_count == len(P4_2B_MODEL_PARAMETER_PATCHES)
            total_models_after_first = len(models)

        # 3. Second run is strictly idempotent (skips all 4, creates zero new versions)
        second = await run_activation(database_url=db_url, region="西安", dry_run=False)
        assert second["activated_count"] == 0
        assert second["skipped_count"] == len(P4_2B_MODEL_PARAMETER_PATCHES)

        async with factory() as session:
            total_models_after_second = await session.scalar(select(func.count()).select_from(AnalysisModelVersion))
            assert total_models_after_second == total_models_after_first

            # 4. Safe rollback to original baseline via official lifecycle
            svc = AnalysisModelService(session)
            for kind in P4_2B_MODEL_PARAMETER_PATCHES:
                orig_id, _ = initial_active[kind]
                await svc.add_validation(
                    orig_id,
                    AnalysisValidationCreate(
                        passed=True,
                        evaluation_kind="contract_regression",
                        validation_year=2026,
                        sample_size=2,
                        notes="P4-2b 回滚验证",
                    ),
                )
                rolled = await svc.activate_model(orig_id)
                assert rolled.status == "active"

            active_after_rollback = {
                m.analysis_type: m.id
                for m in await svc.repository.list_models()
                if m.region == "西安" and m.status == "active"
            }
            for kind in P4_2B_MODEL_PARAMETER_PATCHES:
                assert active_after_rollback[kind] == initial_active[kind][0]
    finally:
        await engine.dispose()
