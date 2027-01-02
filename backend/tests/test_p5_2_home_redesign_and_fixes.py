"""Isolated unit, prediction, guardrail, and API tests for P5-2 home redesign & 6 bug fixes."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sys
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = BACKEND_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from evaluate_p4_2b_model_upgrade import (  # noqa: E402
    V2_ANNUAL_PARAMS,
    V2_BOUNDARY_PARAMS,
    V2_POSITION_PARAMS,
    _build_2026_public_reference,
)

from app.domain.base import Base  # noqa: E402
from app.domain.evidence_models import CalibratedAdmissionFact  # noqa: E402
from app.domain.models import AnalysisRun, Exam, StudentProfile  # noqa: E402
from app.services.analysis_model_service import AnalysisModelService  # noqa: E402
from app.services.evidence_calibration.guardrails import (  # noqa: E402
    apply_forecast_guardrails,
    build_school_guardrail,
)
from app.services.prediction import BaselinePredictionEngine, PredictionInput  # noqa: E402
from app.services.published_reference_data import PublishedSchoolReference  # noqa: E402
from app.services.student_service import StudentService  # noqa: E402


def _make_calibrated_fact(
    *,
    school_name: str,
    grade: str,
    interval_low: float,
    interval_high: float,
    point_estimate: float | None = None,
    rank_low: int | None = 23600,
    rank_high: int | None = 23750,
    can_enter: bool = True,
    can_safe: bool = True,
    district: str | None = "高新区",
    ownership: str = "公办",
    reference_year: int = 2026,
) -> CalibratedAdmissionFact:
    return CalibratedAdmissionFact(
        id=str(uuid4()),
        city="西安",
        admission_unit="西安城六区",
        district=district,
        school_name=school_name,
        school_code="010618",
        campus="本部",
        reference_year=reference_year,
        batch="第二批次",
        admission_type="统招",
        metric_type="cutoff_score",
        point_estimate=point_estimate if point_estimate is not None else (interval_low + interval_high) / 2.0,
        interval_low=interval_low,
        interval_high=interval_high,
        rank_interval_low=rank_low,
        rank_interval_high=rank_high,
        score_full_mark=640.0,
        effective_status="active",
        confidence_grade=grade,
        confidence_score=0.9 if grade in ("A_official", "B_high") else 0.5,
        can_enter_prediction_model=can_enter,
        can_serve_as_safety_anchor=can_safe,
        conflict_status="consistent",
        applicability_conditions_json={"ownership": ownership},
        cross_validation_checks_json={},
        supporting_evidence_ids_json=[],
        outlier_evidence_ids_json=[],
        step_audit_log_json=[],
    )


# ---------------------------------------------------------------------------
# 1. Fix #1: _change_summary compares latest DESC runs (never stuck on old ASC run)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_change_summary_compares_latest_desc_runs_and_clears_stale_reference_change(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "p5_2_change_summary.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with session_factory() as session:
            profile = StudentProfile(
                id="prof-1",
                owner_id="owner-p5-2",
                student_name="小明",
                junior_school="西安市高新一中初级中学",
                grade="初三",
                cohort_year=2027,
                admission_region="西安城六区",
                class_type_standard="平行",
            )
            exam_prev = Exam(
                id="exam-prev",
                profile_id=profile.id,
                name="训练6",
                exam_date=date(2026, 12, 10),
                total_score=474.75,
                total_full_mark=640.0,
                physical_score=60.0,
                score_includes_pe=False,
                class_rank=32,
                comparison_mode="standard",
                analysis_status="completed",
                scores={"pe": 60.0},
            )
            exam_latest = Exam(
                id="exam-latest",
                profile_id=profile.id,
                name="训练7",
                exam_date=date(2026, 12, 20),
                total_score=478.25,
                total_full_mark=640.0,
                physical_score=60.0,
                score_includes_pe=False,
                class_rank=29,
                comparison_mode="standard",
                analysis_status="completed",
                scores={"pe": 60.0},
            )
            await AnalysisModelService(session).initialize_baselines("西安")
            model_row = await AnalysisModelService(session).active_position_model("西安")
            session.add_all([profile, exam_prev, exam_latest])

            t0 = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
            t1 = t0 + timedelta(days=5)
            t2 = t0 + timedelta(days=10)

            old_versions = {"algorithm": "legacy-v9", "school_boundary": "v1"}
            new_versions = {"algorithm": "two-groups-score-rank-v11", "school_boundary": "v2"}
            old_snap = {"reference_release_ids": ["rel-old"], "algorithm_artifacts": {"prediction.py": "aaa"}}
            new_snap = {"reference_release_ids": ["rel-new"], "algorithm_artifacts": {"prediction.py": "bbb"}}

            # Older ASC run on exam_prev has outdated versions, but newer DESC run on exam_prev matches exam_latest!
            session.add_all(
                [
                    AnalysisRun(
                        id="run-prev-old",
                        fingerprint="fp-prev-old",
                        profile_id=profile.id,
                        exam_id=exam_prev.id,
                        model_id=model_row.id,
                        exam_at=t0,
                        run_at=t0,
                        data_cutoff_at=t0,
                        created_at=t0,
                        status="completed",
                        model_versions=old_versions,
                        input_snapshot=old_snap,
                        result={},
                    ),
                    AnalysisRun(
                        id="run-prev-new",
                        fingerprint="fp-prev-new",
                        profile_id=profile.id,
                        exam_id=exam_prev.id,
                        model_id=model_row.id,
                        exam_at=t0,
                        run_at=t1,
                        data_cutoff_at=t1,
                        created_at=t1,
                        status="completed",
                        model_versions=new_versions,
                        input_snapshot=new_snap,
                        result={},
                    ),
                    AnalysisRun(
                        id="run-latest-new",
                        fingerprint="fp-latest-new",
                        profile_id=profile.id,
                        exam_id=exam_latest.id,
                        model_id=model_row.id,
                        exam_at=t2,
                        run_at=t2,
                        data_cutoff_at=t2,
                        created_at=t2,
                        status="completed",
                        model_versions=new_versions,
                        input_snapshot=new_snap,
                        result={},
                    ),
                ]
            )
            await session.commit()

            ref, _ = _build_2026_public_reference(REPO_ROOT)
            predictor = BaselinePredictionEngine(
                ref,
                position_parameters=V2_POSITION_PARAMS,
                annual_distribution_parameters=V2_ANNUAL_PARAMS,
                school_boundary_parameters=V2_BOUNDARY_PARAMS,
            )
            service = StudentService(session, predictor=predictor)
            forecast, _ = await service._analyze_exam(
                profile, exam_latest, [exam_latest, exam_prev], publish_report=False, record_result=False
            )
            summary = await service._change_summary(profile, exam_latest, [exam_latest, exam_prev], forecast)
            assert summary is not None
            assert summary.comparable is True
            assert summary.total_delta == 3.5
            # Previously stuck forever because prior_run picked run-prev-old (ASC). Must now be None!
            assert summary.reference_change is None

            # Conversely, when exam_prev's latest DESC run truly differs from exam_latest's DESC run,
            # reference_change is still reported accurately.
            t3 = t2 + timedelta(hours=1)
            session.add(
                AnalysisRun(
                    id="run-latest-v12",
                    fingerprint="fp-latest-v12",
                    profile_id=profile.id,
                    exam_id=exam_latest.id,
                    model_id=model_row.id,
                    exam_at=t2,
                    run_at=t3,
                    data_cutoff_at=t3,
                    created_at=t3,
                    status="completed",
                    model_versions={**new_versions, "algorithm": "two-groups-score-rank-v12"},
                    input_snapshot=new_snap,
                    result={},
                )
            )
            await session.commit()
            summary_changed = await service._change_summary(profile, exam_latest, [exam_latest, exam_prev], forecast)
            assert summary_changed is not None
            assert summary_changed.reference_change is not None
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 2. Fix #2: B_high single-point converged school never emits "529.5–529.5 分"
# ---------------------------------------------------------------------------


def test_b_high_single_point_converged_outputs_clean_single_value_while_c_medium_keeps_interval() -> None:
    for score in (529.5, 544.9, 579.1, 575.0):
        fact_b_eq = _make_calibrated_fact(
            school_name=f"收敛B校-{score}",
            grade="B_high",
            interval_low=score,
            interval_high=score,
            point_estimate=score,
        )
        parent_view = build_school_guardrail(fact_b_eq, school_name=fact_b_eq.school_name, audience="parent")
        ops_view = build_school_guardrail(fact_b_eq, school_name=fact_b_eq.school_name, audience="ops")
        assert parent_view.display_score_text is not None
        assert "–" not in parent_view.display_score_text
        expected = f"{int(score)} 分" if float(score).is_integer() else f"{score:g} 分"
        assert parent_view.display_score_text == expected
        assert ops_view.display_score_text == f"{expected}（多源收敛区间）"

    # Rounding equality (529.51 vs 529.54 -> both round to 529.5) also outputs single value
    fact_b_round_eq = _make_calibrated_fact(
        school_name="舍入收敛B校",
        grade="B_high",
        interval_low=529.51,
        interval_high=529.54,
        point_estimate=529.52,
    )
    view_round = build_school_guardrail(fact_b_round_eq, school_name="舍入收敛B校", audience="parent")
    assert view_round.display_score_text == "529.5 分"

    # Non-equal B_high still keeps narrow interval
    fact_b_range = _make_calibrated_fact(
        school_name="窄区间B校",
        grade="B_high",
        interval_low=574.0,
        interval_high=576.0,
    )
    view_b_range = build_school_guardrail(fact_b_range, school_name="窄区间B校", audience="parent")
    assert view_b_range.display_score_text == "574–576 分"

    # C_medium MUST STILL strictly output an interval even when lo == hi
    fact_c_range = _make_calibrated_fact(
        school_name="区间C校",
        grade="C_medium",
        interval_low=570.0,
        interval_high=572.0,
        can_safe=False,
    )
    view_c_range = build_school_guardrail(fact_c_range, school_name="区间C校", audience="parent")
    assert view_c_range.display_score_text == "570–572 分"

    fact_c_eq = _make_calibrated_fact(
        school_name="退化单点C校",
        grade="C_medium",
        interval_low=530.0,
        interval_high=530.0,
        can_safe=False,
    )
    view_c_eq = build_school_guardrail(fact_c_eq, school_name="退化单点C校", audience="parent")
    assert view_c_eq.display_score_text == "529–531 分"
    assert view_c_eq.display_interval == (529.0, 531.0)


# ---------------------------------------------------------------------------
# 3 & 4 & 5. TargetComparison quantified fields, D-grade hiding, school meta & 538.25 precision
# ---------------------------------------------------------------------------


def test_target_comparison_quantified_gaps_school_meta_and_precision() -> None:
    ref, _ = _build_2026_public_reference(REPO_ROOT)
    refs = list(ref.school_references)
    if not any(r.name == "西安高新区第四完全中学" for r in refs):
        refs.append(
            PublishedSchoolReference(
                name="西安高新区第四完全中学",
                score=574.6,
                source="2026 西安城六区公开统招参考",
                reference_year=2026,
                rank=23667,
                candidate_count=ref.candidate_count,
                admission_type="统招",
                school_code="010618",
                campus="本部",
            )
        )
        ref = replace(ref, school_references=tuple(refs))

    engine = BaselinePredictionEngine(
        ref,
        position_parameters=V2_POSITION_PARAMS,
        annual_distribution_parameters=V2_ANNUAL_PARAMS,
        school_boundary_parameters=V2_BOUNDARY_PARAMS,
    )
    inp = PredictionInput(
        total_score=478.25,
        total_full_mark=640.0,
        physical_score=60.0,
        score_includes_pe=False,
        class_rank=29,
        junior_school="西安市高新一中初级中学",
        class_type_standard="平行",
        target_school="西安高新区第四完全中学",
        analysis_year=2027,
        analysis_date=date(2026, 12, 28),
        admission_region="西安城六区",
    )
    forecast = engine.predict(inp)

    # Fix #5: exact 538.25 precision preserved (never banker-rounded to 538.2!)
    assert forecast.current_snapshot is not None
    assert forecast.current_snapshot.total_range == (538.25, 538.25)

    # Fix #5: enum preserved, legacy copy replaced
    assert forecast.projection_basis == "junior_school_tier_prior"
    dumped_text = str(forecast.model_dump())
    assert "结合本校层次" not in dumped_text
    assert "结合所在初中层次" not in dumped_text

    # Apply guardrails with calibrated fact + metadata
    calibrated = {
        "西安高新区第四完全中学": _make_calibrated_fact(
            school_name="西安高新区第四完全中学",
            grade="B_high",
            interval_low=574.6,
            interval_high=574.6,
            point_estimate=574.6,
            rank_low=23667,
            rank_high=23667,
            district="高新区",
            ownership="公办",
        ),
    }
    school_meta_map = {
        "西安高新区第四完全中学": {"district": "高新区", "school_nature": "公办", "reference_rank": 23667},
    }
    apply_forecast_guardrails(
        forecast,
        calibrated,
        region="西安城六区",
        fallback_year=2026,
        fallback_full_mark=640.0,
        display_limit=5,
        school_meta_map=school_meta_map,
    )

    tc = forecast.target_comparison
    assert tc is not None
    assert tc.display_score_text == "574.6 分"
    assert tc.display_interval == [574.6, 574.6]
    assert tc.reference_year == 2026
    assert tc.reference_score == 574.6
    assert tc.reference_rank == 23667
    assert tc.school_district == "高新区"
    assert tc.school_nature == "公办"
    # Symmetric quantified gaps: positive means student below target line
    assert tc.current_score_gap is not None and 35.0 <= tc.current_score_gap <= 38.0
    assert tc.current_rank_gap is not None and 15500 <= tc.current_rank_gap <= 18500
    assert tc.projected_score_gap is not None and 1.0 <= tc.projected_score_gap <= 7.0
    assert tc.projected_rank_gap is not None and 1400 <= tc.projected_rank_gap <= 2400

    # Fix #4: school_guardrails carries district, school_nature, and reference_rank
    proj = forecast.reasonable_projection
    assert proj is not None
    first_school = next(
        (name for b in ("reach", "match", "safe") for name in proj.school_tiers.get(b, [])),
        None,
    )
    assert first_school is not None
    g = proj.school_guardrails[first_school]
    assert g.get("reference_rank") is not None and g["reference_rank"] > 0
    assert g.get("district") is not None
    assert g.get("school_nature") in ("公办", "民办")


def test_target_comparison_d_low_lead_strictly_clears_all_score_rank_and_gap_fields() -> None:
    ref, _ = _build_2026_public_reference(REPO_ROOT)
    refs = list(ref.school_references)
    if not any(r.name == "西安高新区第四完全中学" for r in refs):
        refs.append(
            PublishedSchoolReference(
                name="西安高新区第四完全中学",
                score=574.6,
                source="2026 西安城六区公开统招参考",
                reference_year=2026,
                rank=23667,
                candidate_count=ref.candidate_count,
                admission_type="统招",
                school_code="010618",
                campus="本部",
            )
        )
        ref = replace(ref, school_references=tuple(refs))

    engine = BaselinePredictionEngine(
        ref,
        position_parameters=V2_POSITION_PARAMS,
        annual_distribution_parameters=V2_ANNUAL_PARAMS,
        school_boundary_parameters=V2_BOUNDARY_PARAMS,
    )
    forecast = engine.predict(
        PredictionInput(
            total_score=538.25,
            total_full_mark=640.0,
            physical_score=60.0,
            score_includes_pe=True,
            class_rank=29,
            junior_school="西安市高新一中初级中学",
            class_type_standard="平行",
            target_school="西安高新区第四完全中学",
            analysis_year=2027,
            analysis_date=date(2026, 12, 28),
            admission_region="西安城六区",
        )
    )
    # Before guardrails, target_comparison has populated numeric reference/gap fields
    assert forecast.target_comparison is not None
    assert forecast.target_comparison.reference_score is not None

    d_fact = _make_calibrated_fact(
        school_name="西安高新区第四完全中学",
        grade="D_low_lead",
        interval_low=574.0,
        interval_high=575.0,
        can_enter=False,
        can_safe=False,
    )
    apply_forecast_guardrails(
        forecast,
        {"西安高新区第四完全中学": d_fact},
        region="西安城六区",
        fallback_year=2026,
        fallback_full_mark=640.0,
    )

    tc = forecast.target_comparison
    assert tc is not None
    assert tc.confidence_grade == "D_low_lead"
    assert tc.risk == "数据不足"
    assert tc.school_rank_range is None
    assert tc.current_gap_rank_range is None
    assert tc.projected_gap_rank_range is None
    assert tc.display_score_text is None
    assert tc.display_interval is None
    assert tc.display_point_estimate is None
    assert tc.reference_year is None
    assert tc.reference_score is None
    assert tc.reference_rank is None
    assert tc.current_score_gap is None
    assert tc.current_rank_gap is None
    assert tc.projected_score_gap is None
    assert tc.projected_rank_gap is None
