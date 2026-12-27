"""Isolated end-to-end and unit tests for P1-3 confidence grading & parent safety guardrails."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import get_args
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import SessionLocal
from app.domain.evidence_models import CalibratedAdmissionFact
from app.domain.models import Base
from app.domain.schemas import Forecast, Reliability
from app.main import app
from app.services.evidence_calibration import (
    AdmissionType,
    CalibratedFactGuardrailResolver,
    CalibratedFactOutput,
    ConfidenceGrade,
    ConflictStatus,
    D_GRADE_EXCLUSION_NOTICE,
    EffectiveStatus,
    EvidenceCalibrationRepository,
    EvidenceTier,
    MetricType,
    PARENT_D_GRADE_NOTICE,
    PARENT_PROHIBITED_JARGON_TERMS,
    PARENT_UNCALIBRATED_LABEL,
    PROHIBITED_PROMISE_TERMS,
    UNCALIBRATED_CONFIDENCE_LABEL,
    build_school_guardrail,
    find_parent_jargon_terms,
    find_prohibited_promise_terms,
    resolve_full_mark_for_year,
    scan_parent_visible_payload_for_jargon,
    scan_payload_for_prohibited_terms,
)
from app.services.published_reference_data import (
    PublishedReferenceData,
    PublishedReferenceDataService,
    PublishedSchoolReference,
)


def _make_calibrated_output(
    *,
    school_name: str,
    school_code: str,
    grade: ConfidenceGrade,
    point_estimate: float | None,
    interval_low: float | None,
    interval_high: float | None,
    rank_low: int | None,
    rank_high: int | None,
    can_enter: bool,
    can_safety: bool,
    platforms: int,
    neff: float,
    raw_posts: int,
    reference_year: int = 2026,
    admission_type: AdmissionType = AdmissionType.GENERAL,
    score_full_mark: float = 640.0,
    effective_status: EffectiveStatus = EffectiveStatus.ACTIVE,
    conflict_status: ConflictStatus = ConflictStatus.CONSISTENT,
    fact_version: str = "p1_3_v1",
    publisher: str | None = None,
) -> CalibratedFactOutput:
    conditions = {"publisher": publisher} if publisher else {}
    return CalibratedFactOutput(
        fact_version=fact_version,
        engine_version="evidence_calibration_v1",
        calibrated_at=datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc),
        effective_status=effective_status,
        city="西安",
        admission_unit="西安城六区",
        district="碑林区",
        school_name=school_name,
        school_code=school_code,
        campus="",
        reference_year=reference_year,
        batch="第二批次",
        admission_type=admission_type,
        metric_type=MetricType.CUTOFF_SCORE,
        point_estimate=point_estimate,
        interval_low=interval_low,
        interval_high=interval_high,
        rank_interval_low=rank_low,
        rank_interval_high=rank_high,
        score_full_mark=score_full_mark,
        applicability_conditions_json=conditions,
        highest_evidence_tier=EvidenceTier.L1 if grade == ConfidenceGrade.A_OFFICIAL else EvidenceTier.L2,
        raw_post_count=raw_posts,
        effective_independent_samples=neff,
        independent_platform_count=platforms,
        independent_cluster_count=max(1, platforms),
        confidence_grade=grade,
        confidence_score=0.95 if grade == ConfidenceGrade.A_OFFICIAL else 0.8 if grade == ConfidenceGrade.B_HIGH else 0.55 if grade == ConfidenceGrade.C_MEDIUM else 0.2,
        can_enter_prediction_model=can_enter,
        can_serve_as_safety_anchor=can_safety,
        conflict_status=conflict_status,
    )


def test_legacy_confidence_enums_remain_strictly_unchanged() -> None:
    """P1-3 must never alter legacy DataFact.confidence or Forecast.confidence enums."""
    assert set(get_args(Reliability)) == {"official", "verified", "observation"}
    forecast_confidence_field = Forecast.model_fields["confidence"]
    assert set(get_args(forecast_confidence_field.annotation)) == {"low", "medium", "high"}


def test_abcd_guardrail_display_rules_and_four_element_caliber_tags() -> None:
    """Verify A/B/C/D mapping, C interval-only, D hidden line, 4-element tags, and uncalibrated fallback."""
    # A_official: exact score + official rank + publisher disclosure + safety anchor eligible
    row_a = CalibratedAdmissionFact(
        id="fact-a",
        city="西安",
        admission_unit="西安城六区",
        school_name="官方A高中",
        school_code="010101",
        campus="",
        reference_year=2026,
        batch="第二批次",
        admission_type="统招",
        metric_type="cutoff_score",
        point_estimate=610.5,
        interval_low=610.5,
        interval_high=610.5,
        rank_interval_low=3200,
        rank_interval_high=3200,
        score_full_mark=640.0,
        applicability_conditions_json={"publisher": "西安市教育考试中心"},
        highest_evidence_tier="L1",
        raw_post_count=1,
        effective_independent_samples=1.0,
        independent_platform_count=1,
        independent_cluster_count=1,
        confidence_grade="A_official",
        confidence_score=0.98,
        can_enter_prediction_model=True,
        can_serve_as_safety_anchor=True,
        conflict_status="consistent",
        effective_status="active",
    )
    view_a = build_school_guardrail(row_a, school_name="官方A高中")
    assert view_a.confidence_grade == "A_official"
    assert view_a.confidence_label == "官方发布"
    assert view_a.display_value_mode == "exact"
    assert view_a.display_point_estimate == 610.5
    assert view_a.display_score_text == "610.5 分"
    assert view_a.display_rank_text == "第 3,200 名"
    assert view_a.caliber_tags.tags == ["2026年", "统招", "640分制", "官方发布"]
    assert view_a.safety_anchor_eligible is True
    assert view_a.safety_guardrail_warning is None
    assert "西安市教育考试中心" in view_a.evidence_disclosure.summary
    assert view_a.ranking_excluded is False

    # B_high: narrow interval + platform count & N_eff disclosure + safety anchor eligible when true
    row_b = CalibratedAdmissionFact(
        id="fact-b",
        city="西安",
        admission_unit="西安城六区",
        school_name="多源B高中",
        school_code="010102",
        campus="",
        reference_year=2026,
        batch="第二批次",
        admission_type="定转统",
        metric_type="cutoff_score",
        point_estimate=582.0,
        interval_low=581.0,
        interval_high=583.0,
        rank_interval_low=9000,
        rank_interval_high=9600,
        score_full_mark=640.0,
        applicability_conditions_json={},
        highest_evidence_tier="L2",
        raw_post_count=8,
        effective_independent_samples=6.5,
        independent_platform_count=3,
        independent_cluster_count=6,
        confidence_grade="B_high",
        confidence_score=0.84,
        can_enter_prediction_model=True,
        can_serve_as_safety_anchor=True,
        conflict_status="consistent",
        effective_status="active",
    )
    view_b = build_school_guardrail(row_b, school_name="多源B高中")
    assert view_b.confidence_grade == "B_high"
    assert view_b.confidence_label == "多源交叉验证"
    assert view_b.display_value_mode == "narrow_interval"
    assert view_b.display_point_estimate is None
    assert view_b.display_interval == (581.0, 583.0)
    assert view_b.display_score_text == "581–583 分"
    assert view_b.caliber_tags.tags == ["2026年", "定转统", "640分制", "多源交叉验证"]
    assert view_b.safety_anchor_eligible is True
    assert view_b.safety_guardrail_warning is None
    assert "3 个独立平台" in view_b.evidence_disclosure.summary
    assert "N_eff=6.5" in view_b.evidence_disclosure.summary

    # C_medium: interval ONLY (even if interval_low == interval_high), never single-point exact line, not safety anchor
    row_c = CalibratedAdmissionFact(
        id="fact-c",
        city="西安",
        admission_unit="西安城六区",
        school_name="波动C高中",
        school_code="010103",
        campus="",
        reference_year=2025,
        batch="第二批次",
        admission_type="定向",
        metric_type="cutoff_score",
        point_estimate=660.0,
        interval_low=656.0,
        interval_high=664.0,
        rank_interval_low=24000,
        rank_interval_high=26500,
        score_full_mark=820.0,
        applicability_conditions_json={},
        highest_evidence_tier="L2",
        raw_post_count=4,
        effective_independent_samples=2.5,
        independent_platform_count=2,
        independent_cluster_count=3,
        confidence_grade="C_medium",
        confidence_score=0.58,
        can_enter_prediction_model=True,
        can_serve_as_safety_anchor=False,
        conflict_status="minor_spread",
        effective_status="active",
    )
    view_c = build_school_guardrail(row_c, school_name="波动C高中", context="safe_tier")
    assert view_c.confidence_grade == "C_medium"
    assert view_c.confidence_label == "参考区间（存在波动）"
    assert view_c.display_value_mode == "interval_only"
    assert view_c.display_point_estimate is None
    assert view_c.display_interval == (656.0, 664.0)
    assert "656–664 分" in (view_c.display_score_text or "")
    assert view_c.caliber_tags.tags == ["2025年", "定向", "820分制", "参考区间（存在波动）"]
    assert view_c.safety_anchor_eligible is False
    assert view_c.safety_guardrail_warning is not None
    assert "严防滑档" in view_c.safety_guardrail_warning
    assert "以学校招办核实为准" in view_c.evidence_disclosure.summary

    # Degenerate C_medium with equal bounds must still render an interval, never a single-point cutoff
    row_c_eq = CalibratedAdmissionFact(
        id="fact-c-eq",
        city="西安",
        admission_unit="西安城六区",
        school_name="单点退化C高中",
        school_code="010103B",
        campus="",
        reference_year=2026,
        batch="第二批次",
        admission_type="统招",
        metric_type="cutoff_score",
        point_estimate=530.0,
        interval_low=530.0,
        interval_high=530.0,
        rank_interval_low=25000,
        rank_interval_high=25000,
        score_full_mark=640.0,
        applicability_conditions_json={},
        highest_evidence_tier="L2",
        raw_post_count=3,
        effective_independent_samples=2.1,
        independent_platform_count=2,
        independent_cluster_count=2,
        confidence_grade="C_medium",
        confidence_score=0.52,
        can_enter_prediction_model=True,
        can_serve_as_safety_anchor=False,
        conflict_status="minor_spread",
        effective_status="active",
    )
    view_c_eq = build_school_guardrail(row_c_eq, school_name="单点退化C高中")
    assert view_c_eq.display_point_estimate is None
    assert view_c_eq.display_interval is not None
    assert view_c_eq.display_interval[0] < view_c_eq.display_interval[1]
    assert "–" in (view_c_eq.display_score_text or "")
    # N2: C_medium must also suppress degenerate single-point rank.
    assert view_c_eq.display_rank_range is None
    assert view_c_eq.display_rank_text is None

    # D_low_lead: hidden definite line + excluded from ranking + mandatory notice
    row_d = CalibratedAdmissionFact(
        id="fact-d",
        city="西安",
        admission_unit="西安城六区",
        school_name="线索D高中",
        school_code="010104",
        campus="",
        reference_year=2026,
        batch="第二批次",
        admission_type="统招",
        metric_type="cutoff_score",
        point_estimate=520.0,
        interval_low=515.0,
        interval_high=525.0,
        rank_interval_low=26000,
        rank_interval_high=28000,
        score_full_mark=640.0,
        applicability_conditions_json={},
        highest_evidence_tier="L3",
        raw_post_count=1,
        effective_independent_samples=0.6,
        independent_platform_count=1,
        independent_cluster_count=1,
        confidence_grade="D_low_lead",
        confidence_score=0.22,
        can_enter_prediction_model=False,
        can_serve_as_safety_anchor=False,
        conflict_status="insufficient",
        effective_status="active",
    )
    view_d = build_school_guardrail(row_d, school_name="线索D高中", context="safe_tier")
    assert view_d.confidence_grade == "D_low_lead"
    assert view_d.confidence_label == "线索待验证"
    assert view_d.display_value_mode == "hidden_unverified"
    assert view_d.display_point_estimate is None
    assert view_d.display_interval is None
    assert view_d.display_score_text is None
    assert view_d.display_rank_range is None
    assert view_d.display_rank_text is None
    assert view_d.ranking_excluded is True
    assert view_d.can_enter_prediction_model is False
    assert view_d.safety_anchor_eligible is False
    assert D_GRADE_EXCLUSION_NOTICE in view_d.evidence_disclosure.summary
    assert view_d.safety_guardrail_warning is not None
    assert "严防滑档" in view_d.safety_guardrail_warning
    assert view_d.caliber_tags.tags == ["2026年", "统招", "640分制", "线索待验证"]

    # Uncalibrated graceful fallback
    view_none = build_school_guardrail(
        None,
        school_name="未校准高中",
        fallback_year=2025,
        fallback_admission_type="统招",
        fallback_full_mark=820.0,
        context="target",
    )
    assert view_none.calibrated is False
    assert view_none.confidence_grade is None
    assert view_none.confidence_label == UNCALIBRATED_CONFIDENCE_LABEL
    assert view_none.display_value_mode == "uncalibrated"
    assert view_none.caliber_tags.tags == ["2025年", "统招", "820分制", UNCALIBRATED_CONFIDENCE_LABEL]
    assert view_none.safety_anchor_eligible is False
    assert view_none.safety_guardrail_warning is not None
    assert "严防滑档" in view_none.safety_guardrail_warning

    # B_high with can_serve_as_safety_anchor=False (e.g. downgraded) must NOT be safety-anchor eligible
    row_b_downgraded = CalibratedAdmissionFact(
        id="fact-b-down",
        city="西安",
        admission_unit="西安城六区",
        school_name="降级B高中",
        school_code="010102B",
        campus="",
        reference_year=2026,
        batch="第二批次",
        admission_type="统招",
        metric_type="cutoff_score",
        point_estimate=570.0,
        interval_low=568.0,
        interval_high=572.0,
        score_full_mark=640.0,
        applicability_conditions_json={},
        highest_evidence_tier="L2",
        raw_post_count=5,
        effective_independent_samples=4.0,
        independent_platform_count=2,
        independent_cluster_count=4,
        confidence_grade="B_high",
        confidence_score=0.72,
        can_enter_prediction_model=True,
        can_serve_as_safety_anchor=False,
        conflict_status="minor_spread",
        effective_status="downgraded",
    )
    view_b_down = build_school_guardrail(row_b_downgraded, school_name="降级B高中", context="safe_tier")
    assert view_b_down.safety_anchor_eligible is False
    assert view_b_down.safety_guardrail_warning and "严防滑档" in view_b_down.safety_guardrail_warning

    # frozen_anomaly must be forced to D_low_lead / hidden_unverified / ranking_excluded
    row_frozen = CalibratedAdmissionFact(
        id="fact-frozen",
        city="西安",
        admission_unit="西安城六区",
        school_name="冻结异常高中",
        school_code="010105",
        campus="",
        reference_year=2026,
        batch="第二批次",
        admission_type="统招",
        metric_type="cutoff_score",
        point_estimate=590.0,
        interval_low=589.0,
        interval_high=591.0,
        score_full_mark=640.0,
        applicability_conditions_json={},
        highest_evidence_tier="L2",
        raw_post_count=5,
        effective_independent_samples=4.0,
        independent_platform_count=2,
        independent_cluster_count=4,
        confidence_grade="B_high",
        confidence_score=0.2,
        can_enter_prediction_model=False,
        can_serve_as_safety_anchor=False,
        conflict_status="frozen_anomaly",
        effective_status="frozen_anomaly",
    )
    view_frozen = build_school_guardrail(row_frozen, school_name="冻结异常高中")
    assert view_frozen.confidence_grade == "D_low_lead"
    assert view_frozen.display_value_mode == "hidden_unverified"
    assert view_frozen.display_score_text is None
    assert view_frozen.ranking_excluded is True
    assert view_frozen.safety_anchor_eligible is False

    # N3: superseded status passed directly must defensively collapse to D/hidden/non-anchor
    row_superseded = CalibratedAdmissionFact(
        id="fact-superseded",
        city="西安",
        admission_unit="西安城六区",
        school_name="已被替代高中",
        school_code="010106",
        campus="",
        reference_year=2026,
        batch="第二批次",
        admission_type="统招",
        metric_type="cutoff_score",
        point_estimate=600.0,
        interval_low=600.0,
        interval_high=600.0,
        score_full_mark=640.0,
        applicability_conditions_json={},
        highest_evidence_tier="L1",
        raw_post_count=1,
        effective_independent_samples=1.0,
        independent_platform_count=1,
        independent_cluster_count=1,
        confidence_grade="A_official",
        confidence_score=0.95,
        can_enter_prediction_model=True,
        can_serve_as_safety_anchor=True,
        conflict_status="consistent",
        effective_status="superseded",
    )
    view_sup = build_school_guardrail(row_superseded, school_name="已被替代高中")
    assert view_sup.confidence_grade == "D_low_lead"
    assert view_sup.display_value_mode == "hidden_unverified"
    assert view_sup.display_score_text is None
    assert view_sup.ranking_excluded is True
    assert view_sup.safety_anchor_eligible is False

    # B4: uncalibrated fallback must match official scoring scheme by year (Xi'an 2025->820, 2026/2027->640)
    assert resolve_full_mark_for_year(2025, "西安") == 820.0
    assert resolve_full_mark_for_year(2026, "西安") == 640.0
    assert resolve_full_mark_for_year(2027, "西安城六区") == 640.0
    view_uncal_2025 = build_school_guardrail(
        None,
        school_name="未校准2025高中",
        region="西安",
        fallback_year=2025,
        fallback_admission_type="统招",
        fallback_full_mark=640.0,  # mismatched caller full_mark must be corrected to 820 for Xi'an 2025
    )
    assert view_uncal_2025.caliber_tags.tags == ["2025年", "统招", "820分制", UNCALIBRATED_CONFIDENCE_LABEL]
    view_uncal_2026 = build_school_guardrail(
        None,
        school_name="未校准2026高中",
        region="西安",
        fallback_year=2026,
        fallback_admission_type="统招",
        fallback_full_mark=820.0,  # mismatched caller full_mark must be corrected to 640 for Xi'an 2026
    )
    assert view_uncal_2026.caliber_tags.tags == ["2026年", "统招", "640分制", UNCALIBRATED_CONFIDENCE_LABEL]

    # P2-1: Parent audience produces plain, calm copy with zero internal jargon while preserving all guardrails
    parent_views = [
        build_school_guardrail(row_a, school_name="官方A高中", audience="parent"),
        build_school_guardrail(row_b, school_name="多源B高中", audience="parent"),
        build_school_guardrail(row_c, school_name="波动C高中", context="safe_tier", audience="parent"),
        build_school_guardrail(row_c_eq, school_name="单点退化C高中", audience="parent"),
        build_school_guardrail(row_d, school_name="线索D高中", context="safe_tier", audience="parent"),
        build_school_guardrail(
            None,
            school_name="未校准2025高中",
            region="西安",
            fallback_year=2025,
            fallback_admission_type="统招",
            fallback_full_mark=640.0,
            context="target",
            audience="parent",
        ),
    ]
    p_a, p_b, p_c, p_c_eq, p_d, p_uncal = parent_views
    assert p_a.confidence_label == "官方公布"
    assert p_a.display_score_text == "610.5 分"
    assert p_a.safety_anchor_eligible is True
    assert p_a.safety_guardrail_warning is None
    assert p_b.confidence_label == "多方核对"
    assert p_b.display_score_text == "581–583 分"
    assert p_b.safety_anchor_eligible is True
    assert p_c.confidence_label == "区间参考"
    assert p_c.display_point_estimate is None
    assert p_c.display_score_text == "656–664 分"
    assert p_c.safety_anchor_eligible is False
    assert p_c.safety_guardrail_warning and "多备一所" in p_c.safety_guardrail_warning
    assert p_c_eq.display_point_estimate is None
    assert p_c_eq.display_interval is not None and p_c_eq.display_interval[0] < p_c_eq.display_interval[1]
    assert p_c_eq.display_rank_text is None
    assert p_d.confidence_label == "暂缺公开参考"
    assert p_d.display_score_text is None
    assert p_d.ranking_excluded is True
    assert p_d.safety_anchor_eligible is False
    assert PARENT_D_GRADE_NOTICE in p_d.evidence_disclosure.summary
    assert p_uncal.caliber_tags.tags == ["2025年", "统招", "820分制", PARENT_UNCALIBRATED_LABEL]
    for pv in parent_views:
        assert scan_parent_visible_payload_for_jargon(pv.model_dump(mode="json")) == []


@pytest.mark.asyncio
async def test_resolver_prefers_active_over_superseded_in_isolated_sqlite(tmp_path) -> None:
    """Verify CalibratedFactGuardrailResolver ignores superseded rows and picks latest active fact."""
    db_file = tmp_path / "resolver_p1_3.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with factory() as session:
            repo = EvidenceCalibrationRepository(session)
            await repo.upsert_calibrated_fact(
                _make_calibrated_output(
                    school_name="迭代校验高中",
                    school_code="019001",
                    grade=ConfidenceGrade.D_LOW_LEAD,
                    point_estimate=520.0,
                    interval_low=515.0,
                    interval_high=525.0,
                    rank_low=25000,
                    rank_high=27000,
                    can_enter=False,
                    can_safety=False,
                    platforms=1,
                    neff=0.5,
                    raw_posts=1,
                    fact_version="v1",
                ),
            )
            await repo.upsert_calibrated_fact(
                _make_calibrated_output(
                    school_name="迭代校验高中",
                    school_code="019001",
                    grade=ConfidenceGrade.B_HIGH,
                    point_estimate=524.0,
                    interval_low=522.5,
                    interval_high=525.5,
                    rank_low=24500,
                    rank_high=25500,
                    can_enter=True,
                    can_safety=True,
                    platforms=3,
                    neff=6.2,
                    raw_posts=9,
                    fact_version="v2",
                ),
                supersede_previous_versions=True,
            )
            await session.commit()

            resolver = CalibratedFactGuardrailResolver(session)
            resolved = await resolver.load_for_schools(
                school_names=["迭代校验高中"],
                region="西安",
                max_reference_year=2027,
            )
            assert "迭代校验高中" in resolved
            assert resolved["迭代校验高中"].fact_version == "v2"
            assert resolved["迭代校验高中"].confidence_grade == "B_high"
            assert resolved["迭代校验高中"].can_serve_as_safety_anchor is True
    finally:
        await engine.dispose()


def test_end_to_end_recommendations_reports_and_school_endpoints_guardrails(monkeypatch) -> None:
    """Full API integration test covering A/B/C/D schools, D-grade exclusion, safe interception,
    target school warning, graceful uncalibrated fallback, and zero prohibited promise terms."""
    suffix = uuid4().hex[:6]
    school_a = f"P13官方保底高中-{suffix}"
    school_b = f"P13多源稳档高中-{suffix}"
    school_c_safe = f"P13波动保底高中-{suffix}"
    school_c_match = f"P13波动稳档高中-{suffix}"
    school_d_match = f"P13线索待验高中-{suffix}"
    school_d_safe = f"P13线索保底高中-{suffix}"
    school_uncal = f"P13未校准参考高中-{suffix}"

    # Seed calibrated facts into the isolated test database.
    async def _seed_calibrated_facts() -> None:
        async with SessionLocal() as session:
            repo = EvidenceCalibrationRepository(session)
            rows = [
                _make_calibrated_output(
                    school_name=school_a,
                    school_code=f"A{suffix}",
                    grade=ConfidenceGrade.A_OFFICIAL,
                    point_estimate=500.0,
                    interval_low=500.0,
                    interval_high=500.0,
                    rank_low=29500,
                    rank_high=30500,
                    can_enter=True,
                    can_safety=True,
                    platforms=1,
                    neff=1.0,
                    raw_posts=1,
                    publisher="西安市教育考试中心",
                ),
                _make_calibrated_output(
                    school_name=school_b,
                    school_code=f"B{suffix}",
                    grade=ConfidenceGrade.B_HIGH,
                    point_estimate=545.0,
                    interval_low=544.0,
                    interval_high=546.5,
                    rank_low=17000,
                    rank_high=18000,
                    can_enter=True,
                    can_safety=True,
                    platforms=3,
                    neff=6.4,
                    raw_posts=8,
                ),
                _make_calibrated_output(
                    school_name=school_c_safe,
                    school_code=f"CS{suffix}",
                    grade=ConfidenceGrade.C_MEDIUM,
                    point_estimate=505.0,
                    interval_low=501.0,
                    interval_high=509.0,
                    rank_low=28000,
                    rank_high=29500,
                    can_enter=True,
                    can_safety=False,
                    platforms=2,
                    neff=2.4,
                    raw_posts=3,
                    conflict_status=ConflictStatus.MINOR_SPREAD,
                ),
                _make_calibrated_output(
                    school_name=school_c_match,
                    school_code=f"CM{suffix}",
                    grade=ConfidenceGrade.C_MEDIUM,
                    point_estimate=540.0,
                    interval_low=536.0,
                    interval_high=544.0,
                    rank_low=18000,
                    rank_high=19500,
                    can_enter=True,
                    can_safety=False,
                    platforms=2,
                    neff=2.2,
                    raw_posts=3,
                    conflict_status=ConflictStatus.MINOR_SPREAD,
                ),
                _make_calibrated_output(
                    school_name=school_d_match,
                    school_code=f"DM{suffix}",
                    grade=ConfidenceGrade.D_LOW_LEAD,
                    point_estimate=542.0,
                    interval_low=535.0,
                    interval_high=549.0,
                    rank_low=17500,
                    rank_high=19000,
                    can_enter=False,
                    can_safety=False,
                    platforms=1,
                    neff=0.5,
                    raw_posts=1,
                    conflict_status=ConflictStatus.INSUFFICIENT,
                ),
                _make_calibrated_output(
                    school_name=school_d_safe,
                    school_code=f"DS{suffix}",
                    grade=ConfidenceGrade.D_LOW_LEAD,
                    point_estimate=502.0,
                    interval_low=498.0,
                    interval_high=506.0,
                    rank_low=28800,
                    rank_high=29600,
                    can_enter=False,
                    can_safety=False,
                    platforms=1,
                    neff=0.4,
                    raw_posts=1,
                    conflict_status=ConflictStatus.INSUFFICIENT,
                ),
            ]
            for item in rows:
                await repo.upsert_calibrated_fact(item)
            await session.commit()

    def _mock_bundle() -> PublishedReferenceData:
        return PublishedReferenceData(
            reference_year=2025,
            rank_full_mark=640,
            candidate_count=60000,
            rank_points=(
                (640, 1),
                (600, 3000),
                (550, 15000),
                (500, 30000),
                (400, 55000),
                (350, 60000),
            ),
            school_references=(
                PublishedSchoolReference(school_b, 545, "隔离证据", 2025, 17500, 60000),
                PublishedSchoolReference(school_c_match, 540, "隔离证据", 2025, 18500, 60000),
                PublishedSchoolReference(school_d_match, 542, "隔离证据", 2025, 18000, 60000),
                PublishedSchoolReference(school_c_safe, 514, "隔离证据", 2025, 25500, 60000),
                PublishedSchoolReference(school_d_safe, 513, "隔离证据", 2025, 25800, 60000),
                PublishedSchoolReference(school_a, 512, "隔离证据", 2025, 26000, 60000),
                PublishedSchoolReference(school_uncal, 511, "隔离证据", 2025, 26500, 60000),
            ),
        )

    async def _historical(self, *args, **kwargs):
        return _mock_bundle()

    monkeypatch.setattr(PublishedReferenceDataService, "load_historical_bundle", _historical)

    with TestClient(app) as client:
        asyncio.run(_seed_calibrated_facts())

        # 1. School detail endpoints for A/B/C/D and uncalibrated school (parent-facing plain copy)
        resp_a = client.get(f"/api/v1/data/consumer/schools/{school_a}", params={"region": "西安", "reference_year": 2027})
        assert resp_a.status_code == 200, resp_a.text
        data_a = resp_a.json()
        assert data_a["confidence_grade"] == "A_official"
        assert data_a["confidence_label"] == "官方公布"
        assert data_a["display_value_mode"] == "exact"
        assert data_a["safety_anchor_eligible"] is True
        assert data_a["safety_guardrail_warning"] is None
        assert len(data_a["caliber_tags"]["tags"]) == 4
        assert data_a["calibrated_fact"]["display_point_estimate"] == 500.0

        resp_b = client.get(f"/api/v1/data/consumer/schools/{school_b}", params={"region": "西安", "reference_year": 2027})
        assert resp_b.status_code == 200
        data_b = resp_b.json()
        assert data_b["confidence_grade"] == "B_high"
        assert data_b["confidence_label"] == "多方核对"
        assert data_b["display_value_mode"] == "narrow_interval"
        assert data_b["calibrated_fact"]["display_point_estimate"] is None
        assert data_b["calibrated_fact"]["display_interval"] == [544.0, 546.5]
        assert data_b["evidence_disclosure"]["independent_platform_count"] == 3
        assert data_b["evidence_disclosure"]["effective_independent_samples"] == 6.4

        resp_c = client.get(f"/api/v1/data/consumer/schools/{school_c_safe}", params={"region": "西安", "reference_year": 2027})
        assert resp_c.status_code == 200
        data_c = resp_c.json()
        assert data_c["confidence_grade"] == "C_medium"
        assert data_c["confidence_label"] == "区间参考"
        assert data_c["display_value_mode"] == "interval_only"
        assert data_c["calibrated_fact"]["display_point_estimate"] is None
        assert data_c["calibrated_fact"]["display_interval"] == [501.0, 509.0]
        assert data_c["safety_anchor_eligible"] is False
        assert data_c["safety_guardrail_warning"] and "多备一所" in data_c["safety_guardrail_warning"]

        resp_d = client.get(f"/api/v1/data/consumer/schools/{school_d_match}", params={"region": "西安", "reference_year": 2027})
        assert resp_d.status_code == 200
        data_d = resp_d.json()
        assert data_d["confidence_grade"] == "D_low_lead"
        assert data_d["confidence_label"] == "暂缺公开参考"
        assert data_d["display_value_mode"] == "hidden_unverified"
        assert data_d["school_rank_range"] is None
        assert data_d["calibrated_fact"]["display_score_text"] is None
        assert data_d["calibrated_fact"]["display_point_estimate"] is None
        assert data_d["calibrated_fact"]["display_interval"] is None
        assert PARENT_D_GRADE_NOTICE in data_d["evidence_disclosure"]["summary"]
        assert data_d["safety_anchor_eligible"] is False
        assert data_d["safety_guardrail_warning"]
        # N5: D-grade school detail must not leak cutoff line facts
        assert all(fact["field"] != "录取参考线" for fact in data_d["facts"])

        resp_uncal = client.get(f"/api/v1/data/consumer/schools/{school_uncal}", params={"region": "西安", "reference_year": 2027})
        assert resp_uncal.status_code == 200
        data_uncal = resp_uncal.json()
        assert data_uncal["confidence_grade"] is None
        assert data_uncal["confidence_label"] == PARENT_UNCALIBRATED_LABEL
        assert data_uncal["display_value_mode"] == "uncalibrated"
        assert data_uncal["safety_anchor_eligible"] is False
        assert data_uncal["caliber_tags"]["tags"] == ["2026年", "统招", "640分制", PARENT_UNCALIBRATED_LABEL]

        # 2. school-options: D-grade excluded in nearby matching, visible with hidden rank_range in browse (band=all)
        nearby = client.get(
            "/api/v1/data/consumer/school-options",
            params={"region": "西安", "reference_year": 2027, "rank_low": 16000, "rank_high": 32000, "rank": 20000, "band": "nearby"},
        )
        assert nearby.status_code == 200, nearby.text
        nearby_names = {row["name"] for row in nearby.json()["schools"]}
        assert school_d_match not in nearby_names
        assert school_d_safe not in nearby_names
        assert school_b in nearby_names
        assert school_a in nearby_names
        for row in nearby.json()["schools"]:
            assert len(row["caliber_tags"]["tags"]) == 4
        # B4: uncalibrated school with 2025 reference_year MUST pair with 820分制 (never 2025年·640分制)
        uncal_nearby = next(row for row in nearby.json()["schools"] if row["name"] == school_uncal)
        assert uncal_nearby["caliber_tags"]["tags"] == ["2025年", "统招", "820分制", PARENT_UNCALIBRATED_LABEL]

        browse_d = client.get(
            "/api/v1/data/consumer/school-options",
            params={"region": "西安", "reference_year": 2027, "query": school_d_match, "band": "all"},
        )
        assert browse_d.status_code == 200
        d_rows = [row for row in browse_d.json()["schools"] if row["name"] == school_d_match]
        assert len(d_rows) == 1
        assert d_rows[0]["rank_range"] is None
        assert d_rows[0]["ranking_excluded"] is True
        assert d_rows[0]["confidence_grade"] == "D_low_lead"

        # 3. Dashboard & Report with C_medium target school (must warn & never package C/D in safe)
        headers = {"X-Demo-User": f"p1-3-family-{uuid4().hex}"}
        assert client.put(
            "/api/v1/profile",
            headers=headers,
            json={
                "student_name": "小测",
                "junior_school": "碑林示例初中",
                "grade": "初三",
                "cohort_year": 2027,
                "target_school": school_c_safe,
            },
        ).status_code == 200
        created = client.post(
            "/api/v1/exams",
            headers=headers,
            json={
                "name": "四月一模",
                "exam_date": "2027-04-10",
                "total_score": 542,
                "total_full_mark": 640,
                "scores": {"chinese": 102, "math": 106, "english": 104, "physics": 70, "politics": 60, "history": 40, "pe": 60},
                "submission_key": uuid4().hex,
            },
        )
        assert created.status_code == 201, created.text

        dashboard = client.get("/api/v1/dashboard", headers=headers).json()
        forecast = dashboard["forecast"]
        # Legacy Forecast.confidence enum untouched!
        assert forecast["confidence"] in {"low", "medium", "high"}

        for scenario_key in ("current_snapshot", "reasonable_projection"):
            scenario = forecast[scenario_key]
            all_ranked = sum(scenario["school_tiers"].values(), [])
            all_candidates = sum((scenario["school_candidates"] or {}).values(), [])
            # D-grade schools MUST NEVER enter reach/match/safe ranking or representative_schools
            assert school_d_match not in all_ranked
            assert school_d_safe not in all_ranked
            assert school_d_match not in all_candidates
            assert school_d_safe not in all_candidates
            assert school_d_match not in scenario["representative_schools"]
            assert school_d_safe not in scenario["representative_schools"]
            assert any(item["school"] in {school_d_match, school_d_safe} for item in scenario["excluded_unverified_schools"])

            # C_medium and uncalibrated schools MUST NEVER appear in safe anchor tier
            safe_schools = (scenario["school_candidates"] or scenario["school_tiers"]).get("safe", [])
            assert school_c_safe not in safe_schools
            assert school_uncal not in safe_schools
            # A_official school IS eligible as a safe anchor
            assert school_a in safe_schools
            assert scenario["school_guardrails"][school_a]["safety_anchor_eligible"] is True
            assert len(scenario["school_guardrails"][school_a]["caliber_tags"]["tags"]) == 4

            # C_medium safe candidate was intercepted and triggered a gentle safety notice
            intercepted_names = {item["school"] for item in scenario["safety_intercepted_schools"]}
            assert school_c_safe in intercepted_names
            assert scenario["safety_guardrail_warning"]
            assert "暂未列入保底位" in scenario["safety_guardrail_warning"]
            # B4: uncalibrated school inside dashboard guardrails must use 2025年·820分制
            assert scenario["school_guardrails"][school_uncal]["caliber_tags"]["tags"] == [
                "2025年", "统招", "820分制", PARENT_UNCALIBRATED_LABEL
            ]

        # Target school is C_medium: must NOT be packaged as "稳妥", must carry gentle safety notice + 4-element schema
        target = forecast["target_comparison"]
        assert target["school"] == school_c_safe
        assert target["confidence_grade"] == "C_medium"
        assert target["confidence_label"] == "区间参考"
        assert target["safety_anchor_eligible"] is False
        assert target["risk"] != "稳妥"
        assert target["safety_guardrail_warning"] and "多备一所" in target["safety_guardrail_warning"]
        assert len(target["caliber_tags"]["tags"]) == 4
        # N1: report.target_summary must also not retain stale "稳妥" wording for C_medium target
        assert "稳妥" not in dashboard["report"]["target_summary"]

        # Single-exam report JSON & HTML include guardrails, gentle data note, and ZERO internal jargon
        report_id = dashboard["report_id"]
        report_detail = client.get(f"/api/v1/reports/{report_id}", headers=headers).json()
        report_html = client.get(f"/api/v1/reports/{report_id}/html", headers=headers).text
        assert report_detail["content"]["safety_guardrail_warning"]
        assert report_detail["content"]["confidence_guardrails"]["target_guardrail"]["confidence_grade"] == "C_medium"
        assert report_detail["content"]["target_guardrail"]["caliber_tags"]["tags"] == [
            "2026年", "统招", "640分制", "区间参考"
        ]
        assert target["safety_guardrail_warning"] in report_detail["content"]["guardrail_warnings"]
        rendered_html_body = report_html.split("<script")[0]
        assert school_d_match not in rendered_html_body
        assert school_a in rendered_html_body
        assert "数据说明" in rendered_html_body
        assert "2026年统招 · 640分制" in rendered_html_body
        assert target["safety_guardrail_warning"] in rendered_html_body
        assert find_parent_jargon_terms(rendered_html_body) == []

        # 4. Target school is D_low_lead: definite rank range hidden, risk="数据不足", gentle parent notice
        headers_d = {"X-Demo-User": f"p1-3-d-target-{uuid4().hex}"}
        assert client.put(
            "/api/v1/profile",
            headers=headers_d,
            json={
                "student_name": "小验",
                "junior_school": "碑林示例初中",
                "grade": "初三",
                "cohort_year": 2027,
                "target_school": school_d_match,
            },
        ).status_code == 200
        assert client.post(
            "/api/v1/exams",
            headers=headers_d,
            json={
                "name": "四月一模",
                "exam_date": "2027-04-10",
                "total_score": 542,
                "total_full_mark": 640,
                "submission_key": uuid4().hex,
            },
        ).status_code == 201
        dash_d = client.get("/api/v1/dashboard", headers=headers_d).json()
        target_d = dash_d["forecast"]["target_comparison"]
        assert target_d["confidence_grade"] == "D_low_lead"
        assert target_d["risk"] == "数据不足"
        assert target_d["school_rank_range"] is None
        assert PARENT_D_GRADE_NOTICE in target_d["projected_relation"]
        assert target_d["safety_guardrail_warning"]

        # 5. Absolute-promise wording & internal-jargon audit across all parent-facing API outputs
        for label, payload in [
            ("school_a", data_a),
            ("school_b", data_b),
            ("school_c", data_c),
            ("school_d", data_d),
            ("school_uncal", data_uncal),
            ("nearby_options", nearby.json()),
            ("dashboard", dashboard),
            ("report_detail", report_detail),
            ("dashboard_d_target", dash_d),
        ]:
            violations = scan_payload_for_prohibited_terms(payload)
            assert violations == [], f"Prohibited wording in {label}: {violations}"
            jargon_violations = scan_parent_visible_payload_for_jargon(payload)
            assert jargon_violations == [], f"Internal jargon leaked to parent in {label}: {jargon_violations}"
        assert find_prohibited_promise_terms(report_html) == []
        # Verify the detectors themselves catch prohibited promise & jargon terms
        for term in PROHIBITED_PROMISE_TERMS[:5]:
            assert term in find_prohibited_promise_terms(f"该校今年{term}无忧")
        for term in ("C_medium", "D_low_lead", "保底护栏", "保底锚点", "防呆", "校准区间", "多源交叉验证", "N_eff"):
            assert term in PARENT_PROHIBITED_JARGON_TERMS
            assert term in find_parent_jargon_terms(f"测试包含内部术语：{term}")
