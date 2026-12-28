"""Isolated end-to-end and unit tests for P4-3 mid-tier coverage upgrade.

Covers:
  1. Multi-platform strong-consensus B_high qualification path & anti-false-promotion guards
     (L2>=1, >=3 independent platforms, N_eff>=3.0, consistent, no bimodal/failure/dominance/outlier/marketing)
     + offline 116-school calibration distribution check (54 B_high, 41 active C_medium, 5 bimodal C, 16 D).
  2. Calibrated release bridge 95-school preview/publish (`include_active_c_medium=True` vs default `False`),
     strict interception of D_low_lead/downgraded/bimodal/frozen/superseded, `observation` mapping for C_medium
     with `safety_anchor_eligible=False`, digest isolation, and real PublishedReferenceDataService consumption.
  3. Safety guardrail gentle provisional fallback when formal A/B safe anchor count == 0,
     strict exclusion of D/bimodal/downgraded/uncalibrated from provisional safe, priority of formal A/B
     anchors when >=1 exists, and zero parent jargon / zero absolute-promise terms.
  4. `center_gap_v2` safe-match dead-zone elimination (never misclassifying risky schools into safe)
     and default `school_tier_display_limit == 5`.
  5. End-to-end 538.25-score simulation on the 95-school 2026 release proving rich reach/match/safe tiers.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
from pathlib import Path
import sys
from uuid import uuid4

from fastapi import HTTPException
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from activate_p4_2b_models import P4_2B_MODEL_PARAMETER_PATCHES  # noqa: E402
from evaluate_p4_2b_model_upgrade import _load_curves  # noqa: E402

from app.domain.evidence_models import CalibratedAdmissionFact  # noqa: E402
from app.domain.models import Base, DataEvidence, DataFact  # noqa: E402
from app.domain.schemas import DataReleaseCreate  # noqa: E402
from app.services.analysis_model_service import (  # noqa: E402
    DEFAULT_ANNUAL_DISTRIBUTION_PARAMETERS,
    DEFAULT_POSITION_PARAMETERS,
    DEFAULT_SCHOOL_BOUNDARY_PARAMETERS,
)
from app.services.data_service import DataService  # noqa: E402
from app.services.evidence_calibration import (  # noqa: E402
    PROVISIONAL_SAFETY_LABEL,
    AdmissionType,
    AuthorType,
    CalibrationConfig,
    CalibrationScope,
    ConfidenceGrade,
    ConflictStatus,
    CrossValidationContext,
    EffectiveStatus,
    EvidenceTier,
    HistoricalBaseline,
    MetricType,
    RawEvidenceInput,
    ScoreBasis,
    ScoreRankPoint,
    ScoreRankTable,
    apply_forecast_guardrails,
    build_citywide_2026_calibration_contexts,
    load_citywide_dataset_bundle,
    make_citywide_scope,
    preview_calibrated_release,
    publish_calibrated_release,
    run_cross_validation_engine,
    scan_parent_visible_payload_for_jargon,
    scan_payload_for_prohibited_terms,
)
from app.services.evidence_calibration.service import EvidenceCalibrationService  # noqa: E402
from app.services.prediction import (  # noqa: E402
    PUBLIC_CONTROL_LINE_WARNING,
    BaselinePredictionEngine,
    PredictionInput,
)
from app.services.published_reference_data import (  # noqa: E402
    PublishedReferenceData,
    PublishedReferenceDataService,
    PublishedSchoolReference,
)

EVIDENCE_CALIBRATION_JS = (
    REPO_ROOT / "backend" / "admin_portal" / "static" / "evidence-calibration.js"
)


def _make_ev(
    ev_id: str,
    *,
    score: float = 550.0,
    platform: str = "xiaohongshu",
    tier: EvidenceTier = EvidenceTier.L3,
    author_type: AuthorType = AuthorType.MEDIA_VERTICAL,
    has_primary_artifact: bool = False,
    marketing_risk_score: float = 0.0,
    reported_rank: int | None = None,
    origin_cluster_key: str | None = None,
) -> RawEvidenceInput:
    return RawEvidenceInput(
        id=ev_id,
        publish_time=datetime(2026, 8, 5, 10, 0, tzinfo=timezone.utc),
        source_platform=platform,
        source_post_id=f"post-{ev_id}",
        author_id_hash=f"author-{ev_id}",
        author_type=author_type,
        source_tier=tier,
        has_primary_artifact=has_primary_artifact,
        city="西安",
        admission_unit="西安城六区",
        district="未央区",
        school_name="测试城六区高中",
        school_code="010599",
        campus="本部",
        reference_year=2026,
        batch="第二批次",
        admission_type=AdmissionType.GENERAL,
        metric_type=MetricType.CUTOFF_SCORE,
        raw_value=str(score),
        numeric_min=score,
        numeric_max=score,
        score_full_mark=640.0,
        score_basis=ScoreBasis.WITH_PE,
        reported_rank=reported_rank,
        origin_cluster_key=origin_cluster_key,
        marketing_risk_score=marketing_risk_score,
    )


def _base_scope() -> CalibrationScope:
    return CalibrationScope(
        city="西安",
        admission_unit="西安城六区",
        district="未央区",
        school_name="测试城六区高中",
        school_code="010599",
        campus="本部",
        reference_year=2026,
        batch="第二批次",
        admission_type=AdmissionType.GENERAL,
        metric_type=MetricType.CUTOFF_SCORE,
    )


def _rank_table_640() -> ScoreRankTable:
    return ScoreRankTable(
        year=2026,
        score_full_mark=640.0,
        total_candidates=80547,
        points=[
            ScoreRankPoint(score=633.0, cumulative_rank=50),
            ScoreRankPoint(score=600.0, cumulative_rank=10100),
            ScoreRankPoint(score=550.0, cumulative_rank=35740),
            ScoreRankPoint(score=511.0, cumulative_rank=50541),
        ],
    )


# ---------------------------------------------------------------------------
# 1. Multi-Platform Strong-Consensus B_high Upgrade & Anti-False-Promotion
# ---------------------------------------------------------------------------


def test_p4_3_multiplatform_consensus_b_high_positive_and_negative_guards() -> None:
    scope = _base_scope()
    ctx = CrossValidationContext(target_score_full_mark=640.0, score_rank_tables=[_rank_table_640()])

    # Positive: 1 L2 + 2 L3 across 3 distinct platforms, consistent, N_eff=3.0 -> B_high + safety_anchor
    pos = run_cross_validation_engine(
        scope,
        [
            _make_ev("p1", score=550.0, platform="admission_image_archive", tier=EvidenceTier.L2, has_primary_artifact=True),
            _make_ev("p2", score=550.2, platform="xiaohongshu", tier=EvidenceTier.L3),
            _make_ev("p3", score=550.4, platform="wechat_mp", tier=EvidenceTier.L3),
        ],
        ctx,
    )
    assert pos.confidence_grade == ConfidenceGrade.B_HIGH
    assert pos.effective_status == EffectiveStatus.ACTIVE
    assert pos.can_enter_prediction_model is True
    assert pos.can_serve_as_safety_anchor is True
    assert pos.point_estimate == pytest.approx(550.0, abs=0.5)
    assert pos.step_audit_log_json[-1]["details"]["b_high_qualification_path"] == "multiplatform_consensus"

    # Negative 1: 0 L2 (3 platforms all L3) -> MUST NOT promote to B_high!
    no_l2 = run_cross_validation_engine(
        scope,
        [
            _make_ev("nl1", score=550.0, platform="xiaohongshu", tier=EvidenceTier.L3),
            _make_ev("nl2", score=550.1, platform="wechat_mp", tier=EvidenceTier.L3),
            _make_ev("nl3", score=550.2, platform="baijiahao", tier=EvidenceTier.L3),
        ],
        ctx,
    )
    assert no_l2.confidence_grade == ConfidenceGrade.C_MEDIUM
    assert no_l2.can_serve_as_safety_anchor is False

    # Negative 2: Only 2 independent platforms (even with 3 clusters & 1 L2) -> MUST NOT promote!
    two_plats = run_cross_validation_engine(
        scope,
        [
            _make_ev("tp1", score=550.0, platform="admission_image_archive", tier=EvidenceTier.L2, has_primary_artifact=True),
            _make_ev("tp2", score=550.2, platform="wechat_mp", tier=EvidenceTier.L3),
            _make_ev("tp3", score=550.3, platform="wechat_mp", tier=EvidenceTier.L3),
        ],
        ctx,
    )
    assert two_plats.confidence_grade == ConfidenceGrade.C_MEDIUM
    assert two_plats.can_serve_as_safety_anchor is False

    # Negative 3: minor_spread (>3.2pt spread) across 4 platforms -> MUST NOT promote!
    spread = run_cross_validation_engine(
        scope,
        [
            _make_ev("sp1", score=548.0, platform="admission_image_archive", tier=EvidenceTier.L2, has_primary_artifact=True),
            _make_ev("sp2", score=550.0, platform="xiaohongshu", tier=EvidenceTier.L3),
            _make_ev("sp3", score=552.0, platform="wechat_mp", tier=EvidenceTier.L3),
            _make_ev("sp4", score=552.5, platform="baijiahao", tier=EvidenceTier.L3),
        ],
        ctx,
    )
    assert spread.conflict_status == ConflictStatus.MINOR_SPREAD
    assert spread.confidence_grade == ConfidenceGrade.C_MEDIUM
    assert spread.can_serve_as_safety_anchor is False

    # Negative 4: bimodal_split across 4 platforms -> downgraded C_medium, never B_high!
    bimodal = run_cross_validation_engine(
        scope,
        [
            _make_ev("bm1", score=545.0, platform="admission_image_archive", tier=EvidenceTier.L2, has_primary_artifact=True),
            _make_ev("bm2", score=545.2, platform="xiaohongshu", tier=EvidenceTier.L3),
            _make_ev("bm3", score=555.0, platform="wechat_mp", tier=EvidenceTier.L3),
            _make_ev("bm4", score=555.2, platform="baijiahao", tier=EvidenceTier.L3),
        ],
        ctx,
    )
    assert bimodal.conflict_status == ConflictStatus.BIMODAL_SPLIT
    assert bimodal.confidence_grade == ConfidenceGrade.C_MEDIUM
    assert bimodal.effective_status == EffectiveStatus.DOWNGRADED
    assert bimodal.can_enter_prediction_model is False
    assert bimodal.can_serve_as_safety_anchor is False

    # Negative 5: marketing / agency accounts across 3 platforms -> capped, NEVER B_high!
    mkt = run_cross_validation_engine(
        scope,
        [
            _make_ev(
                "mk1",
                score=550.0,
                platform="xiaohongshu",
                tier=EvidenceTier.L2,
                author_type=AuthorType.AGENCY_SUSPECTED,
                marketing_risk_score=0.85,
            ),
            _make_ev(
                "mk2",
                score=550.1,
                platform="wechat_mp",
                tier=EvidenceTier.L3,
                author_type=AuthorType.AGENCY_SUSPECTED,
                marketing_risk_score=0.85,
            ),
            _make_ev(
                "mk3",
                score=550.2,
                platform="douyin",
                tier=EvidenceTier.L3,
                author_type=AuthorType.AGENCY_SUSPECTED,
                marketing_risk_score=0.85,
            ),
        ],
        ctx,
    )
    assert mkt.confidence_grade == ConfidenceGrade.D_LOW_LEAD
    assert mkt.can_serve_as_safety_anchor is False

    # Negative 6: validation check failed -> NEVER B_high!
    fail_ctx = CrossValidationContext(
        target_score_full_mark=640.0,
        score_rank_tables=[_rank_table_640()],
        historical_baselines=[
            HistoricalBaseline(reference_year=2025, cutoff_rank=12000, cutoff_percentile=12000 / 80547),
        ],
    )
    failed = run_cross_validation_engine(
        scope,
        [
            _make_ev("fl1", score=550.0, platform="admission_image_archive", tier=EvidenceTier.L2, has_primary_artifact=True),
            _make_ev("fl2", score=550.1, platform="xiaohongshu", tier=EvidenceTier.L3),
            _make_ev("fl3", score=550.2, platform="wechat_mp", tier=EvidenceTier.L3),
        ],
        fail_ctx,
    )
    assert failed.confidence_grade != ConfidenceGrade.B_HIGH
    assert failed.can_serve_as_safety_anchor is False

    # Negative 7: single-cluster dominance (>50% raw posts in one cluster) -> NEVER B_high!
    dom = run_cross_validation_engine(
        scope,
        [
            _make_ev("dm1", score=550.0, platform="admission_image_archive", tier=EvidenceTier.L2, has_primary_artifact=True, origin_cluster_key="same-cl"),
            _make_ev("dm2", score=550.0, platform="admission_image_archive", tier=EvidenceTier.L3, origin_cluster_key="same-cl"),
            _make_ev("dm3", score=550.0, platform="admission_image_archive", tier=EvidenceTier.L3, origin_cluster_key="same-cl"),
            _make_ev("dm4", score=550.1, platform="xiaohongshu", tier=EvidenceTier.L3),
            _make_ev("dm5", score=550.2, platform="wechat_mp", tier=EvidenceTier.L3),
        ],
        ctx,
    )
    assert dom.confidence_grade == ConfidenceGrade.C_MEDIUM
    assert dom.effective_status == EffectiveStatus.DOWNGRADED
    assert dom.can_serve_as_safety_anchor is False


def test_p4_3_citywide_116_offline_distribution_exact_and_no_false_promotions() -> None:
    bundle = load_citywide_dataset_bundle(REPO_ROOT)
    contexts = build_citywide_2026_calibration_contexts(bundle)
    by_key: dict[tuple[str, str], list[RawEvidenceInput]] = {}
    for item in bundle.all_raw_evidence:
        if item.reference_year == 2026 and item.metric_type == MetricType.CUTOFF_SCORE and item.school_id:
            by_key.setdefault((item.school_id, item.admission_type.value), []).append(
                RawEvidenceInput(**item.model_dump())
            )

    b_high = []
    active_c = []
    downgraded_c = []
    d_low = []
    for spec in bundle.schools:
        evs = by_key.get((spec.school_id, "统招"), [])
        out = run_cross_validation_engine(
            make_citywide_scope(spec, reference_year=2026, admission_type=AdmissionType.GENERAL),
            evs,
            context=contexts[spec.school_id],
        )
        if out.confidence_grade == ConfidenceGrade.B_HIGH:
            assert out.effective_status == EffectiveStatus.ACTIVE
            assert out.conflict_status == ConflictStatus.CONSISTENT
            assert out.independent_platform_count >= 3
            assert out.effective_independent_samples >= 3.0
            b_high.append(out)
        elif out.confidence_grade == ConfidenceGrade.C_MEDIUM:
            assert out.can_serve_as_safety_anchor is False
            if out.effective_status == EffectiveStatus.ACTIVE:
                active_c.append(out)
            else:
                downgraded_c.append(out)
        else:
            assert out.confidence_grade == ConfidenceGrade.D_LOW_LEAD
            assert out.can_enter_prediction_model is False
            assert out.can_serve_as_safety_anchor is False
            d_low.append(out)

    assert len(b_high) == 54
    assert sum(1 for r in b_high if r.can_serve_as_safety_anchor) == 52
    assert len(active_c) == 41
    assert len(downgraded_c) == 5
    assert len(d_low) == 16
    assert len(b_high) + len(active_c) == 95


# ---------------------------------------------------------------------------
# 2. Release Bridge 95-School Preview/Publish & Safety Gate Verification
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_p4_3_release_bridge_95_schools_and_end_to_end_538_25_coverage(tmp_path: Path) -> None:
    db_path = tmp_path / f"p4_3_95_schools_{uuid4().hex}.db"
    db_url = f"sqlite+aiosqlite:///{db_path}"
    engine = create_async_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    try:
        research_dir = REPO_ROOT / "docs/business/evidence/phase2-20261125"
        _, _, pts_2026, pop_2026 = _load_curves(research_dir)
        bundle = load_citywide_dataset_bundle(REPO_ROOT)
        contexts = build_citywide_2026_calibration_contexts(bundle)

        async with factory() as session:
            # 1. Seed base 2026 DataRelease with 2026 curve (no schools yet)
            ev = DataEvidence(title="2026城六区一分一段曲线基线", created_by="p4-3-test")
            session.add(ev)
            await session.flush()

            curve_fact = DataFact(
                fact_type="admission",
                entity_name="西安城六区",
                field="一分一段参考点",
                region="西安",
                reference_year=2026,
                scope={"admission_unit": "西安城六区"},
                value={
                    "points": [[s, r] for s, r in pts_2026],
                    "max_score": 640,
                    "candidate_count": pop_2026,
                    "population_basis": "estimated_from_reference_table",
                    "source": "2026西安城六区一分一段参考",
                },
                evidence_ids=[ev.id],
                confidence="official",
                status="approved",
                created_by="p4-3-test",
                reviewed_by="p4-3-test",
            )
            session.add(curve_fact)
            await session.flush()

            await DataService(session).publish_release(
                DataReleaseCreate(
                    name="2026 西安城六区基线曲线包",
                    region="西安",
                    reference_year=2026,
                    fact_ids=[curve_fact.id],
                    environment="production",
                    data_purpose="forecast",
                    usable_for_prediction=True,
                ),
                actor="p4-3-test",
            )

            # 2. Ingest & calibrate all 116 Xi'an schools
            cal_svc = EvidenceCalibrationService(session)
            await cal_svc.ingest_raw_evidence(bundle.all_raw_evidence, commit=False)
            for spec in bundle.schools:
                await cal_svc.calibrate_scope(
                    make_citywide_scope(spec, reference_year=2026, admission_type=AdmissionType.GENERAL),
                    context=contexts[spec.school_id],
                    fact_version="p4_3_citywide_v1",
                    commit=False,
                )
            await session.commit()

            # 3. Default preview (include_active_c_medium=False): ONLY 54 B_high eligible, 41 active C_medium intercepted!
            prev_ab = await preview_calibrated_release(
                session, region="西安", reference_year=2026, include_active_c_medium=False
            )
            assert prev_ab.include_active_c_medium is False
            assert prev_ab.eligible_count == 54
            assert prev_ab.eligible_high_confidence_count == 54
            assert prev_ab.eligible_c_medium_count == 0
            assert prev_ab.intercepted_counts["C_medium"] == 41
            assert prev_ab.intercepted_counts["downgraded"] == 18  # 5 bimodal C + 13 downgraded D
            assert prev_ab.intercepted_counts["frozen_anomaly"] == 3
            assert prev_ab.intercepted_counts["total_intercepted"] == 62

            # 4. Expanded preview (include_active_c_medium=True): 54 B_high + 41 active C_medium = 95 schools!
            prev_95 = await preview_calibrated_release(
                session, region="西安", reference_year=2026, include_active_c_medium=True
            )
            assert prev_95.include_active_c_medium is True
            assert prev_95.eligible_count == 95
            assert prev_95.eligible_high_confidence_count == 54
            assert prev_95.eligible_c_medium_count == 41
            assert prev_95.intercepted_counts["C_medium"] == 0
            assert prev_95.intercepted_counts["downgraded"] == 18  # 5 bimodal C + 13 downgraded D
            assert prev_95.intercepted_counts["frozen_anomaly"] == 3
            assert prev_95.intercepted_counts["total_intercepted"] == 21
            assert prev_95.can_publish is True
            assert prev_95.preview_digest != prev_ab.preview_digest

            # Digest from AB-only preview MUST be rejected when publishing with include_active_c_medium=True!
            with pytest.raises(HTTPException) as digest_exc:
                await publish_calibrated_release(
                    session,
                    region="西安",
                    reference_year=2026,
                    include_active_c_medium=True,
                    expected_preview_digest=prev_ab.preview_digest,
                )
            assert digest_exc.value.status_code == 409

            # 5. Publish all 95 active schools into DataRelease
            pub = await publish_calibrated_release(
                session,
                region="西安",
                reference_year=2026,
                include_active_c_medium=True,
                actor="p4-3-ops",
                release_note="P4-3 95校增量发布测试",
                expected_preview_digest=prev_95.preview_digest,
            )
            assert pub.include_active_c_medium is True
            assert pub.published_high_confidence_count == 54
            assert pub.published_c_medium_count == 41
            assert pub.published_fact_count == 96  # 1 curve + 95 schools

            # Verify C_medium DataFacts are strictly `observation` + `safety_anchor_eligible=False` (never official/verified)
            c_facts = list(
                (
                    await session.scalars(
                        select(DataFact).where(DataFact.id.in_(pub.published_data_fact_ids))
                    )
                ).all()
            )
            by_grade = {"B_high": [], "C_medium": []}
            for df in c_facts:
                g = (df.scope or {}).get("confidence_grade")
                by_grade[g].append(df)
            assert len(by_grade["B_high"]) == 54
            assert len(by_grade["C_medium"]) == 41
            assert all(df.confidence == "verified" for df in by_grade["B_high"])
            assert all(
                df.confidence == "observation"
                and df.scope.get("safety_anchor_eligible") is False
                and df.value.get("interval_only_reference") is True
                for df in by_grade["C_medium"]
            )

            # 6. Consume via PublishedReferenceDataService and run end-to-end 538.25 prediction + guardrails!
            ref_bundle = await PublishedReferenceDataService(session).load_historical_bundle("西安", 2027)
            assert ref_bundle is not None
            assert len(ref_bundle.school_references) == 95

            v2_position_params = {
                **DEFAULT_POSITION_PARAMETERS,
                **P4_2B_MODEL_PARAMETER_PATCHES["position"],
                **P4_2B_MODEL_PARAMETER_PATCHES["exam_scenarios"],
            }
            v2_annual_params = {
                **DEFAULT_ANNUAL_DISTRIBUTION_PARAMETERS,
                **P4_2B_MODEL_PARAMETER_PATCHES["annual_distribution"],
            }
            v2_boundary_params = {
                **DEFAULT_SCHOOL_BOUNDARY_PARAMETERS,
                **P4_2B_MODEL_PARAMETER_PATCHES["school_boundary"],
            }
            pred_engine = BaselinePredictionEngine(
                ref_bundle,
                position_parameters=v2_position_params,
                annual_distribution_parameters=v2_annual_params,
                school_boundary_parameters=v2_boundary_params,
            )
            forecast = pred_engine.predict(
                PredictionInput(
                    total_score=538.25,
                    total_full_mark=640.0,
                    physical_score=60.0,
                    score_includes_pe=True,
                    class_rank=None,
                    target_school=None,
                    analysis_year=2027,
                    analysis_date=date(2026, 12, 28),
                    admission_region="西安城六区",
                )
            )
            cal_rows = list((await session.scalars(select(CalibratedAdmissionFact))).all())
            cal_map = {r.school_name: r for r in cal_rows if r.effective_status != "superseded"}
            apply_forecast_guardrails(
                forecast,
                cal_map,
                region="西安城六区",
                fallback_year=2026,
                fallback_full_mark=640.0,
                display_limit=5,
            )
            snap = forecast.current_snapshot
            assert snap is not None
            # 538.25 must now have rich reach / match / safe tiers (never 冲0 / 保0)!
            assert len(snap.school_tiers["reach"]) >= 3
            assert len(snap.school_tiers["match"]) >= 4
            assert len(snap.school_tiers["safe"]) >= 3
            assert snap.safety_anchor_eligible is True
            assert len(snap.school_tiers["reach"]) <= 5
            assert len(snap.school_tiers["match"]) <= 5
            assert len(snap.school_tiers["safe"]) <= 5

            # 7. Verify 515.0 score hits public control line hard constraint: match == 0, safe == 0!
            forecast_515 = pred_engine.predict(
                PredictionInput(
                    total_score=515.0,
                    total_full_mark=640.0,
                    physical_score=60.0,
                    score_includes_pe=True,
                    class_rank=None,
                    target_school=None,
                    analysis_year=2027,
                    analysis_date=date(2026, 12, 28),
                    admission_region="西安城六区",
                )
            )
            apply_forecast_guardrails(
                forecast_515,
                cal_map,
                region="西安城六区",
                fallback_year=2026,
                fallback_full_mark=640.0,
                display_limit=5,
            )
            snap_515 = forecast_515.current_snapshot
            assert snap_515 is not None
            assert snap_515.school_tiers["match"] == []
            assert snap_515.school_tiers["safe"] == []
            assert snap_515.school_candidates["match"] == []
            assert snap_515.school_candidates["safe"] == []
            assert snap_515.fallback_safe_schools == []
            assert len(snap_515.school_tiers["reach"]) >= 1
            assert snap_515.safety_guardrail_warning == PUBLIC_CONTROL_LINE_WARNING
            assert any("普高控制线" in r for r in snap_515.parent_reasons)
            assert any(
                fit.get("label") == "压线观察"
                for fit in snap_515.school_fit.values()
            )
            dumped_515 = forecast_515.model_dump(mode="json")
            assert scan_parent_visible_payload_for_jargon(dumped_515) == []
            assert scan_payload_for_prohibited_terms(dumped_515) == []
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 3. Guardrail Gentle Provisional Fallback vs Formal A/B Anchor Priority
# ---------------------------------------------------------------------------


def _make_fact_row(
    school_name: str,
    grade: str,
    *,
    effective_status: str = "active",
    conflict_status: str = "consistent",
    can_enter: bool = True,
    can_safety: bool = False,
    low: float = 528.0,
    high: float = 532.0,
) -> CalibratedAdmissionFact:
    return CalibratedAdmissionFact(
        id=str(uuid4()),
        city="西安",
        admission_unit="西安城六区",
        school_name=school_name,
        school_code=f"C{uuid4().hex[:5]}",
        campus="本部",
        reference_year=2026,
        batch="第二批次",
        admission_type="统招",
        metric_type="cutoff_score",
        point_estimate=(low + high) / 2.0 if grade in ("A_official", "B_high") else None,
        interval_low=low,
        interval_high=high,
        score_full_mark=640.0,
        highest_evidence_tier="L2",
        raw_post_count=3,
        effective_independent_samples=2.0 if grade == "C_medium" else 4.0,
        independent_platform_count=2 if grade == "C_medium" else 4,
        independent_cluster_count=2 if grade == "C_medium" else 4,
        confidence_grade=grade,
        confidence_score=0.58 if grade == "C_medium" else 0.85,
        can_enter_prediction_model=can_enter,
        can_serve_as_safety_anchor=can_safety,
        conflict_status=conflict_status,
        effective_status=effective_status,
    )


def _build_synthetic_forecast_for_guardrails(safe_names: list[str]):
    refs = [
        PublishedSchoolReference("冲刺甲校", 565.0, "测试", 2026, 26000, 80547, admission_type="统招"),
        PublishedSchoolReference("稳档乙校", 545.0, "测试", 2026, 36000, 80547, admission_type="统招"),
    ]
    for idx, name in enumerate(safe_names):
        refs.append(
            PublishedSchoolReference(
                name, 530.0 - idx * 0.5, "测试", 2026, 42000 + idx * 300, 80547, admission_type="统招"
            )
        )
    ref_data = PublishedReferenceData(
        reference_year=2026,
        rank_full_mark=640.0,
        candidate_count=80547,
        rank_points=((640, 1), (580, 20000), (545, 36000), (530, 42000), (510, 51000)),
        school_references=tuple(refs),
    )
    v2_pos = {**DEFAULT_POSITION_PARAMETERS, **P4_2B_MODEL_PARAMETER_PATCHES["position"]}
    v2_bnd = {**DEFAULT_SCHOOL_BOUNDARY_PARAMETERS, **P4_2B_MODEL_PARAMETER_PATCHES["school_boundary"]}
    engine = BaselinePredictionEngine(ref_data, position_parameters=v2_pos, school_boundary_parameters=v2_bnd)
    return engine.predict(
        PredictionInput(
            total_score=545.0,
            total_full_mark=640.0,
            physical_score=60.0,
            score_includes_pe=True,
            class_rank=None,
            target_school=None,
            analysis_year=2027,
            analysis_date=date(2026, 12, 28),
        )
    )


def test_p4_3_guardrail_gentle_provisional_fallback_and_formal_anchor_priority() -> None:
    # Case A: ZERO formal A/B safe anchors; safe pool has active C_medium + bimodal C + D_low_lead + uncalibrated
    safe_pool = ["活跃C保底1", "活跃C保底2", "双峰C保底", "D级线索保底", "未校准保底"]
    forecast_a = _build_synthetic_forecast_for_guardrails(safe_pool)
    cal_map_a = {
        "冲刺甲校": _make_fact_row("冲刺甲校", "B_high", can_safety=True, low=564.0, high=566.0),
        "稳档乙校": _make_fact_row("稳档乙校", "B_high", can_safety=True, low=544.0, high=546.0),
        "活跃C保底1": _make_fact_row("活跃C保底1", "C_medium", effective_status="active", conflict_status="consistent", can_enter=True, can_safety=False),
        "活跃C保底2": _make_fact_row("活跃C保底2", "C_medium", effective_status="active", conflict_status="minor_spread", can_enter=True, can_safety=False),
        "双峰C保底": _make_fact_row("双峰C保底", "C_medium", effective_status="downgraded", conflict_status="bimodal_split", can_enter=False, can_safety=False),
        "D级线索保底": _make_fact_row("D级线索保底", "D_low_lead", effective_status="downgraded", conflict_status="insufficient", can_enter=False, can_safety=False),
    }
    apply_forecast_guardrails(forecast_a, cal_map_a, region="西安城六区", fallback_year=2026, fallback_full_mark=640.0)
    snap_a = forecast_a.current_snapshot
    assert snap_a is not None
    # Strict count isolation: formal `safe` tier/candidates remain empty (`保 0 所`),
    # while active non-bimodal C_medium schools are exposed exclusively in `fallback_safe_schools`.
    assert PROVISIONAL_SAFETY_LABEL == "参考备选·建议核实当年招生要求"
    assert snap_a.school_tiers["safe"] == []
    assert snap_a.school_candidates["safe"] == []
    assert forecast_a.confidence_guardrail_summary["safety_anchor_count"] == 0
    assert len(snap_a.fallback_safe_schools) == 2
    assert forecast_a.confidence_guardrail_summary["provisional_safe_count"] >= 2
    assert [item["school"] for item in snap_a.fallback_safe_schools] == ["活跃C保底1", "活跃C保底2"]
    assert all(item["is_provisional_safety"] is True for item in snap_a.fallback_safe_schools)
    assert all(item["safety_anchor_eligible"] is False for item in snap_a.fallback_safe_schools)
    assert all(item["provisional_safety_label"] == PROVISIONAL_SAFETY_LABEL for item in snap_a.fallback_safe_schools)
    # Formal safety_anchor_eligible remains strictly False!
    assert snap_a.safety_anchor_eligible is False
    assert snap_a.school_guardrails["活跃C保底1"]["safety_anchor_eligible"] is False
    assert snap_a.school_guardrails["活跃C保底1"]["is_provisional_safety"] is True
    # Excluded / disallowed schools never leak into safe or fallback_safe_schools
    for forbidden in ("双峰C保底", "D级线索保底", "未校准保底"):
        assert forbidden not in snap_a.school_tiers["safe"]
        assert forbidden not in [item["school"] for item in snap_a.fallback_safe_schools]
    # Intercepted list semantic preserved
    assert "活跃C保底1" in {item["school"] for item in snap_a.safety_intercepted_schools}
    assert snap_a.safety_guardrail_warning is not None
    assert "参考备选" in snap_a.safety_guardrail_warning
    assert "建议核实当年招生要求" in snap_a.safety_guardrail_warning
    # Zero jargon & zero absolute-promise wording!
    dumped_a = forecast_a.model_dump(mode="json")
    assert scan_parent_visible_payload_for_jargon(dumped_a) == []
    assert scan_payload_for_prohibited_terms(dumped_a) == []

    # Case B: >=1 formal B_high safe anchor exists -> MUST prioritize B_high, NEVER mix C_medium into safe!
    forecast_b = _build_synthetic_forecast_for_guardrails(["正式B保底", "活跃C保底1"])
    cal_map_b = {
        "冲刺甲校": _make_fact_row("冲刺甲校", "B_high", can_safety=True, low=564.0, high=566.0),
        "稳档乙校": _make_fact_row("稳档乙校", "B_high", can_safety=True, low=544.0, high=546.0),
        "正式B保底": _make_fact_row("正式B保底", "B_high", can_safety=True, low=529.0, high=531.0),
        "活跃C保底1": _make_fact_row("活跃C保底1", "C_medium", effective_status="active", conflict_status="consistent", can_enter=True, can_safety=False),
    }
    apply_forecast_guardrails(forecast_b, cal_map_b, region="西安城六区", fallback_year=2026, fallback_full_mark=640.0)
    snap_b = forecast_b.current_snapshot
    assert snap_b is not None
    assert snap_b.safety_anchor_eligible is True
    assert snap_b.school_tiers["safe"] == ["正式B保底"]
    assert snap_b.fallback_safe_schools == []
    assert "活跃C保底1" not in snap_b.school_tiers["safe"]


@pytest.mark.asyncio
async def test_p4_3_active_c_medium_conflict_status_explicit_allowlist(tmp_path: Path) -> None:
    """Explicit allowlist (`consistent`, `minor_spread`) rejects empty/None/unknown conflict_status in both bridge and guardrails."""
    # 1. Guardrails check: empty / None / unknown conflict_status must NOT enter fallback_safe_schools
    safe_pool = ["合法C一致", "合法C微幅", "空冲突C校", "未知冲突C校", "空值冲突C校"]
    forecast = _build_synthetic_forecast_for_guardrails(safe_pool)
    cal_map = {
        "冲刺甲校": _make_fact_row("冲刺甲校", "B_high", can_safety=True, low=564.0, high=566.0),
        "稳档乙校": _make_fact_row("稳档乙校", "B_high", can_safety=True, low=544.0, high=546.0),
        "合法C一致": _make_fact_row("合法C一致", "C_medium", effective_status="active", conflict_status="consistent", can_enter=True, can_safety=False),
        "合法C微幅": _make_fact_row("合法C微幅", "C_medium", effective_status="active", conflict_status="minor_spread", can_enter=True, can_safety=False),
        "空冲突C校": _make_fact_row("空冲突C校", "C_medium", effective_status="active", conflict_status="", can_enter=True, can_safety=False),
        "未知冲突C校": _make_fact_row("未知冲突C校", "C_medium", effective_status="active", conflict_status="unknown_state", can_enter=True, can_safety=False),
        "空值冲突C校": _make_fact_row("空值冲突C校", "C_medium", effective_status="active", conflict_status="consistent", can_enter=True, can_safety=False),
    }
    cal_map["空值冲突C校"].conflict_status = None  # type: ignore[assignment]
    apply_forecast_guardrails(forecast, cal_map, region="西安城六区", fallback_year=2026, fallback_full_mark=640.0)
    snap = forecast.current_snapshot
    assert snap is not None
    assert snap.school_tiers["safe"] == []
    fallback_names = [item["school"] for item in snap.fallback_safe_schools]
    assert fallback_names == ["合法C一致", "合法C微幅"]

    # 2. Release bridge check: empty / unknown conflict_status on active C_medium must be intercepted
    db_path = tmp_path / f"p4_3_allowlist_{uuid4().hex}.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with factory() as session:
            session.add_all(
                [
                    _make_fact_row("桥接C一致", "C_medium", effective_status="active", conflict_status="consistent", can_enter=True, can_safety=False),
                    _make_fact_row("桥接C微幅", "C_medium", effective_status="active", conflict_status="minor_spread", can_enter=True, can_safety=False),
                    _make_fact_row("桥接C空串", "C_medium", effective_status="active", conflict_status="", can_enter=True, can_safety=False),
                    _make_fact_row("桥接C未知", "C_medium", effective_status="active", conflict_status="unrecognized_conflict", can_enter=True, can_safety=False),
                ]
            )
            await session.commit()
            preview = await preview_calibrated_release(
                session, region="西安", reference_year=2026, include_active_c_medium=True
            )
            eligible_names = {item.school_name for item in preview.diff_items}
            assert eligible_names == {"桥接C一致", "桥接C微幅"}
            assert preview.eligible_count == 2
            assert preview.eligible_c_medium_count == 2
            assert preview.intercepted_counts["bimodal_or_conflict"] == 2
    finally:
        await engine.dispose()


def test_p4_3_explicit_public_control_line_hard_constraint_edge_zone() -> None:
    """Explicit public control line (518.0): scores < 521.0 (below or <3pt above) forbid `match`/`safe` and downgrade to `reach`."""
    ref_data = PublishedReferenceData(
        reference_year=2026,
        rank_full_mark=640.0,
        candidate_count=80547,
        rank_points=((640, 1), (560, 30000), (530, 42000), (518, 47500), (510, 51000)),
        public_control_line_score=518.0,
        school_references=(
            PublishedSchoolReference("压线一中", 518.0, "测试", 2026, 47500, 80547, admission_type="统招"),
            PublishedSchoolReference("压线二中", 520.0, "测试", 2026, 46600, 80547, admission_type="统招"),
            PublishedSchoolReference("中档三中", 535.0, "测试", 2026, 40200, 80547, admission_type="统招"),
        ),
    )
    v2_pos = {**DEFAULT_POSITION_PARAMETERS, **P4_2B_MODEL_PARAMETER_PATCHES["position"]}
    v2_bnd = {**DEFAULT_SCHOOL_BOUNDARY_PARAMETERS, **P4_2B_MODEL_PARAMETER_PATCHES["school_boundary"]}
    engine = BaselinePredictionEngine(ref_data, position_parameters=v2_pos, school_boundary_parameters=v2_bnd)

    # 515.0 (below 518) and 520.0 (only +2.0 above 518, within <3pt edge risk zone) -> match == [] & safe == []
    for edge_score in (515.0, 520.0):
        fc = engine.predict(
            PredictionInput(
                total_score=edge_score,
                total_full_mark=640.0,
                physical_score=60.0,
                score_includes_pe=True,
                class_rank=None,
                target_school=None,
                analysis_year=2027,
                analysis_date=date(2026, 12, 28),
            )
        )
        snap = fc.current_snapshot
        assert snap is not None
        assert snap.school_tiers["match"] == []
        assert snap.school_tiers["safe"] == []
        assert snap.school_candidates["match"] == []
        assert snap.school_candidates["safe"] == []
        assert snap.safety_guardrail_warning == PUBLIC_CONTROL_LINE_WARNING
        assert any("普高控制线" in reason for reason in snap.parent_reasons)
        dumped = fc.model_dump(mode="json")
        assert scan_parent_visible_payload_for_jargon(dumped) == []
        assert scan_payload_for_prohibited_terms(dumped) == []

    # 535.0 (well above 518 + 3 = 521) -> NOT restricted, `match` works normally
    fc_normal = engine.predict(
        PredictionInput(
            total_score=535.0,
            total_full_mark=640.0,
            physical_score=60.0,
            score_includes_pe=True,
            class_rank=None,
            target_school=None,
            analysis_year=2027,
            analysis_date=date(2026, 12, 28),
        )
    )
    assert fc_normal.current_snapshot is not None
    assert "中档三中" in fc_normal.current_snapshot.school_tiers["match"]
    assert fc_normal.current_snapshot.safety_guardrail_warning != PUBLIC_CONTROL_LINE_WARNING


# ---------------------------------------------------------------------------
# 4. center_gap_v2 Dead-Zone Bridging & Default Display Limit = 5
# ---------------------------------------------------------------------------


def test_p4_3_center_gap_v2_eliminates_match_safe_dead_zone_and_limit_is_5() -> None:
    v2_pos = {**DEFAULT_POSITION_PARAMETERS, **P4_2B_MODEL_PARAMETER_PATCHES["position"]}
    engine = BaselinePredictionEngine(position_parameters=v2_pos)
    axis = 80547
    student_center = 40845
    student_range = (38300, 43318)

    # Dead-zone school (below_center = 2203 > match_r=1772, hw=3444 -> edge_margin = 481 < safe_edge_r=967)
    # Previously returned None; must now bridge smoothly into `match` (never misclassified as `safe`)!
    bridged = engine._school_fit(student_range, (39604, 46492), axis, student_center=student_center)
    assert bridged is not None
    assert bridged[0] == "match"
    assert bridged[2] == "正常发挥有一定余量"

    # Strong safe school (below_center = 3500, hw = 3500 -> edge_margin = 1750 >= 967) remains `safe`
    safe = engine._school_fit(student_range, (40845, 47845), axis, student_center=student_center)
    assert safe is not None
    assert safe[0] == "safe"

    # Far-away school beyond safe_max_r (below_center > 8.5% = 6846) still returns None
    too_far = engine._school_fit(student_range, (49000, 53000), axis, student_center=student_center)
    assert too_far is None

    # Default display limit is now 5 (up from 3), while explicit override still respected
    many = {"reach": [f"R{i}" for i in range(7)], "match": [f"M{i}" for i in range(7)], "safe": [f"S{i}" for i in range(7)]}
    limited = engine._limit_school_tiers(many)
    assert {k: len(v) for k, v in limited.items()} == {"reach": 5, "match": 5, "safe": 5}

    custom_engine = BaselinePredictionEngine(position_parameters={**v2_pos, "school_tier_display_limit": 4})
    assert {k: len(v) for k, v in custom_engine._limit_school_tiers(many).items()} == {"reach": 4, "match": 4, "safe": 4}


def test_p4_3_ops_release_ui_c_medium_toggle_and_zero_innerhtml() -> None:
    js_source = EVIDENCE_CALIBRATION_JS.read_text(encoding="utf-8")
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert forbidden not in js_source
    assert "include_active_c_medium" in js_source
    assert "ecReleaseIncludeCMedium" in js_source
    assert "高可信 B/A 级" in js_source
    assert "多源参考 C 级" in js_source
    assert "previewSeq" in js_source
    assert "releaseState.lastPreview = null" in js_source
