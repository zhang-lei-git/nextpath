"""Isolated unit, migration, prediction, guardrail, and API tests for P5-3.

Covers:
  1. Alembic migration 20270102_18 (upgrade, downgrade, re-upgrade, legacy NULL rows).
  2. Xi'an 11 flat commuter zones accuracy (116 legacy high schools, 105 2026 ref schools,
     31 strong junior schools + aliases; zero dev-zone swallowing) & symmetric adjacency table.
  3. Intra-tier proximity sorting (Gaoxin junior 538.25 + Gaoxin 4th High scenario):
     same/adjacent zone prioritized, zero cross-tier movement, zero out-of-zone hiding,
     zero guardrail bypass, 590+ high-score penalty halving.
  4. Explicit preferred_zones overrides inferred; empty falls back to inferred; input sanitization.
  5. Profile PUT / GET / Dashboard preferred_zones persistence & refresh trigger.
  6. Isolated model artifact capture & replay compatibility with commuter_zone.py.
"""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4

from alembic import command
from alembic.config import Config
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
from app.domain.models import Exam, StudentProfile  # noqa: E402
from app.domain.schemas import StudentProfileUpdate  # noqa: E402
from app.services.commuter_zone import (  # noqa: E402
    COMMUTER_DISTANCE_MATRIX,
    COMMUTER_PENALTY_HIGH_SCORE,
    COMMUTER_PENALTY_NORMAL,
    XIAN_COMMUTER_ZONES,
    XIAN_DEV_ZONES,
    commuter_rank_penalty,
    commuter_zone_distance,
    is_high_score_band,
    resolve_commuter_zone,
    resolve_preferred_zones,
    sanitize_commuter_zones,
)
from app.services.evidence_calibration.guardrails import (  # noqa: E402
    apply_forecast_guardrails,
    build_school_guardrail,
)
from app.services.junior_school_tier_prior import JUNIOR_SCHOOL_TIER_SPECS  # noqa: E402
from app.services.model_artifacts import capture_artifact, replay, replay_context  # noqa: E402
from app.services.prediction import BaselinePredictionEngine, PredictionInput  # noqa: E402
from app.services.student_service import StudentService  # noqa: E402


def _make_calibrated_fact(
    *,
    school_name: str,
    grade: str,
    interval_low: float,
    interval_high: float,
    rank_low: int = 32000,
    rank_high: int = 32500,
    can_enter: bool = True,
    can_safe: bool = True,
    district: str | None = None,
    ownership: str = "公办",
) -> CalibratedAdmissionFact:
    return CalibratedAdmissionFact(
        id=str(uuid4()),
        city="西安",
        admission_unit="西安城六区",
        district=district,
        school_name=school_name,
        school_code="010528",
        campus="本部",
        reference_year=2026,
        batch="第二批次",
        admission_type="统招",
        metric_type="cutoff_score",
        point_estimate=(interval_low + interval_high) / 2.0,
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
# 1. Alembic migration 20270102_18 upgrade / downgrade / legacy NULL compat
# ---------------------------------------------------------------------------


def test_alembic_20270102_18_upgrade_downgrade_and_legacy_row_compat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "p5_3_migration.db"
    db_url = f"sqlite+aiosqlite:///{db_path}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    from app.core.config import settings

    monkeypatch.setattr(settings, "database_url", db_url)

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))

    # 1. Upgrade to head (20270102_18), then downgrade to 20270101_17 to simulate a pre-P5-3 DB
    command.upgrade(cfg, "head")
    with sqlite3.connect(db_path) as conn:
        rev_initial = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        assert rev_initial == "20270102_18"
        cols_head = {row[1] for row in conn.execute("PRAGMA table_info(student_profiles)")}
        assert "preferred_zones_json" in cols_head

    command.downgrade(cfg, "20270101_17")
    with sqlite3.connect(db_path) as conn:
        rev_prev = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        assert rev_prev == "20270101_17"
        cols_before = {row[1] for row in conn.execute("PRAGMA table_info(student_profiles)")}
        assert "preferred_zones_json" not in cols_before
        conn.execute(
            "INSERT INTO student_profiles "
            "(id, owner_id, student_name, grade, cohort_year, city, admission_region, class_type_standard) "
            "VALUES ('legacy-1', 'owner-legacy', '小远', '初三', 2027, '西安', '西安城六区', '平行')"
        )
        conn.commit()

    # 2. Upgrade from 20270101_17 -> 20270102_18 adds nullable preferred_zones_json & preserves legacy row
    command.upgrade(cfg, "head")
    with sqlite3.connect(db_path) as conn:
        rev_after = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        assert rev_after == "20270102_18"
        cols_after = {row[1] for row in conn.execute("PRAGMA table_info(student_profiles)")}
        assert "preferred_zones_json" in cols_after
        row = conn.execute(
            "SELECT student_name, preferred_zones_json FROM student_profiles WHERE id = 'legacy-1'"
        ).fetchone()
        assert row == ("小远", None)

    # 3. Downgrade back to 20270101_17 preserves legacy row cleanly
    command.downgrade(cfg, "20270101_17")
    with sqlite3.connect(db_path) as conn:
        cols_down = {row[1] for row in conn.execute("PRAGMA table_info(student_profiles)")}
        assert "preferred_zones_json" not in cols_down
        row = conn.execute(
            "SELECT student_name FROM student_profiles WHERE id = 'legacy-1'"
        ).fetchone()
        assert row == ("小远",)

    # 4. Re-upgrade to head succeeds idempotently
    command.upgrade(cfg, "head")
    with sqlite3.connect(db_path) as conn:
        cols_reup = {row[1] for row in conn.execute("PRAGMA table_info(student_profiles)")}
        assert "preferred_zones_json" in cols_reup


# ---------------------------------------------------------------------------
# 2. 11 flat commuter zones accuracy & adjacency symmetry
# ---------------------------------------------------------------------------


def test_eleven_flat_commuter_zones_accuracy_and_symmetric_adjacency() -> None:
    assert len(XIAN_COMMUTER_ZONES) == 11
    assert len(set(XIAN_COMMUTER_ZONES)) == 11
    # Five dev zones must all be top-level flat zones, never swallowed by parent districts
    for dev in ("高新区", "曲江新区", "经开区", "航天基地", "浐灞国际港"):
        assert dev in XIAN_COMMUTER_ZONES
        assert dev in XIAN_DEV_ZONES

    # Spot-check critical dev-zone & corrected schools (zero swallowing / misclassification)
    assert resolve_commuter_zone("西安高新第一中学", district="雁塔区") == "高新区"
    assert resolve_commuter_zone("高新区第四完全中学", district="雁塔区") == "高新区"
    assert resolve_commuter_zone("西安高新唐南中学", district="雁塔区") == "高新区"
    assert resolve_commuter_zone("西安高新逸翠园初级中学", district="雁塔区") == "高新区"
    assert resolve_commuter_zone("西安市曲江第一中学", district="雁塔区") == "曲江新区"
    assert resolve_commuter_zone("西安铁一中湖滨中学", district="雁塔区") == "曲江新区"
    assert resolve_commuter_zone("西安市经开第二中学", district="未央区") == "经开区"
    assert resolve_commuter_zone("西安市经开第一中学", district="未央区") == "经开区"
    assert resolve_commuter_zone("西安交通大学附属中学航天高级中学", district="雁塔区") == "航天基地"
    assert resolve_commuter_zone("西安市航天中学", district="雁塔区") == "航天基地"
    assert resolve_commuter_zone("高新一中陆港中学") == "浐灞国际港"
    assert resolve_commuter_zone("西安国际港务区实验中学") == "浐灞国际港"
    assert resolve_commuter_zone("西安铁一中滨河高级中学") == "浐灞国际港"
    assert resolve_commuter_zone("西安高新一中沣东中学") == "西咸新区"
    assert resolve_commuter_zone("西安市第七十二中学") == "新城区"
    assert resolve_commuter_zone("西安市第十中学") == "莲湖区"

    # 100% coverage of all 116 legacy high schools
    legacy = json.loads(
        (BACKEND_DIR / "app/services/reference/legacy-school-details.json").read_text(encoding="utf-8")
    )
    assert len(legacy) == 116
    for row in legacy:
        zone = resolve_commuter_zone(row["name"], district=row.get("district"))
        assert zone is not None, f"Unmapped legacy school: {row['name']}"

    # 100% coverage of all 105 2026 public ref schools
    ref26, _ = _build_2026_public_reference(REPO_ROOT)
    for item in ref26.school_references:
        assert resolve_commuter_zone(item.name) is not None, f"Unmapped 2026 ref school: {item.name}"

    # 100% coverage of all 31 strong junior schools and their aliases inside the 11 zones
    assert len(JUNIOR_SCHOOL_TIER_SPECS) == 31
    for spec in JUNIOR_SCHOOL_TIER_SPECS:
        z = resolve_commuter_zone(spec.canonical_name)
        assert z in XIAN_COMMUTER_ZONES, f"Junior school not in 11 zones: {spec.canonical_name} -> {z}"
        for alias in spec.aliases:
            assert resolve_commuter_zone(alias) == z, f"Alias mismatch: {alias}"

    # Adjacency table symmetry & sanity
    for a in COMMUTER_DISTANCE_MATRIX:
        assert commuter_zone_distance(a, a) == 0
        for b in COMMUTER_DISTANCE_MATRIX:
            dab = commuter_zone_distance(a, b)
            dba = commuter_zone_distance(b, a)
            assert dab == dba, f"Asymmetric distance ({a}, {b}): {dab} != {dba}"
            assert dab in (0, 1, 2, 3)

    # Gaoxin key distances
    assert commuter_zone_distance("高新区", "高新区") == 0
    assert commuter_zone_distance("高新区", "雁塔区") == 1
    assert commuter_zone_distance("高新区", "曲江新区") == 1
    assert commuter_zone_distance("高新区", "碑林区") == 2
    assert commuter_zone_distance("高新区", "莲湖区") == 2
    assert commuter_zone_distance("高新区", "航天基地") == 2
    assert commuter_zone_distance("高新区", "浐灞国际港") == 3
    assert commuter_zone_distance("高新区", "灞桥区") == 3


# ---------------------------------------------------------------------------
# 3. Intra-tier proximity sorting, guardrails & 590+ weakening
# ---------------------------------------------------------------------------


def test_intra_tier_commuter_sorting_preserves_tiers_visibility_and_safe_guardrails() -> None:
    ref, _ = _build_2026_public_reference(REPO_ROOT)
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
        target_school="高新区第四完全中学",
        analysis_year=2027,
        analysis_date=date(2026, 12, 28),
        admission_region="西安城六区",
    )
    forecast = engine.predict(inp)
    assert forecast.preferred_commuter_zones == ["高新区"]
    assert forecast.inferred_commuter_zones == ["高新区"]

    proj = forecast.reasonable_projection
    assert proj is not None and proj.school_candidates is not None

    target_base = ref.candidate_count
    true_center = round(proj.current_percentile / 100.0 * target_base)
    safe_center = round(
        forecast.position_channels["junior_tier_prior"]["pct_safe_conservative"] / 100.0 * target_base
    )
    center_score = (proj.total_range[0] + proj.total_range[1]) / 2.0

    before_cands, _ = engine._school_recommendations(
        proj.estimated_rank_range,
        target_base,
        student_center=true_center,
        safe_center=safe_center,
        target_year=2027,
        preferred_zones=[],
        center_score=center_score,
        total_full_mark=640.0,
    )
    after_cands = proj.school_candidates

    # Hard red line 1 & 2: identical tier membership (zero cross-tier movement, zero out-of-zone hiding)
    for tier in ("reach", "match", "safe"):
        assert set(before_cands[tier]) == set(after_cands[tier])
        assert len(before_cands[tier]) == len(after_cands[tier])

    # Proximity effect observable in real Gaoxin 538.25 case:
    # - In match: 西安高新第三中学 (高新区) moves to #1 ahead of 浐灞国际港 school 高新一中陆港中学
    assert after_cands["match"][0] == "西安高新第三中学"
    assert before_cands["match"].index("西安高新第三中学") > 0
    assert "高新一中陆港中学" in after_cands["match"]  # out-of-zone never hidden

    # - In reach: 西安市雁塔区第二中学 (雁塔区, dist=1) rises ahead of 陕西师范大学陆港高级中学 (浐灞, dist=3)
    assert after_cands["reach"][0] == "西安市雁塔区第二中学"
    assert "陕西师范大学陆港高级中学" in after_cands["reach"]

    # - In safe: 西安东仪中学 (雁塔区) rises inside safe top-5
    assert after_cands["safe"].index("西安东仪中学") < before_cands["safe"].index("西安东仪中学")

    # Hard red line 3: B_high safe guardrail stays strictly intact even for same/adjacent zone schools!
    calibrated = {
        "西安东仪中学": _make_calibrated_fact(
            school_name="西安东仪中学",
            grade="C_medium",
            interval_low=550.0,
            interval_high=552.0,
            can_safe=False,
            district="雁塔区",
        ),
        "西安市经开第二中学": _make_calibrated_fact(
            school_name="西安市经开第二中学",
            grade="B_high",
            interval_low=555.0,
            interval_high=555.0,
            can_safe=True,
            district="未央区",  # deliberately stale parent district -> must align to 经开区
        ),
        "西安市西电中学": _make_calibrated_fact(
            school_name="西安市西电中学",
            grade="B_high",
            interval_low=558.0,
            interval_high=558.0,
            can_safe=True,
            district="莲湖区",
        ),
    }
    apply_forecast_guardrails(
        forecast,
        calibrated,
        region="西安城六区",
        fallback_year=2026,
        fallback_full_mark=640.0,
        display_limit=5,
    )
    # C_medium 雁塔 school is STILL intercepted from safe tier (cannot bypass B_high guardrail!)
    assert "西安东仪中学" not in proj.school_tiers["safe"]
    assert any(item["school"] == "西安东仪中学" for item in proj.safety_intercepted_schools)
    # B_high safe anchors remain protected, with aligned commuter_zone & district
    assert "西安市经开第二中学" in proj.school_tiers["safe"]
    jk2 = proj.school_guardrails["西安市经开第二中学"]
    assert jk2["commuter_zone"] == "经开区"
    assert jk2["district"] == "经开区"


def test_high_score_590_plus_halves_commuter_penalty() -> None:
    assert is_high_score_band(589.9, 640.0) is False
    assert is_high_score_band(590.0, 640.0) is True
    assert is_high_score_band(615.0, 640.0) is True

    test_schools = [
        ("西安高新第三中学", 0),        # 高新区 -> dist 0
        ("西安市雁塔区第二中学", 1),    # 雁塔区 -> dist 1
        ("西安市第三中学", 2),          # 碑林区 -> dist 2
        ("陕西师范大学陆港高级中学", 3),  # 浐灞国际港 -> dist 3
    ]
    for school_name, expected_dist in test_schools:
        p_normal = commuter_rank_penalty(
            school_name, ["高新区"], center_score=560.0, total_full_mark=640.0
        )
        p_high = commuter_rank_penalty(
            school_name, ["高新区"], center_score=595.0, total_full_mark=640.0
        )
        assert p_normal == COMMUTER_PENALTY_NORMAL[expected_dist]
        assert p_high == COMMUTER_PENALTY_HIGH_SCORE[expected_dist]
        assert p_high == p_normal / 2.0


# ---------------------------------------------------------------------------
# 4. Explicit preferred_zones overrides inferred; sanitization & dedup
# ---------------------------------------------------------------------------


def test_preferred_zones_resolution_and_sanitization() -> None:
    # Auto-inferred when explicit is empty
    eff, inf = resolve_preferred_zones(
        explicit_zones=[],
        target_school="高新区第四完全中学",
        junior_school="西安市高新一中初级中学",
    )
    assert eff == ["高新区"]
    assert inf == ["高新区"]

    # Explicit overrides inferred
    eff2, inf2 = resolve_preferred_zones(
        explicit_zones=["碑林区", "曲江新区", "无效区", "碑林区"],
        target_school="高新区第四完全中学",
        junior_school="西安市高新一中初级中学",
    )
    assert eff2 == ["碑林区", "曲江新区"]
    assert inf2 == ["高新区"]

    # Neither explicit nor mapped schools -> empty (no penalty)
    eff3, inf3 = resolve_preferred_zones([], target_school=None, junior_school=None)
    assert eff3 == [] and inf3 == []
    assert commuter_rank_penalty("西安高新第三中学", eff3) == 0.0

    # Sanitization deduplicates and preserves order
    assert sanitize_commuter_zones(["曲江新区", "未知", "高新区", "曲江新区", "经开区"]) == [
        "曲江新区",
        "高新区",
        "经开区",
    ]


# ---------------------------------------------------------------------------
# 5. Profile persistence, Dashboard exposure & refresh invalidation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_profile_preferred_zones_persistence_and_refresh_trigger(tmp_path: Path) -> None:
    db_path = tmp_path / "p5_3_profile.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with factory() as session:
            svc = StudentService(session)
            # Initial profile with optional empty preferred_zones
            created = await svc.update_profile(
                "owner-p5-3",
                StudentProfileUpdate(
                    student_name="小远",
                    junior_school="西安市高新一中初级中学",
                    grade="初三",
                    cohort_year=2027,
                    admission_region="西安城六区",
                    class_type_standard="平行",
                    target_school="高新区第四完全中学",
                ),
            )
            assert created.preferred_zones == []

            # Add a completed exam
            profile_row = await svc.profiles.get_or_create_demo("owner-p5-3")
            exam = Exam(
                profile_id=profile_row.id,
                name="一模",
                exam_date=date(2026, 12, 20),
                total_score=538.25,
                total_full_mark=640.0,
                physical_score=60.0,
                score_includes_pe=True,
                class_rank=29,
                analysis_status="completed",
                scores={"pe": 60.0},
            )
            session.add(exam)
            await session.commit()

            # Update preferred_zones -> sanitized, persisted, AND marks latest exam pending!
            updated = await svc.update_profile(
                "owner-p5-3",
                StudentProfileUpdate(
                    student_name="小远",
                    junior_school="西安市高新一中初级中学",
                    grade="初三",
                    cohort_year=2027,
                    admission_region="西安城六区",
                    class_type_standard="平行",
                    target_school="高新区第四完全中学",
                    preferred_zones=["高新区", "雁塔区", "不存在区", "高新区"],
                ),
            )
            assert updated.preferred_zones == ["高新区", "雁塔区"]

            reloaded = await svc.get_profile("owner-p5-3")
            assert reloaded.preferred_zones == ["高新区", "雁塔区"]

            exams_after = await svc.exams.list(profile_row.id)
            assert exams_after[0].analysis_status == "pending"

            dash = await svc.dashboard("owner-p5-3")
            assert dash.preferred_zones == ["高新区", "雁塔区"]
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 6. Isolated model artifact replay compatibility
# ---------------------------------------------------------------------------


def test_model_artifact_replay_supports_commuter_zone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import settings

    monkeypatch.setattr(settings, "upload_dir", tmp_path / "uploads")
    ref, _ = _build_2026_public_reference(REPO_ROOT)
    predictor = BaselinePredictionEngine(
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
        target_school="高新区第四完全中学",
        analysis_year=2027,
        analysis_date=date(2026, 12, 28),
        admission_region="西安城六区",
        preferred_zones=("高新区", "雁塔区"),
    )
    direct = predictor.predict(inp).model_dump(mode="json")
    artifact_id = capture_artifact()
    ctx = replay_context(ref, inp, predictor, ())
    replayed = replay(artifact_id, ctx)
    assert replayed["preferred_commuter_zones"] == ["高新区", "雁塔区"]
    assert replayed["inferred_commuter_zones"] == ["高新区"]
    assert replayed["reasonable_projection"]["school_tiers"] == direct["reasonable_projection"]["school_tiers"]
