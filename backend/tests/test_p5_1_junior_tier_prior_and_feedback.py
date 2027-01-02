"""Isolated unit, migration, prediction, and API tests for P5-1."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import func, select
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

from app.core.config import settings  # noqa: E402
from app.core.database import get_session  # noqa: E402
from app.core.tokens import issue_token  # noqa: E402
from app.domain.base import Base  # noqa: E402
from app.domain.evidence_models import CalibratedAdmissionFact  # noqa: E402
from app.domain.models import (  # noqa: E402
    AnalysisRun,
    Exam,
    JuniorCalibrationFeedback,
    StudentProfile,
    StudentReport,
)
from app.main import app  # noqa: E402
from app.services.evidence_calibration.guardrails import apply_forecast_guardrails  # noqa: E402
from app.services.evidence_calibration.junior_calibration_feedback_service import (  # noqa: E402
    JUNIOR_FEEDBACK_SUCCESS_MESSAGE,
)
from app.services.evidence_calibration.parent_feedback_service import (  # noqa: E402
    hash_parent_owner_id,
)
from app.services.junior_school_tier_prior import (  # noqa: E402
    JUNIOR_SCHOOL_TIER_SPECS,
    estimate_junior_tier_prior,
    match_junior_school_tier,
    resolve_junior_school_tier,
)
from app.services.model_artifacts import capture_artifact, replay, replay_context  # noqa: E402
from app.services.prediction import BaselinePredictionEngine, PredictionInput  # noqa: E402
from app.services.published_reference_data import PublishedSchoolReference  # noqa: E402


def _make_family_headers(owner_id: str, secret: str) -> dict[str, str]:
    token = issue_token({"type": "family", "owner_id": owner_id}, secret, 3600)
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# 1. 31-school T1/T2/T3 registry, alias matching, T0 isolation & math
# ---------------------------------------------------------------------------


def test_31_school_registry_counts_aliases_and_t0_default() -> None:
    assert len(JUNIOR_SCHOOL_TIER_SPECS) == 31
    assert sum(1 for s in JUNIOR_SCHOOL_TIER_SPECS if s.tier == "T1") == 9
    assert sum(1 for s in JUNIOR_SCHOOL_TIER_SPECS if s.tier == "T2") == 12
    assert sum(1 for s in JUNIOR_SCHOOL_TIER_SPECS if s.tier == "T3") == 10

    # Every canonical name and every alias resolves to its exact tier (with space/paren normalization).
    for spec in JUNIOR_SCHOOL_TIER_SPECS:
        matched = match_junior_school_tier(spec.canonical_name)
        assert matched is not None and matched.tier == spec.tier
        for alias in spec.aliases:
            via_alias = match_junior_school_tier(f"  {alias}  ")
            assert via_alias is not None and via_alias.canonical_name == spec.canonical_name
            assert via_alias.tier == spec.tier

    # Specific alias & parenthesis checks
    assert resolve_junior_school_tier("西安市高新一中初级中学") == "T1"
    assert resolve_junior_school_tier("高新初中") == "T1"
    assert resolve_junior_school_tier("西北工业大学附属中学(初中部)") == "T1"
    assert resolve_junior_school_tier("西工大附中分校") == "T1"
    assert resolve_junior_school_tier("尊德中学") == "T2"
    assert resolve_junior_school_tier("铁一滨河") == "T2"
    assert resolve_junior_school_tier("高新十一初") == "T2"
    assert resolve_junior_school_tier("行知中学") == "T3"
    assert resolve_junior_school_tier("经开一中") == "T3"
    assert resolve_junior_school_tier("西安市经开第一中学") == "T3"
    assert resolve_junior_school_tier("西安经开第一学校") == "T0"
    assert resolve_junior_school_tier("89中初中") == "T3"

    # Unlisted ordinary school -> T0 and never triggers prior
    assert resolve_junior_school_tier("西安市未央区某普通中学") == "T0"
    assert (
        estimate_junior_tier_prior(
            junior_school="西安市未央区某普通中学",
            class_type_standard="平行",
            class_rank=10,
            grade_rank=50,
            grade_size=500,
        )
        is None
    )

    # Module must never reference directional_quota_total
    prior_src = (BACKEND_DIR / "app/services/junior_school_tier_prior.py").read_text(encoding="utf-8")
    assert "directional_quota_total" not in prior_src.replace("Never uses `directional_quota_total`", "")


def test_real_207_junior_school_directory_100_percent_hit_and_zero_false_positives() -> None:
    """B1 regression: every real entity_name of the 31 strong schools in the 207-school directory hits 100%, with 0 false positives."""
    details_path = BACKEND_DIR / "app/services/reference/legacy-school-details.json"
    details = json.loads(details_path.read_text(encoding="utf-8"))
    directory_names = sorted(
        {
            q[0]
            for school in details
            for q in (school.get("feederQuotas") or [])
            if isinstance(q, list) and q and isinstance(q[0], str)
        }
    )
    assert len(directory_names) == 207

    expected_directory_tiers: dict[str, str] = {
        # T1 (9/9 present in directory)
        "西安翱翔中学": "T1",
        "西北工业大学附属中学": "T1",
        "西安市高新一中初级中学": "T1",
        "西安辅轮中学": "T1",
        "西安市铁一中学": "T1",
        "西安交通大学附属中学": "T1",
        "西安交通大学附属中学雁塔校区": "T1",
        "西安崇是中学": "T1",
        "陕西师范大学附属中学": "T1",
        # T2 (10/12 present in directory; 铁一湖滨 & 高新一初 are not in the 207 directional quota list)
        "陕西省西安爱知中学": "T2",
        "西安高新唐南中学": "T2",
        "西安市高新逸翠园初级中学": "T2",
        "中西学安滨河学校(原铁一滨河)": "T2",
        "西安益新中学": "T2",
        "西安市曲江第一中学": "T2",
        "西安市第三中学": "T2",
        "西安高新区第三初级中学": "T2",
        "西安高新区第十一初级中学": "T2",
        "西安锦园中学": "T2",
        # T3 (10/10 present in directory)
        "西安市汇知中学": "T3",
        "西安市第八十三中学": "T3",
        "西安市含光中学": "T3",
        "西安市第二十六中学": "T3",
        "西安市第七十中学": "T3",
        "西安市第八十五中学": "T3",
        "西安电子科技大学附属中学": "T3",
        "西北大学附属中学": "T3",
        "西安市经开第一中学": "T3",
        "西安市第八十九中学": "T3",
    }
    assert set(expected_directory_tiers).issubset(set(directory_names))

    # Every one of the 29 real entity_names in the 207-school directory hits its exact tier (100%).
    for school_name, expected_tier in expected_directory_tiers.items():
        assert resolve_junior_school_tier(school_name) == expected_tier, (
            f"Expected {school_name} -> {expected_tier}, got {resolve_junior_school_tier(school_name)}"
        )

    # Every one of the remaining 178 ordinary / branch / distinct schools MUST be T0 (0 false positives).
    false_positives = [
        name
        for name in directory_names
        if name not in expected_directory_tiers and resolve_junior_school_tier(name) != "T0"
    ]
    assert false_positives == [], f"Unexpected false positives in 207-school directory: {false_positives}"

    # Explicit disambiguation guards against cross-school confusion
    for must_be_t0 in (
        "西安经开第一学校",
        "西安市高新第一学校",
        "西安市第三中学分校",
        "西安市第二十六中学分校",
        "西安市曲江第一学校",
        "西安市第八十九中学教育集团尚德中学",
        "西安市第八十九中学教育集团弘德中学",
        "西安高新一中实验中学",
        "西安高新一中沣东中学",
        "西安电子科技中学",
        "西安市西电中学",
        "西安市西大附中浐灞中学",
        "西安市交大附中浐灞右岸学",
        "西咸新区铁一中金湾中学",
    ):
        assert resolve_junior_school_tier(must_be_t0) == "T0"


def test_apply_forecast_guardrails_on_junior_tier_prior_safe_tier() -> None:
    """N5: A/B safety guardrails apply strictly onto junior-tier-prior conservative safe schools."""
    ref, _ = _build_2026_public_reference(REPO_ROOT)
    engine = BaselinePredictionEngine(
        ref,
        position_parameters=V2_POSITION_PARAMS,
        annual_distribution_parameters=V2_ANNUAL_PARAMS,
        school_boundary_parameters=V2_BOUNDARY_PARAMS,
    )
    inp = PredictionInput(
        total_score=538.25,
        total_full_mark=640.0,
        physical_score=60.0,
        score_includes_pe=True,
        class_rank=29,
        junior_school="西安市高新一中初级中学",
        class_type_standard="平行",
        target_school=None,
        analysis_year=2027,
        analysis_date=date(2026, 12, 28),
        admission_region="西安城六区",
    )

    def _make_fact(
        school_name: str,
        *,
        grade: str,
        can_enter: bool,
        can_safe: bool,
        point_estimate: float = 550.0,
    ) -> CalibratedAdmissionFact:
        return CalibratedAdmissionFact(
            id=str(uuid4()),
            city="西安",
            admission_unit="西安城六区",
            school_name=school_name,
            school_code="010999",
            campus="本部",
            reference_year=2026,
            batch="第二批次",
            admission_type="统招",
            metric_type="cutoff_score",
            point_estimate=point_estimate,
            interval_low=point_estimate - 2.0,
            interval_high=point_estimate + 2.0,
            rank_interval_low=31000,
            rank_interval_high=33500,
            score_full_mark=640.0,
            effective_status="active",
            confidence_grade=grade,
            confidence_score=0.9 if grade in ("A_official", "B_high") else 0.5,
            can_enter_prediction_model=can_enter,
            can_serve_as_safety_anchor=can_safe,
            conflict_status="consistent",
            applicability_conditions_json={},
            cross_validation_checks_json={},
            supporting_evidence_ids_json=[],
            outlier_evidence_ids_json=[],
            step_audit_log_json=[],
        )

    # Case 1: Mixed A/B/C/D calibrated facts on tier-prior safe candidates
    forecast = engine.predict(inp)
    proj = forecast.reasonable_projection
    assert proj is not None
    raw_safe = list((proj.school_candidates or proj.school_tiers)["safe"])
    assert len(raw_safe) >= 4
    s_a, s_b, s_c, s_d = raw_safe[0], raw_safe[1], raw_safe[2], raw_safe[3]
    calibrated_mixed = {
        s_a: _make_fact(s_a, grade="A_official", can_enter=True, can_safe=True, point_estimate=555.0),
        s_b: _make_fact(s_b, grade="B_high", can_enter=True, can_safe=True, point_estimate=553.0),
        s_c: _make_fact(s_c, grade="C_medium", can_enter=True, can_safe=False, point_estimate=551.0),
        s_d: _make_fact(s_d, grade="D_low_lead", can_enter=False, can_safe=False, point_estimate=549.0),
    }
    apply_forecast_guardrails(
        forecast,
        calibrated_mixed,
        region="西安城六区",
        fallback_year=2026,
        fallback_full_mark=640.0,
        display_limit=5,
    )
    assert forecast.projection_basis == "junior_school_tier_prior"
    assert forecast.junior_tier_code == "T1"
    assert forecast.has_distinct_views is True
    assert proj.school_tiers["safe"] == [s_a, s_b]
    assert s_c in [item["school"] for item in proj.safety_intercepted_schools]
    assert s_d in [item["school"] for item in proj.excluded_unverified_schools]
    assert proj.safety_anchor_eligible is True
    assert proj.fallback_safe_schools == []

    # Case 2: Zero A/B safe anchors -> formal safe strictly empty, active C_medium isolated in fallback_safe_schools
    forecast_all_c = engine.predict(inp)
    proj_c = forecast_all_c.reasonable_projection
    assert proj_c is not None
    raw_safe_c = list((proj_c.school_candidates or proj_c.school_tiers)["safe"])
    calibrated_all_c = {
        name: _make_fact(name, grade="C_medium", can_enter=True, can_safe=False, point_estimate=550.0)
        for name in raw_safe_c
    }
    apply_forecast_guardrails(
        forecast_all_c,
        calibrated_all_c,
        region="西安城六区",
        fallback_year=2026,
        fallback_full_mark=640.0,
        display_limit=5,
    )
    assert proj_c.school_tiers["safe"] == []
    assert proj_c.safety_anchor_eligible is False
    assert len(proj_c.fallback_safe_schools) >= 1
    assert all(item["safety_anchor_eligible"] is False for item in proj_c.fallback_safe_schools)


def test_gaoxin_junior_parallel_class_rank_29_exact_prior_and_prediction() -> None:
    """Exact acceptance check: 西安市高新一中初级中学 + 平行班第 29 名 + 538.25 分 + 高新区第四完全中学."""
    prior = estimate_junior_tier_prior(
        junior_school="西安市高新一中初级中学",
        class_type_standard="平行",
        class_rank=29,
    )
    assert prior is not None
    assert prior.tier_code == "T1"
    assert prior.basis_kind == "class_rank"
    assert prior.pct_low == 23.4
    assert prior.pct_high == 40.1
    assert abs(prior.pct_center - 31.75) <= 0.05

    ref, _ = _build_2026_public_reference(REPO_ROOT)
    # Ensure 西安高新区第四完全中学 (574.6 / 23,667) is in reference data for target comparison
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
        from dataclasses import replace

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
    assert forecast.projection_basis == "junior_school_tier_prior"
    assert forecast.junior_tier_code == "T1"
    assert forecast.has_distinct_views is True

    cur = forecast.current_snapshot
    proj = forecast.reasonable_projection
    assert cur is not None and proj is not None

    # Current snapshot stays pure observed score (~38,300 - 43,300)
    assert 37500 <= cur.estimated_rank_range[0] <= 39500
    assert 42000 <= cur.estimated_rank_range[1] <= 44500

    # Reasonable projection reflects T1 prior [23.4%, 40.1%] -> ~18,800 - 32,300 (center ~25,600)
    assert proj.estimated_percentile_range == (23.4, 40.1)
    assert 18600 <= proj.estimated_rank_range[0] <= 19100
    assert 32000 <= proj.estimated_rank_range[1] <= 32600
    assert forecast.current_rank is not None
    assert 25300 <= forecast.current_rank <= 25900

    # Target school 高新四完 transitions from gap to reach / 边界冲刺
    tc = forecast.target_comparison
    assert tc is not None
    assert tc.risk in ("边界冲刺", "匹配")
    assert tc.current_gap_rank_range is not None and tc.current_gap_rank_range[0] > 10000
    assert tc.projected_relation is not None and ("偏冲" in tc.projected_relation or "接近参考线" in tc.projected_relation or "匹配" in tc.projected_relation or "边缘" in tc.projected_relation)

    # Conservative 75th-percentile safe tier cutoff: every safe school is strictly below 75% rank (~28,936)
    safe_cutoff_rank = round(prior.pct_safe_conservative / 100.0 * ref.candidate_count)
    assert 28500 <= safe_cutoff_rank <= 29300
    for safe_school in proj.school_tiers.get("safe", []):
        fit_info = proj.school_fit[safe_school]
        school_mid_rank = sum(fit_info["rank_range"]) / 2.0
        assert school_mid_rank > safe_cutoff_rank

    # No noisy prohibited phrasing leaked into scenario reasons or summaries
    dumped_text = str(forecast.model_dump())
    for banned in ("保底按保守下沿测算", "正式填报保底前", "波动偏大", "公开参考较少", "录取线待核实"):
        assert banned not in dumped_text


def test_strong_school_without_local_ranks_never_shifts_upward() -> None:
    ref, _ = _build_2026_public_reference(REPO_ROOT)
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
            class_rank=None,
            grade_rank=None,
            grade_size=None,
            junior_school="西安市高新一中初级中学",
            class_type_standard="平行",
            target_school=None,
            analysis_year=2027,
            analysis_date=date(2026, 12, 28),
            admission_region="西安城六区",
        )
    )
    assert forecast.projection_basis == "score_baseline"
    assert forecast.junior_tier_code == "T1"
    assert forecast.has_distinct_views is False
    assert forecast.current_snapshot is not None and forecast.reasonable_projection is not None
    assert forecast.current_snapshot.estimated_rank_range == forecast.reasonable_projection.estimated_rank_range


def test_grade_rank_and_class_type_prior_interpolation_rules() -> None:
    # Scenario 1: grade_rank + grade_size -> exact table value without ±2% class widening
    est_grade = estimate_junior_tier_prior(
        junior_school="西工大附中分校",
        grade_rank=300,
        grade_size=1000,
    )
    assert est_grade is not None
    assert est_grade.tier_code == "T1"
    assert est_grade.basis_kind == "grade_rank"
    assert (est_grade.pct_low, est_grade.pct_high) == (6.5, 14.5)

    # Scenario 2: key class vs parallel class vs unknown class
    est_key = estimate_junior_tier_prior(
        junior_school="爱知中学",
        class_type_standard="重点",
        class_rank=12,
    )
    est_par = estimate_junior_tier_prior(
        junior_school="爱知中学",
        class_type_standard="平行",
        class_rank=12,
    )
    est_unk = estimate_junior_tier_prior(
        junior_school="爱知中学",
        class_type_standard="未知",
        class_rank=12,
    )
    assert est_key is not None and est_par is not None and est_unk is not None
    assert est_key.tier_code == "T2"
    # Key class rank 12 maps higher (smaller citywide percentile) than unknown & parallel
    assert est_key.pct_center < est_unk.pct_center < est_par.pct_center

    # Boundary smooth clamping inside [0.5%, 95.0%]
    est_top = estimate_junior_tier_prior(junior_school="翱翔中学", grade_rank=1, grade_size=1000)
    est_bottom = estimate_junior_tier_prior(junior_school="89中初中", grade_rank=995, grade_size=1000)
    assert est_top is not None and est_bottom is not None
    assert 0.5 <= est_top.pct_low <= est_top.pct_high <= 95.0
    assert 0.5 <= est_bottom.pct_low <= est_bottom.pct_high <= 95.0


def test_district_rank_bypasses_tier_prior_and_hides_dual_view() -> None:
    ref, _ = _build_2026_public_reference(REPO_ROOT)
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
            district_rank=25600,
            junior_school="西安市高新一中初级中学",
            class_type_standard="平行",
            target_school="西安市第三中学",
            analysis_year=2027,
            analysis_date=date(2026, 12, 28),
            admission_region="西安城六区",
        )
    )
    assert forecast.projection_basis == "district_rank"
    assert forecast.has_distinct_views is False
    assert "junior_tier_prior" not in forecast.position_channels
    assert "district_rank" in forecast.position_channels
    assert forecast.current_rank is not None
    assert abs(forecast.current_rank - 25600) <= 20
    assert forecast.current_snapshot is not None and forecast.reasonable_projection is not None
    assert forecast.current_snapshot.estimated_rank_range == forecast.reasonable_projection.estimated_rank_range
    # Narrow ±2.0% band around 25600 (width ~3,222 ranks)
    lo, hi = forecast.reasonable_projection.estimated_rank_range
    assert lo < 25600 < hi
    assert (hi - lo) <= 3500


def test_model_artifact_replay_supports_junior_tier_prior_and_district_rank(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "upload_dir", tmp_path / "uploads")
    ref, _ = _build_2026_public_reference(REPO_ROOT)
    engine = BaselinePredictionEngine(
        ref,
        position_parameters=V2_POSITION_PARAMS,
        annual_distribution_parameters=V2_ANNUAL_PARAMS,
        school_boundary_parameters=V2_BOUNDARY_PARAMS,
    )
    inp = PredictionInput(
        total_score=538.25,
        total_full_mark=640.0,
        physical_score=60.0,
        score_includes_pe=True,
        class_rank=29,
        junior_school="西安市高新一中初级中学",
        class_type_standard="平行",
        target_school=None,
        analysis_year=2027,
        analysis_date=date(2026, 12, 28),
        admission_region="西安城六区",
    )
    direct = engine.predict(inp).model_dump(mode="json")
    artifact_id = capture_artifact()
    replayed = replay(artifact_id, replay_context(ref, inp, engine, ()))
    assert replayed["projection_basis"] == "junior_school_tier_prior"
    assert replayed["has_distinct_views"] is True
    assert replayed["reasonable_projection"]["estimated_rank_range"] == direct["reasonable_projection"]["estimated_rank_range"]


# ---------------------------------------------------------------------------
# 2. Alembic migration test (20270101_17 upgrade & downgrade on isolated SQLite)
# ---------------------------------------------------------------------------


def test_alembic_migration_20270101_17_upgrade_and_downgrade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "migration_p5_1.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setattr(settings, "database_url", db_url)

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    command.upgrade(cfg, "head")

    with sqlite3.connect(db_file) as conn:
        exam_cols = {row[1] for row in conn.execute("PRAGMA table_info(exams)").fetchall()}
        assert "district_rank" in exam_cols
        fb_cols = {row[1] for row in conn.execute("PRAGMA table_info(junior_calibration_feedback)").fetchall()}
        assert {
            "id",
            "author_hash",
            "exam_id",
            "junior_school",
            "school_tier",
            "class_type",
            "class_rank",
            "grade_rank",
            "grade_size",
            "verdict",
            "note_redacted",
            "created_at",
            "updated_at",
        }.issubset(fb_cols)

    command.downgrade(cfg, "20261227_16")
    with sqlite3.connect(db_file) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "junior_calibration_feedback" not in tables
        exam_cols_after = {row[1] for row in conn.execute("PRAGMA table_info(exams)").fetchall()}
        assert "district_rank" not in exam_cols_after


# ---------------------------------------------------------------------------
# 3. API tests: district_rank CRUD & junior-calibration-feedback endpoint
# ---------------------------------------------------------------------------


@pytest.fixture
def isolated_p5_1_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "p5_1_api.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}", future=True)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def _init_db() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_init_db())

    secret = "p5-1-isolated-auth-secret"
    monkeypatch.setattr(settings, "auth_signing_secret", secret)
    monkeypatch.setattr(settings, "allow_demo_identity", False)

    async def _override_get_session():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_get_session
    try:
        with TestClient(app) as client:
            yield {
                "client": client,
                "secret": secret,
                "session_factory": session_factory,
                "engine": engine,
            }
    finally:
        app.dependency_overrides.pop(get_session, None)
        asyncio.run(engine.dispose())


def _seed_profile_exam_and_report(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    owner_id: str,
    junior_school: str = "西安市高新一中初级中学",
    class_type_standard: str = "平行",
    class_rank: int | None = 29,
    grade_rank: int | None = None,
    grade_size: int | None = None,
    district_rank: int | None = None,
) -> tuple[str, str, str]:
    async def _seed() -> tuple[str, str, str]:
        async with session_factory() as session:
            profile = await session.scalar(
                select(StudentProfile).where(StudentProfile.owner_id == owner_id).limit(1)
            )
            if profile is None:
                profile = StudentProfile(
                    owner_id=owner_id,
                    student_name="测试同学",
                    junior_school=junior_school,
                    grade="初三",
                    cohort_year=2027,
                    city="西安",
                    admission_region="西安城六区",
                    class_type_standard=class_type_standard,
                    target_school="西安高新区第四完全中学",
                )
                session.add(profile)
                await session.flush()

            exam = Exam(
                profile_id=profile.id,
                name="初三适应性训练",
                exam_date=date(2026, 12, 20),
                total_score=478.25,
                total_full_mark=640.0,
                physical_score=60.0,
                score_includes_pe=False,
                class_rank=class_rank,
                grade_rank=grade_rank,
                grade_size=grade_size,
                district_rank=district_rank,
                analysis_status="completed",
                revision=3,
            )
            session.add(exam)
            await session.flush()

            report = StudentReport(
                profile_id=profile.id,
                exam_id=exam.id,
                title="初三适应性训练升学分析报告",
                report_json={"marker": "immutable-report-v1"},
                html_content="<html>immutable</html>",
            )
            session.add(report)
            await session.commit()
            return profile.id, exam.id, report.id

    return asyncio.run(_seed())


def test_exam_district_rank_validation_and_persistence(isolated_p5_1_env) -> None:
    client: TestClient = isolated_p5_1_env["client"]
    owner_id = "wx:p5-1-exam-tester"
    headers = _make_family_headers(owner_id, isolated_p5_1_env["secret"])

    # Invalid district_rank (<= 0) rejected with 422
    bad_resp = client.post(
        "/api/v1/exams",
        headers=headers,
        json={
            "name": "区统考测试",
            "exam_date": "2026-12-20",
            "total_score": 500,
            "physical_score": 60,
            "score_includes_pe": False,
            "district_rank": 0,
        },
    )
    assert bad_resp.status_code == 422

    # Create with valid district_rank
    create_resp = client.post(
        "/api/v1/exams",
        headers=headers,
        json={
            "name": "区统考测试",
            "exam_date": "2026-12-20",
            "total_score": 500,
            "physical_score": 60,
            "score_includes_pe": False,
            "district_rank": 25600,
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    assert created["district_rank"] == 25600

    # Read back & update district_rank to None
    get_resp = client.get(f"/api/v1/exams/{created['id']}", headers=headers)
    assert get_resp.status_code == 200
    assert get_resp.json()["district_rank"] == 25600

    put_resp = client.put(
        f"/api/v1/exams/{created['id']}",
        headers=headers,
        json={
            "name": "区统考测试",
            "exam_date": "2026-12-20",
            "total_score": 500,
            "physical_score": 60,
            "score_includes_pe": False,
            "district_rank": None,
        },
    )
    assert put_resp.status_code == 200
    assert put_resp.json()["district_rank"] is None


def test_junior_feedback_auth_validation_upsert_pii_and_zero_recomputation(isolated_p5_1_env) -> None:
    client: TestClient = isolated_p5_1_env["client"]
    sf = isolated_p5_1_env["session_factory"]
    owner_id = "wx:p5-1-feedback-parent"
    other_owner_id = "wx:p5-1-other-parent"
    headers = _make_family_headers(owner_id, isolated_p5_1_env["secret"])
    other_headers = _make_family_headers(other_owner_id, isolated_p5_1_env["secret"])

    _, exam_id, report_id = _seed_profile_exam_and_report(sf, owner_id=owner_id)

    # 401 without auth or invalid token
    assert (
        client.post(
            "/api/v1/evidence/junior-calibration-feedback",
            json={"exam_id": exam_id, "verdict": "aligned"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/evidence/junior-calibration-feedback",
            headers={"Authorization": "Bearer bad.token.value"},
            json={"exam_id": exam_id, "verdict": "aligned"},
        ).status_code
        == 401
    )

    # 422 on invalid verdict
    assert (
        client.post(
            "/api/v1/evidence/junior-calibration-feedback",
            headers=headers,
            json={"exam_id": exam_id, "verdict": "super_high"},
        ).status_code
        == 422
    )

    # 404 on unknown exam or another family's exam
    assert (
        client.post(
            "/api/v1/evidence/junior-calibration-feedback",
            headers=other_headers,
            json={"exam_id": exam_id, "verdict": "aligned"},
        ).status_code
        == 404
    )

    # First submission with PII in note
    resp1 = client.post(
        "/api/v1/evidence/junior-calibration-feedback",
        headers=headers,
        json={
            "exam_id": exam_id,
            "verdict": "too_conservative",
            "note": "家长电话 13812345678 微信号: parent_wx88 觉得偏保守",
        },
    )
    assert resp1.status_code == 200
    body1 = resp1.json()
    assert body1 == {
        "recorded": True,
        "updated": False,
        "message": "已记录反馈，将汇总用于持续改进本校参考（不影响本次报告结果）",
    }
    assert body1["message"] == JUNIOR_FEEDBACK_SUCCESS_MESSAGE

    # Idempotent upsert on same (author_hash, exam_id)
    resp2 = client.post(
        "/api/v1/evidence/junior-calibration-feedback",
        headers=headers,
        json={
            "exam_id": exam_id,
            "verdict": "aligned",
            "note": "复核后基本吻合，联系邮箱 parent@example.com",
        },
    )
    assert resp2.status_code == 200
    body2 = resp2.json()
    assert body2["recorded"] is True
    assert body2["updated"] is True

    # Verify DB state: single row, HMAC author_hash, PII redacted, and ZERO mutations to Exam/AnalysisRun/StudentReport
    async def _verify_db() -> None:
        async with sf() as session:
            rows = list((await session.execute(select(JuniorCalibrationFeedback))).scalars().all())
            assert len(rows) == 1
            row = rows[0]
            assert row.author_hash == hash_parent_owner_id(owner_id)
            assert owner_id not in row.author_hash
            assert row.exam_id == exam_id
            assert row.junior_school == "西安市高新一中初级中学"
            assert row.school_tier == "T1"
            assert row.class_type == "平行"
            assert row.class_rank == 29
            assert row.verdict == "aligned"
            assert row.note_redacted is not None
            assert "parent@example.com" not in row.note_redacted
            assert "[已脱敏邮箱]" in row.note_redacted

            exam = await session.get(Exam, exam_id)
            assert exam is not None
            assert exam.analysis_status == "completed"
            assert exam.revision == 3

            run_count = int((await session.execute(select(func.count()).select_from(AnalysisRun))).scalar_one())
            assert run_count == 0

            report = await session.get(StudentReport, report_id)
            assert report is not None
            assert report.report_json == {"marker": "immutable-report-v1"}

    asyncio.run(_verify_db())


def test_junior_feedback_concurrent_rate_limit_enforces_429(isolated_p5_1_env) -> None:
    sf = isolated_p5_1_env["session_factory"]
    owner_id = "wx:p5-1-burst-parent"
    headers = _make_family_headers(owner_id, isolated_p5_1_env["secret"])

    exam_ids = [_seed_profile_exam_and_report(sf, owner_id=owner_id)[1] for _ in range(8)]

    async def _burst() -> list[int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as async_client:
            tasks = [
                async_client.post(
                    "/api/v1/evidence/junior-calibration-feedback",
                    headers=headers,
                    json={"exam_id": eid, "verdict": "aligned"},
                )
                for eid in exam_ids
            ]
            responses = await asyncio.gather(*tasks)
            return [r.status_code for r in responses]

    statuses = asyncio.run(_burst())
    assert statuses.count(200) == 5
    assert statuses.count(429) == 3
