"""Isolated unit & API tests for P4-4 projection de-biasing, plan double-count fix, and school detail API."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from activate_p4_2b_models import P4_2B_MODEL_PARAMETER_PATCHES  # noqa: E402
from evaluate_p4_2b_model_upgrade import (  # noqa: E402
    V2_ANNUAL_PARAMS,
    V2_BOUNDARY_PARAMS,
    V2_POSITION_PARAMS,
    _build_2026_public_reference,
)

from app.core.database import get_session  # noqa: E402
from app.domain.evidence_models import CalibratedAdmissionFact  # noqa: E402
from app.domain.models import Base, DataFact, DataRelease, DataReleaseItem  # noqa: E402
from app.domain.schemas import AnalysisModelUpdate  # noqa: E402
from app.main import app  # noqa: E402
from app.services.analysis_model_service import (  # noqa: E402
    AnalysisModelService,
    DEFAULT_SCHOOL_BOUNDARY_PARAMETERS,
)
from app.services.prediction import (  # noqa: E402
    BaselinePredictionEngine,
    JUMP_PROGRESS_REMINDER,
    PredictionInput,
)
from app.services.school_boundary import SchoolAdmissionObservation, SchoolBoundaryModel  # noqa: E402


# ---------------------------------------------------------------------------
# 1. Projection Model De-biasing (median_damped_v2 floor anchor + cushion + jump note)
# ---------------------------------------------------------------------------


def test_median_damped_v2_anchors_center_at_current_total_without_losing_safety_cushion() -> None:
    engine = BaselinePredictionEngine(position_parameters=V2_POSITION_PARAMS)
    inp = PredictionInput(
        total_score=538.25,
        total_full_mark=640.0,
        physical_score=60.0,
        score_includes_pe=True,
        class_rank=None,
        target_school=None,
        analysis_year=2027,
        analysis_date=date(2026, 12, 7),
        score_history=(
            (529.0, 640.0, 2027, 60.0, True),
            (533.5, 640.0, 2027, 60.0, True),
            (538.25, 640.0, 2027, 60.0, True),
        ),
    )
    forecast = engine.predict(inp)
    cur = forecast.current_snapshot
    proj = forecast.reasonable_projection
    assert cur is not None and proj is not None

    cur_center = sum(cur.total_range) / 2.0
    proj_center = sum(proj.total_range) / 2.0
    half_width = (proj.total_range[1] - proj.total_range[0]) / 2.0

    # No downward inversion: projection center is floor-anchored at current_total
    assert proj_center >= cur_center
    assert abs(proj_center - cur_center) <= 0.1
    # Downward fluctuation safety cushion is preserved within [4.5, 10.0]
    assert 4.5 <= half_width <= 10.0
    assert proj.total_range[0] <= cur_center - 4.5
    # Moderate gain (< 8 points over raw baseline) does not trigger the jump notice
    assert JUMP_PROGRESS_REMINDER not in proj.parent_reasons


def test_median_damped_v2_adds_neutral_reminder_on_large_score_jump_without_dragging_center() -> None:
    engine = BaselinePredictionEngine(position_parameters=V2_POSITION_PARAMS)
    inp_jump = PredictionInput(
        total_score=538.25,
        total_full_mark=640.0,
        physical_score=60.0,
        score_includes_pe=True,
        class_rank=None,
        target_school=None,
        analysis_year=2027,
        analysis_date=date(2026, 12, 7),
        score_history=(
            (515.0, 640.0, 2027, 60.0, True),
            (520.0, 640.0, 2027, 60.0, True),
            (538.25, 640.0, 2027, 60.0, True),
        ),
    )
    forecast = engine.predict(inp_jump)
    cur = forecast.current_snapshot
    proj = forecast.reasonable_projection
    assert cur is not None and proj is not None

    # Center stays anchored at current_total (not pulled down by earlier 515/520 mocks)
    assert sum(proj.total_range) / 2.0 >= sum(cur.total_range) / 2.0 - 0.1
    # Full downward safety cushion (higher MAD -> up to 10.0 points)
    assert (proj.total_range[1] - proj.total_range[0]) / 2.0 >= 8.0
    # Neutral progress reminder appended to parent_reasons
    assert JUMP_PROGRESS_REMINDER in proj.parent_reasons


def test_median_damped_v2_still_resists_single_hard_paper_drop() -> None:
    engine = BaselinePredictionEngine(position_parameters=V2_POSITION_PARAMS)
    inp_drop = PredictionInput(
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
    proj = engine.predict(inp_drop).reasonable_projection
    assert proj is not None
    # When raw_center > current_total, median_damped_v2 still anchors near 580
    assert 560.0 <= sum(proj.total_range) / 2.0 <= 590.0
    assert JUMP_PROGRESS_REMINDER not in proj.parent_reasons


def test_538_25_current_and_projected_centers_and_tiers_align_on_2026_reference() -> None:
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
        class_rank=None,
        target_school=None,
        analysis_year=2027,
        analysis_date=date(2026, 12, 7),
        admission_region="西安城六区",
        score_history=(
            (529.0, 640.0, 2027, 60.0, True),
            (533.5, 640.0, 2027, 60.0, True),
            (538.25, 640.0, 2027, 60.0, True),
        ),
    )
    forecast = engine.predict(inp)
    cur = forecast.current_snapshot
    proj = forecast.reasonable_projection
    assert cur is not None and proj is not None

    # Centers align (zero -2.4 / -3.3 point inversion!)
    assert sum(proj.total_range) / 2.0 >= sum(cur.total_range) / 2.0 - 0.1
    assert cur.current_percentile == proj.current_percentile
    # Match & Safe school tiers stay consistent instead of swapping completely
    assert set(cur.school_tiers["match"]) == set(proj.school_tiers["match"])
    assert set(cur.school_tiers["safe"]) == set(proj.school_tiers["safe"])


# ---------------------------------------------------------------------------
# 2. School Boundary: Disable legacy 2026 expansion double-count fallback
# ---------------------------------------------------------------------------


def test_supply_heteroscedastic_v2_disables_legacy_plan_fallback_by_default() -> None:
    assert P4_2B_MODEL_PARAMETER_PATCHES["school_boundary"]["legacy_historical_plan_adjustment"] is False

    # Even without explicit parameter key, supply_heteroscedastic_v2 defaults legacy fallback to False
    model_default_v2 = SchoolBoundaryModel({"boundary_mode": "supply_heteroscedastic_v2"})
    model_v2_patch = SchoolBoundaryModel(V2_BOUNDARY_PARAMS)

    obs_no_target_plan = SchoolAdmissionObservation(
        school="已消化2026扩招校",
        reference_year=2026,
        rank=30000,
        candidate_count=80547,
        plan=600,
        previous_year_plan=400,  # 2026 already expanded by +200 seats vs 2025
        target_plan=None,
        target_plan_base=None,
    )
    obs_baseline = SchoolAdmissionObservation(
        school="已消化2026扩招校",
        reference_year=2026,
        rank=30000,
        candidate_count=80547,
        plan=None,
        previous_year_plan=None,
        target_plan=None,
        target_plan_base=None,
    )

    for model in (model_default_v2, model_v2_patch):
        b_hist = model.estimate("已消化2026扩招校", (obs_no_target_plan,), 80547)
        b_base = model.estimate("已消化2026扩招校", (obs_baseline,), 80547)
        assert b_hist is not None and b_base is not None
        # Must NOT double-apply (plan - previous_year_plan) when target_plan is absent
        assert b_hist.rank_range == b_base.rank_range
        assert "已结合最新招生计划供给变化" not in b_hist.reasons

    # When target_plan & target_plan_base ARE explicitly provided (e.g. 2025->2026 backtest or 2027 plan),
    # school seat elasticity must still take effect normally!
    obs_explicit_target = SchoolAdmissionObservation(
        school="明确新计划校",
        reference_year=2025,
        rank=30000,
        candidate_count=80547,
        target_plan=600,
        target_plan_base=400,
    )
    b_target = model_v2_patch.estimate("明确新计划校", (obs_explicit_target,), 80547)
    b_base = model_v2_patch.estimate("明确新计划校", (obs_baseline,), 80547)
    assert b_target is not None and b_base is not None
    center_shift = sum(b_target.rank_range) / 2.0 - sum(b_base.rank_range) / 2.0
    assert 95.0 <= center_shift <= 105.0  # 0.5 * (600 - 400) = +100 ranks
    assert "已结合最新招生计划供给变化" in b_target.reasons


def test_analysis_model_service_validates_legacy_historical_plan_adjustment_bool(monkeypatch) -> None:
    service = AnalysisModelService(None)

    async def fake_model(model_id: str):
        return SimpleNamespace(
            id=model_id,
            name="school_boundary",
            version="school_boundary-v1",
            region="西安",
            analysis_type="school_boundary",
            status="active",
            parameters=DEFAULT_SCHOOL_BOUNDARY_PARAMETERS,
            quality_metrics={},
        )

    monkeypatch.setattr(service.repository, "model_by_id", fake_model)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            service.update_model(
                "school_boundary",
                AnalysisModelUpdate(status="candidate", parameters={"legacy_historical_plan_adjustment": "no"}),
            )
        )
    assert exc.value.status_code == 422


# ---------------------------------------------------------------------------
# 3. School Detail Endpoint: Structured 2026 (640) + 2025 (820) + Year-Exact Ranks
# ---------------------------------------------------------------------------


def test_consumer_school_detail_returns_structured_2026_and_2025_with_year_curves(tmp_path: Path) -> None:
    db_path = tmp_path / f"p4_4_school_detail_{uuid4().hex}.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    school_b = f"P44测试B校-{uuid4().hex[:6]}"
    school_c = f"P44测试C校-{uuid4().hex[:6]}"
    school_d = f"P44测试D校-{uuid4().hex[:6]}"

    async def _seed() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        now = datetime.now(timezone.utc)
        async with factory() as session:
            # 2026 640-point curve & 2025 820-point curve
            curve_2026 = DataFact(
                fact_type="admission",
                entity_name="西安城六区",
                field="一分一段参考点",
                region="西安",
                reference_year=2026,
                scope={"admission_unit": "西安城六区"},
                value={
                    "max_score": 640,
                    "candidate_count": 80547,
                    "points": [[620, 2000], [560, 31000], [544, 38312], [530, 44500], [515, 50500]],
                },
                evidence_ids=[],
                confidence="official",
                status="approved",
                created_by="test",
            )
            curve_2025 = DataFact(
                fact_type="admission",
                entity_name="西安城六区",
                field="一分一段参考点",
                region="西安",
                reference_year=2025,
                scope={"admission_unit": "西安城六区"},
                value={
                    "max_score": 820,
                    "candidate_count": 75000,
                    "points": [[780, 2500], [700, 26000], [676, 33280], [640, 44000]],
                },
                evidence_ids=[],
                confidence="official",
                status="approved",
                created_by="test",
            )
            school_facts = []
            adm_2025_facts = []
            for idx, name in enumerate((school_b, school_c, school_d), start=1):
                code = f"01990{idx}"
                school_facts.append(
                    DataFact(
                        fact_type="school",
                        entity_name=name,
                        field="学校基本信息",
                        region="西安",
                        reference_year=2026,
                        scope={"school_code": code, "campus": "本部"},
                        value={
                            "school_stage": "senior",
                            "ownership": "公办",
                            "batch": "第二批次",
                            "district": "碑林区",
                            "level": "省标准",
                            "school_code": code,
                            "campus": "本部",
                        },
                        evidence_ids=[],
                        confidence="official",
                        status="approved",
                        created_by="test",
                    )
                )
                adm_2025_facts.append(
                    DataFact(
                        fact_type="admission",
                        entity_name=name,
                        field="录取参考线",
                        region="西安",
                        reference_year=2025,
                        scope={"admission_type": "统招", "batch": "第二批次", "school_code": code, "campus": "本部"},
                        value={"score": 676.0, "full_mark": 820},
                        evidence_ids=[],
                        confidence="verified",
                        status="approved",
                        created_by="test",
                    )
                )
            session.add_all([curve_2026, curve_2025, *school_facts, *adm_2025_facts])
            await session.flush()

            rel_2026 = DataRelease(
                name="p4-4-test-2026",
                region="西安",
                reference_year=2026,
                environment="production",
                data_purpose="forecast",
                usable_for_prediction=True,
                published_at=now,
                published_by="test",
            )
            rel_2025 = DataRelease(
                name="p4-4-test-2025",
                region="西安",
                reference_year=2025,
                environment="production",
                data_purpose="forecast",
                usable_for_prediction=True,
                published_at=now,
                published_by="test",
            )
            session.add_all([rel_2026, rel_2025])
            await session.flush()

            for fact in (curve_2026, *school_facts):
                session.add(DataReleaseItem(release_id=rel_2026.id, fact_id=fact.id))
            for fact in (curve_2025, *adm_2025_facts):
                session.add(DataReleaseItem(release_id=rel_2025.id, fact_id=fact.id))

            session.add_all(
                [
                    CalibratedAdmissionFact(
                        city="西安",
                        admission_unit="西安城六区",
                        school_code="019901",
                        school_name=school_b,
                        campus="本部",
                        reference_year=2026,
                        admission_type="统招",
                        metric_type="cutoff_score",
                        score_full_mark=640.0,
                        point_estimate=544.0,
                        interval_low=543.2,
                        interval_high=544.8,
                        rank_interval_low=None,
                        rank_interval_high=None,
                        confidence_grade="B_high",
                        conflict_status="consistent",
                        effective_status="active",
                        can_enter_prediction_model=True,
                        can_serve_as_safety_anchor=True,
                        independent_platform_count=3,
                        effective_independent_samples=4.5,
                        raw_post_count=5,
                        fact_version="p4_4_test",
                        engine_version="v1",
                    ),
                    CalibratedAdmissionFact(
                        city="西安",
                        admission_unit="西安城六区",
                        school_code="019902",
                        school_name=school_c,
                        campus="本部",
                        reference_year=2026,
                        admission_type="统招",
                        metric_type="cutoff_score",
                        score_full_mark=640.0,
                        point_estimate=544.0,
                        interval_low=542.5,
                        interval_high=545.5,
                        rank_interval_low=None,
                        rank_interval_high=None,
                        confidence_grade="C_medium",
                        conflict_status="minor_spread",
                        effective_status="active",
                        can_enter_prediction_model=True,
                        can_serve_as_safety_anchor=False,
                        independent_platform_count=2,
                        effective_independent_samples=2.2,
                        raw_post_count=3,
                        fact_version="p4_4_test",
                        engine_version="v1",
                    ),
                    CalibratedAdmissionFact(
                        city="西安",
                        admission_unit="西安城六区",
                        school_code="019903",
                        school_name=school_d,
                        campus="本部",
                        reference_year=2026,
                        admission_type="统招",
                        metric_type="cutoff_score",
                        score_full_mark=640.0,
                        point_estimate=540.0,
                        interval_low=535.0,
                        interval_high=545.0,
                        confidence_grade="D_low_lead",
                        conflict_status="bimodal_conflict",
                        effective_status="downgraded",
                        can_enter_prediction_model=False,
                        can_serve_as_safety_anchor=False,
                        independent_platform_count=1,
                        effective_independent_samples=1.0,
                        raw_post_count=2,
                        fact_version="p4_4_test",
                        engine_version="v1",
                    ),
                ]
            )
            await session.commit()

    asyncio.run(_seed())

    async def _override_session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_session
    try:
        with TestClient(app) as client:
            # 1. B_high school returns 2026 (640) + 2025 (820) with respective year-curve ranks
            resp_b = client.get(
                f"/api/v1/data/consumer/schools/{school_b}",
                params={"region": "西安", "reference_year": 2027},
            )
            assert resp_b.status_code == 200, resp_b.text
            data_b = resp_b.json()
            assert data_b["school_profile"]["ownership"] == "公办"
            assert data_b["school_profile"]["batch"] == "第二批次"
            assert data_b["school_profile"]["district"] == "碑林区"
            refs_b = data_b["admission_references"]
            assert [r["year"] for r in refs_b] == [2026, 2025]
            assert refs_b[0]["full_mark"] == 640
            assert refs_b[0]["score_range"] == [543.2, 544.8]
            assert refs_b[0]["rank"] == 38312  # 2026 curve exact rank, not 2027 wide band
            assert refs_b[1]["full_mark"] == 820
            assert refs_b[1]["score"] == 676.0
            assert refs_b[1]["rank"] == 33280  # 2025 curve exact rank

            # 2. C_medium school keeps strict interval-only for 2026 (score is None!)
            resp_c = client.get(
                f"/api/v1/data/consumer/schools/{school_c}",
                params={"region": "西安", "reference_year": 2027},
            )
            assert resp_c.status_code == 200
            data_c = resp_c.json()
            refs_c = data_c["admission_references"]
            assert [r["year"] for r in refs_c] == [2026, 2025]
            assert refs_c[0]["display_mode"] == "interval_only"
            assert refs_c[0]["score"] is None
            assert refs_c[0]["score_range"] == [542.5, 545.5]
            assert refs_c[0]["rank"] == 38312
            assert refs_c[1]["full_mark"] == 820
            assert refs_c[1]["rank"] == 33280

            # 3. D_low_lead school hides all admission_references and score facts
            resp_d = client.get(
                f"/api/v1/data/consumer/schools/{school_d}",
                params={"region": "西安", "reference_year": 2027},
            )
            assert resp_d.status_code == 200
            data_d = resp_d.json()
            assert data_d["admission_references"] == []
            assert data_d["school_rank_range"] is None
            assert all(f["field"] != "录取参考线" for f in data_d["facts"])
    finally:
        app.dependency_overrides.pop(get_session, None)
        asyncio.run(engine.dispose())
