"""Isolated end-to-end tests for P4-1 calibrated admission fact -> DataRelease bridge.

Covers:
  1. /ops/ authentication (401), strict admin-only RBAC across all 5 non-admin roles (403),
     CSRF enforcement (403), and dot-segment/encoded path-traversal rejection (400).
  2. Strict gating isolation: C_medium, D_low_lead, frozen_anomaly (both effective_status
     and conflict_status), superseded, downgraded, and can_enter_prediction_model=False
     are 100% intercepted; empty candidates and duplicate canonical keys are rejected.
  3. End-to-end closed loop with 2 eligible A_official / B_high schools + existing active
     DataRelease (containing untouched other school, rank curve, enrollment plan, policy):
     - Strictly read-only preview with accurate per-school Diff & delta_score (zero DB writes)
     - Atomic publish creating immutable new DataRelease, writing back published_fact_id,
       preserving untouched schools/curve/plan/policy, and preserving legacy confidence enums
     - Real PublishedReferenceDataService.load_historical_bundle consumption verification
     - Repeat-publish idempotency protection (409, no duplicate release)
     - One-click rollback preserving immutable history & restoring PublishedReferenceDataService
     - Injected-exception atomic transaction rollback (zero partial DataFact / published_fact_id)
  4. Static frontend security guardrail for the 4th sub-tab 「发布到预测包」 (zero innerHTML).
"""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import sqlite3
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import get_session
from app.domain.evidence_models import CalibratedAdmissionFact, RawAdmissionEvidence
from app.domain.models import Base, DataEvidence, DataFact, DataRelease, DataReleaseItem
from app.domain.schemas import DataReleaseCreate
from app.main import app as backend_app
from app.repositories.data_repository import DataRepository
from app.services.data_service import DataService
from app.services.evidence_calibration.release_bridge import (
    preview_calibrated_release,
    publish_calibrated_release,
    rollback_calibrated_release,
)
from app.services.published_reference_data import PublishedReferenceDataService

REPO_ROOT = Path(__file__).resolve().parents[2]
ADMIN_PORTAL_MAIN = REPO_ROOT / "backend" / "admin_portal" / "main.py"
EVIDENCE_CALIBRATION_JS = (
    REPO_ROOT / "backend" / "admin_portal" / "static" / "evidence-calibration.js"
)
INDEX_HTML = REPO_ROOT / "backend" / "admin_portal" / "static" / "index.html"

NON_ADMIN_ROLES = ("collector", "reviewer", "publisher", "analyst", "viewer")


def _load_admin_portal_module():
    spec = importlib.util.spec_from_file_location("admin_portal_p4_1_test", ADMIN_PORTAL_MAIN)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _create_all_tables(db_url: str) -> None:
    engine = create_async_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    finally:
        await engine.dispose()


def _make_session_override(db_url: str):
    engine = create_async_engine(db_url)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def _override_get_session():
        async with factory() as session:
            yield session

    return engine, factory, _override_get_session


def _patch_admin_proxy_to_backend_asgi(monkeypatch, admin_module) -> None:
    real_async_client = httpx.AsyncClient

    def _asgi_client(*args, **kwargs):
        kwargs.pop("transport", None)
        return real_async_client(
            *args,
            transport=httpx.ASGITransport(app=backend_app),
            **kwargs,
        )

    monkeypatch.setattr(admin_module.httpx, "AsyncClient", _asgi_client)


def _table_counts(db_path: Path, tables: tuple[str, ...]) -> dict[str, int]:
    with sqlite3.connect(db_path) as conn:
        return {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in tables
        }


async def _seed_baseline_release(factory: async_sessionmaker[AsyncSession]) -> dict[str, str]:
    """Seed an active 2026 西安 forecast DataRelease with curve, policy, plan, and 2 schools."""
    async with factory() as session:
        ev = DataEvidence(title="2026西安城六区基线资料", created_by="seed-admin")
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
                "points": [[633, 86], [615, 2100], [600, 6800], [590, 12000], [550, 35740], [511, 50541]],
                "max_score": 640,
                "candidate_count": 80547,
                "population_basis": "estimated_from_reference_table",
                "source": "2026西安城六区一分一段基线",
            },
            evidence_ids=[ev.id],
            confidence="official",
            status="approved",
            created_by="seed-admin",
            reviewed_by="seed-admin",
        )
        policy_fact = DataFact(
            fact_type="policy",
            entity_name="西安城六区",
            field="中招政策摘要",
            region="西安",
            reference_year=2026,
            scope={"admission_unit": "西安城六区"},
            value={"summary": "2026年西安城六区总分640分，实行平行志愿。"},
            evidence_ids=[ev.id],
            confidence="official",
            status="approved",
            created_by="seed-admin",
            reviewed_by="seed-admin",
        )
        untouched_school_fact = DataFact(
            fact_type="admission",
            entity_name="西安市第一中学",
            field="录取参考线",
            region="西安",
            reference_year=2026,
            scope={
                "admission_unit": "西安城六区",
                "school_code": "010101",
                "campus": "本部",
                "batch": "第二批次",
                "admission_type": "统招",
                "canonical_admission": True,
            },
            value={
                "score": 580.0,
                "full_mark": 640,
                "source": "基线已发布记录",
            },
            evidence_ids=[ev.id],
            confidence="verified",
            status="approved",
            created_by="seed-admin",
            reviewed_by="seed-admin",
        )
        untouched_plan_fact = DataFact(
            fact_type="admission",
            entity_name="西安市第一中学",
            field="招生计划",
            region="西安",
            reference_year=2026,
            scope={
                "admission_unit": "西安城六区",
                "school_code": "010101",
                "campus": "本部",
                "admission_type": "统招",
            },
            value={"plan": 450},
            evidence_ids=[ev.id],
            confidence="official",
            status="approved",
            created_by="seed-admin",
            reviewed_by="seed-admin",
        )
        old_sanzhong_fact = DataFact(
            fact_type="admission",
            entity_name="西安市第三中学",
            field="录取参考线",
            region="西安",
            reference_year=2026,
            scope={
                "admission_unit": "西安城六区",
                "school_code": "010104",
                "campus": "本部",
                "batch": "第二批次",
                "admission_type": "统招",
                "canonical_admission": True,
            },
            value={
                "score": 590.0,
                "full_mark": 640,
                "source": "旧版公开参考线",
            },
            evidence_ids=[ev.id],
            confidence="observation",
            status="approved",
            created_by="seed-admin",
            reviewed_by="seed-admin",
        )
        session.add_all(
            [curve_fact, policy_fact, untouched_school_fact, untouched_plan_fact, old_sanzhong_fact]
        )
        await session.flush()

        release = await DataService(session).publish_release(
            DataReleaseCreate(
                name="2026 西安城六区基线预测包 v1",
                region="西安",
                reference_year=2026,
                fact_ids=[
                    curve_fact.id,
                    policy_fact.id,
                    untouched_school_fact.id,
                    untouched_plan_fact.id,
                    old_sanzhong_fact.id,
                ],
                environment="production",
                data_purpose="forecast",
                usable_for_prediction=True,
                notes="P4-1 隔离测试基线版本",
            ),
            actor="seed-admin",
        )
        return {
            "evidence_id": ev.id,
            "release_id": release.id,
            "curve_fact_id": curve_fact.id,
            "policy_fact_id": policy_fact.id,
            "untouched_school_fact_id": untouched_school_fact.id,
            "untouched_plan_fact_id": untouched_plan_fact.id,
            "old_sanzhong_fact_id": old_sanzhong_fact.id,
        }


def _make_calibrated_fact(
    *,
    school_name: str,
    school_code: str,
    point_estimate: float | None,
    interval_low: float | None,
    interval_high: float | None,
    confidence_grade: str,
    effective_status: str = "active",
    conflict_status: str = "consistent",
    can_enter_prediction_model: bool = True,
    can_serve_as_safety_anchor: bool = True,
    fact_version: str = "v1",
    campus: str = "本部",
    batch: str = "第二批次",
    district: str = "碑林区",
    n_eff: float = 4.5,
    supporting_evidence_ids: list[str] | None = None,
) -> CalibratedAdmissionFact:
    return CalibratedAdmissionFact(
        id=str(uuid4()),
        fact_version=fact_version,
        engine_version="evidence_calibration_v1",
        effective_status=effective_status,
        city="西安",
        admission_unit="西安城六区",
        district=district,
        plan_district=district,
        school_name=school_name,
        school_code=school_code,
        campus=campus,
        reference_year=2026,
        batch=batch,
        admission_type="统招",
        metric_type="cutoff_score",
        point_estimate=point_estimate,
        interval_low=interval_low,
        interval_high=interval_high,
        score_full_mark=640.0,
        highest_evidence_tier="L1" if confidence_grade == "A_official" else "L2",
        raw_post_count=5,
        effective_independent_samples=n_eff,
        independent_platform_count=3 if confidence_grade == "B_high" else 1,
        independent_cluster_count=4 if confidence_grade == "B_high" else 1,
        confidence_grade=confidence_grade,
        confidence_score=0.95 if confidence_grade == "A_official" else 0.86,
        can_enter_prediction_model=can_enter_prediction_model,
        can_serve_as_safety_anchor=can_serve_as_safety_anchor,
        conflict_status=conflict_status,
        supporting_evidence_ids_json=supporting_evidence_ids or [],
    )


def _setup_admin_env(tmp_path: Path, monkeypatch):
    admin_data = tmp_path / "admin-data"
    admin_data.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("NEXT_PATH_ADMIN_DATA_DIR", str(admin_data))
    monkeypatch.setenv("NEXT_PATH_ADMIN_USERNAME", "ops_admin")
    monkeypatch.setenv("NEXT_PATH_ADMIN_PASSWORD", "AdminPass123!")
    monkeypatch.setenv("NEXT_PATH_ADMIN_SESSION_SECRET", "p4-1-test-session-secret")
    monkeypatch.setenv("DATA_ADMIN_KEY", "p4-1-data-admin-key")
    monkeypatch.setenv("NEXT_PATH_API_BASE", "http://testserver/api/v1/data")
    monkeypatch.setattr(settings, "data_admin_key", "p4-1-data-admin-key")


# ---------------------------------------------------------------------------
# 1. Security: Auth (401), 5 Non-Admin Roles (403), CSRF (403), Traversal (400)
# ---------------------------------------------------------------------------


def test_p4_1_ops_security_auth_rbac_csrf_and_path_traversal(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "p4_1_security.db"
    db_url = f"sqlite+aiosqlite:///{db_path}"
    asyncio.run(_create_all_tables(db_url))
    engine, factory, override_session = _make_session_override(db_url)
    _setup_admin_env(tmp_path, monkeypatch)

    admin_module = _load_admin_portal_module()
    _patch_admin_proxy_to_backend_asgi(monkeypatch, admin_module)
    backend_app.dependency_overrides[get_session] = override_session

    try:
        with TestClient(admin_module.app) as client:
            # 1a. Unauthenticated requests -> 401 across all release endpoints
            for method, path in (
                ("GET", "/api/data/ops/evidence-calibration/release/status"),
                ("POST", "/api/data/ops/evidence-calibration/release/preview"),
                ("POST", "/api/data/ops/evidence-calibration/release/publish"),
                ("POST", "/api/data/ops/evidence-calibration/release/rollback"),
                ("GET", "/api/evidence-calibration/release/status"),
                ("POST", "/api/evidence-calibration/release/preview"),
                ("POST", "/api/evidence-calibration/release/publish"),
                ("POST", "/api/evidence-calibration/release/rollback"),
            ):
                resp = client.request(method, path, json={} if method == "POST" else None)
                assert resp.status_code == 401, f"Expected 401 for {method} {path}, got {resp.status_code}"

            # 1b. Admin logs in and creates all 5 non-admin role accounts
            login_resp = client.post(
                "/api/auth/login",
                json={"username": "ops_admin", "password": "AdminPass123!"},
            )
            assert login_resp.status_code == 200
            admin_csrf = login_resp.json()["csrf_token"]
            assert admin_csrf

            for role in NON_ADMIN_ROLES:
                r = client.post(
                    "/api/users",
                    json={"username": f"user_{role}", "password": f"Pass_{role}_123!", "role": role},
                )
                assert r.status_code == 201, r.text

            # 1c. CSRF checks for admin on POST release routes
            for path in (
                "/api/data/ops/evidence-calibration/release/preview",
                "/api/data/ops/evidence-calibration/release/publish",
                "/api/data/ops/evidence-calibration/release/rollback",
                "/api/evidence-calibration/release/preview",
                "/api/evidence-calibration/release/publish",
                "/api/evidence-calibration/release/rollback",
            ):
                # Missing X-CSRF-Token -> 403
                r_no_csrf = client.post(path, json={"region": "西安", "reference_year": 2026})
                assert r_no_csrf.status_code == 403, f"Missing CSRF must be 403 for {path}"
                # Invalid X-CSRF-Token -> 403
                r_bad_csrf = client.post(
                    path,
                    json={"region": "西安", "reference_year": 2026},
                    headers={"X-CSRF-Token": "invalid-csrf-token"},
                )
                assert r_bad_csrf.status_code == 403, f"Invalid CSRF must be 403 for {path}"
                # Cross-site Sec-Fetch-Site -> 403 even with valid token
                r_cross_site = client.post(
                    path,
                    json={"region": "西安", "reference_year": 2026},
                    headers={"X-CSRF-Token": admin_csrf, "Sec-Fetch-Site": "cross-site"},
                )
                assert r_cross_site.status_code == 403, f"Cross-site must be 403 for {path}"
                # Mismatched Origin -> 403
                r_bad_origin = client.post(
                    path,
                    json={"region": "西安", "reference_year": 2026},
                    headers={"X-CSRF-Token": admin_csrf, "Origin": "https://evil.example.com"},
                )
                assert r_bad_origin.status_code == 403, f"Mismatched Origin must be 403 for {path}"

            # 1d. Path traversal / dot-segment / encoded slash / backslash -> 400
            for bad_path in (
                "/api/data/ops/evidence-calibration/release/..%2fpublish",
                "/api/data/ops/evidence-calibration/release/%2e%2e/publish",
                "/api/data/ops/evidence-calibration/release/%252e%252e/publish",
                "/api/data/ops/evidence-calibration/release/preview%2f..%2fpublish",
                "/api/data/ops/evidence-calibration/release/preview%5cpublish",
                "/api/data/ops/evidence-calibration//release/preview",
                "/api/data/ops/evidence-calibration/release/%2e/preview",
            ):
                resp = client.post(
                    bad_path,
                    json={"region": "西安", "reference_year": 2026},
                    headers={"X-CSRF-Token": admin_csrf},
                )
                assert resp.status_code == 400, f"Expected 400 for {bad_path}, got {resp.status_code}: {resp.text}"

            # Also verify literal `.` and `..` segments directly against sanitize_proxy_path
            # (httpx client normalizes literal `/./` before transmission).
            from starlette.requests import Request as StarletteRequest

            for literal_subpath, raw_bytes in (
                ("ops/evidence-calibration/release/./preview", b"/api/data/ops/evidence-calibration/release/./preview"),
                ("ops/evidence-calibration/release/../publish", b"/api/data/ops/evidence-calibration/release/../publish"),
            ):
                fake_req = StarletteRequest(
                    {
                        "type": "http",
                        "method": "POST",
                        "path": raw_bytes.decode("latin-1"),
                        "raw_path": raw_bytes,
                        "headers": [],
                    }
                )
                with pytest.raises(HTTPException) as san_exc:
                    admin_module.sanitize_proxy_path(literal_subpath, fake_req)
                assert san_exc.value.status_code == 400

            # 1e. All 5 non-admin roles -> 403 even WITH valid CSRF token!
            for role in NON_ADMIN_ROLES:
                with TestClient(admin_module.app) as role_client:
                    r_login = role_client.post(
                        "/api/auth/login",
                        json={"username": f"user_{role}", "password": f"Pass_{role}_123!"},
                    )
                    assert r_login.status_code == 200
                    role_csrf = r_login.json()["csrf_token"]
                    for method, path in (
                        ("GET", "/api/data/ops/evidence-calibration/release/status"),
                        ("POST", "/api/data/ops/evidence-calibration/release/preview"),
                        ("POST", "/api/data/ops/evidence-calibration/release/publish"),
                        ("POST", "/api/data/ops/evidence-calibration/release/rollback"),
                        ("GET", "/api/evidence-calibration/release/status"),
                        ("POST", "/api/evidence-calibration/release/preview"),
                        ("POST", "/api/evidence-calibration/release/publish"),
                        ("POST", "/api/evidence-calibration/release/rollback"),
                    ):
                        resp = role_client.request(
                            method,
                            path,
                            json={"region": "西安", "reference_year": 2026} if method == "POST" else None,
                            headers={"X-CSRF-Token": role_csrf},
                        )
                        assert resp.status_code == 403, (
                            f"Role {role} must get 403 on {method} {path}, got {resp.status_code}"
                        )
    finally:
        backend_app.dependency_overrides.pop(get_session, None)
        asyncio.run(engine.dispose())


# ---------------------------------------------------------------------------
# 2. Hard Gating Isolation (C/D/frozen_anomaly/superseded 100% Blocked)
# ---------------------------------------------------------------------------


def test_p4_1_hard_gating_blocks_c_d_frozen_superseded_and_empty_or_duplicate(tmp_path: Path):
    db_path = tmp_path / "p4_1_gating.db"
    db_url = f"sqlite+aiosqlite:///{db_path}"
    asyncio.run(_create_all_tables(db_url))
    engine, factory, _ = _make_session_override(db_url)

    async def _run():
        await _seed_baseline_release(factory)

        # Seed ONLY ineligible records covering every blocked category
        async with factory() as session:
            session.add_all(
                [
                    _make_calibrated_fact(
                        school_name="C级中置信学校",
                        school_code="010901",
                        point_estimate=575.0,
                        interval_low=570.0,
                        interval_high=580.0,
                        confidence_grade="C_medium",
                        can_enter_prediction_model=True,  # Even if True, C_medium MUST be blocked!
                        can_serve_as_safety_anchor=False,
                    ),
                    _make_calibrated_fact(
                        school_name="D级线索学校",
                        school_code="010902",
                        point_estimate=560.0,
                        interval_low=550.0,
                        interval_high=570.0,
                        confidence_grade="D_low_lead",
                        can_enter_prediction_model=False,
                        can_serve_as_safety_anchor=False,
                    ),
                    _make_calibrated_fact(
                        school_name="熔断冲突学校A",
                        school_code="010903",
                        point_estimate=588.0,
                        interval_low=585.0,
                        interval_high=591.0,
                        confidence_grade="B_high",
                        effective_status="active",
                        conflict_status="frozen_anomaly",  # conflict_status frozen -> MUST block!
                        can_enter_prediction_model=True,
                    ),
                    _make_calibrated_fact(
                        school_name="熔断状态学校B",
                        school_code="010904",
                        point_estimate=582.0,
                        interval_low=580.0,
                        interval_high=584.0,
                        confidence_grade="A_official",
                        effective_status="frozen_anomaly",
                        conflict_status="consistent",
                        can_enter_prediction_model=True,
                    ),
                    _make_calibrated_fact(
                        school_name="已替代旧版学校",
                        school_code="010905",
                        point_estimate=601.0,
                        interval_low=601.0,
                        interval_high=601.0,
                        confidence_grade="A_official",
                        effective_status="superseded",
                        conflict_status="consistent",
                        can_enter_prediction_model=True,
                    ),
                    _make_calibrated_fact(
                        school_name="禁入模型B级学校",
                        school_code="010906",
                        point_estimate=599.0,
                        interval_low=598.0,
                        interval_high=600.0,
                        confidence_grade="B_high",
                        effective_status="active",
                        conflict_status="consistent",
                        can_enter_prediction_model=False,  # model entry False -> MUST block!
                    ),
                ]
            )
            await session.commit()

        before_counts = _table_counts(db_path, ("data_facts", "data_releases", "data_release_items"))

        async with factory() as session:
            preview = await preview_calibrated_release(session, region="西安", reference_year=2026)
            assert preview.eligible_count == 0
            assert preview.changed_count == 0
            assert preview.diff_items == []
            assert preview.can_publish is False
            assert any(b.code == "no_eligible_candidates" for b in preview.blocking_reasons)
            assert preview.intercepted_counts["C_medium"] == 1
            assert preview.intercepted_counts["D_low_lead"] == 1
            assert preview.intercepted_counts["frozen_anomaly"] == 2
            assert preview.intercepted_counts["superseded"] == 1
            assert preview.intercepted_counts["model_entry_blocked"] == 1
            assert preview.intercepted_counts["total_intercepted"] == 6

            with pytest.raises(HTTPException) as exc_info:
                await publish_calibrated_release(session, region="西安", reference_year=2026, actor="ops_admin")
            assert exc_info.value.status_code == 422

        # Zero DB changes when blocked!
        after_counts = _table_counts(db_path, ("data_facts", "data_releases", "data_release_items"))
        assert after_counts == before_counts

        # Now test duplicate canonical key gate blocking
        async with factory() as session:
            session.add_all(
                [
                    _make_calibrated_fact(
                        school_name="重复键测试校",
                        school_code="010999",
                        point_estimate=595.0,
                        interval_low=594.0,
                        interval_high=596.0,
                        confidence_grade="B_high",
                        fact_version="v1",
                    ),
                    _make_calibrated_fact(
                        school_name="重复键测试校",
                        school_code="010999",
                        point_estimate=596.0,
                        interval_low=595.0,
                        interval_high=597.0,
                        confidence_grade="B_high",
                        fact_version="v2",
                    ),
                ]
            )
            await session.commit()

        async with factory() as session:
            dup_preview = await preview_calibrated_release(session, region="西安", reference_year=2026)
            assert dup_preview.can_publish is False
            assert any(b.code == "duplicate_canonical_key" for b in dup_preview.blocking_reasons)
            with pytest.raises(HTTPException) as dup_exc:
                await publish_calibrated_release(session, region="西安", reference_year=2026, actor="ops_admin")
            assert dup_exc.value.status_code == 422

        assert _table_counts(db_path, ("data_facts", "data_releases", "data_release_items")) == before_counts

    try:
        asyncio.run(_run())
    finally:
        asyncio.run(engine.dispose())


# ---------------------------------------------------------------------------
# 3. Full End-to-End Lifecycle: Preview -> Publish -> Consume -> Idempotency -> Rollback -> Atomic Error
# ---------------------------------------------------------------------------


def test_p4_1_full_lifecycle_preview_publish_consume_rollback_and_atomicity(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "p4_1_lifecycle.db"
    db_url = f"sqlite+aiosqlite:///{db_path}"
    asyncio.run(_create_all_tables(db_url))
    engine, factory, override_session = _make_session_override(db_url)
    _setup_admin_env(tmp_path, monkeypatch)

    admin_module = _load_admin_portal_module()
    _patch_admin_proxy_to_backend_asgi(monkeypatch, admin_module)
    backend_app.dependency_overrides[get_session] = override_session

    async def _seed_all() -> dict[str, str]:
        base = await _seed_baseline_release(factory)
        async with factory() as session:
            raw_ev = RawAdmissionEvidence(
                id=str(uuid4()),
                source_platform="xiaohongshu",
                author_type="parent_student",
                source_tier="L2",
                effective_tier="L2",
                has_primary_artifact=True,
                evidence_id=base["evidence_id"],
                city="西安",
                admission_unit="西安城六区",
                district="碑林区",
                school_name="西安市第三中学",
                school_code="010104",
                campus="本部",
                reference_year=2026,
                batch="第二批次",
                admission_type="统招",
                metric_type="cutoff_score",
                raw_value="595.5",
                numeric_min=595.5,
                numeric_max=595.5,
                score_full_mark=640.0,
            )
            session.add(raw_ev)
            await session.flush()

            # 2 Eligible A/B calibrated schools:
            # - School A (B_high): updates existing 西安市第三中学 (590.0 -> 595.5, delta=+5.5)
            # - School B (A_official): adds brand-new 西安高新第一中学 (615.0)
            cal_b = _make_calibrated_fact(
                school_name="西安市第三中学",
                school_code="010104",
                point_estimate=595.5,
                interval_low=594.0,
                interval_high=597.0,
                confidence_grade="B_high",
                district="碑林区",
                fact_version="v2026_b1",
                n_eff=4.5,
                supporting_evidence_ids=[raw_ev.id],
            )
            cal_a = _make_calibrated_fact(
                school_name="西安高新第一中学",
                school_code="010401",
                point_estimate=615.0,
                interval_low=615.0,
                interval_high=615.0,
                confidence_grade="A_official",
                district="雁塔区",
                batch="第一批次",
                fact_version="v2026_a1",
                n_eff=1.0,
                supporting_evidence_ids=[],
            )
            # 4 Ineligible records mixed in (MUST be 100% intercepted!)
            cal_c = _make_calibrated_fact(
                school_name="混入C级学校",
                school_code="010801",
                point_estimate=570.0,
                interval_low=565.0,
                interval_high=575.0,
                confidence_grade="C_medium",
                can_enter_prediction_model=False,
            )
            cal_d = _make_calibrated_fact(
                school_name="混入D级学校",
                school_code="010802",
                point_estimate=555.0,
                interval_low=550.0,
                interval_high=560.0,
                confidence_grade="D_low_lead",
                can_enter_prediction_model=False,
            )
            cal_frozen = _make_calibrated_fact(
                school_name="混入熔断学校",
                school_code="010803",
                point_estimate=585.0,
                interval_low=583.0,
                interval_high=587.0,
                confidence_grade="B_high",
                conflict_status="frozen_anomaly",
                can_enter_prediction_model=True,
            )
            cal_superseded = _make_calibrated_fact(
                school_name="西安市第三中学",
                school_code="010104",
                point_estimate=591.0,
                interval_low=590.0,
                interval_high=592.0,
                confidence_grade="B_high",
                effective_status="superseded",
                fact_version="v2026_old",
            )
            session.add_all([cal_b, cal_a, cal_c, cal_d, cal_frozen, cal_superseded])
            await session.commit()
            return {
                **base,
                "cal_b_id": cal_b.id,
                "cal_a_id": cal_a.id,
                "cal_c_id": cal_c.id,
                "cal_d_id": cal_d.id,
                "cal_frozen_id": cal_frozen.id,
                "cal_superseded_id": cal_superseded.id,
            }

    seeded = asyncio.run(_seed_all())

    try:
        with TestClient(admin_module.app) as client:
            login_resp = client.post(
                "/api/auth/login",
                json={"username": "ops_admin", "password": "AdminPass123!"},
            )
            assert login_resp.status_code == 200
            csrf_token = login_resp.json()["csrf_token"]
            headers = {"X-CSRF-Token": csrf_token}

            # ---- Step 1: Strictly Read-Only Preview ----
            counts_before_preview = _table_counts(
                db_path, ("data_facts", "data_releases", "data_release_items")
            )
            prev_resp = client.post(
                "/api/data/ops/evidence-calibration/release/preview",
                json={"region": "西安", "reference_year": 2026, "admission_type": "统招"},
                headers=headers,
            )
            assert prev_resp.status_code == 200, prev_resp.text
            assert prev_resp.headers.get("cache-control") == "private, no-store"
            prev_body = prev_resp.json()

            assert prev_body["can_publish"] is True
            assert prev_body["blocking_reasons"] == []
            assert prev_body["eligible_count"] == 2
            assert prev_body["added_count"] == 1
            assert prev_body["updated_count"] == 1
            assert prev_body["unchanged_count"] == 0
            assert prev_body["current_release"]["id"] == seeded["release_id"]
            assert prev_body["intercepted_counts"]["C_medium"] == 1
            assert prev_body["intercepted_counts"]["D_low_lead"] == 1
            assert prev_body["intercepted_counts"]["frozen_anomaly"] == 1
            assert prev_body["intercepted_counts"]["superseded"] == 1
            assert prev_body["intercepted_counts"]["total_intercepted"] == 4

            # Preserved summary must keep untouched school (1), curve (1), plan (1), policy (1) = 4
            preserved = prev_body["preserved_summary"]
            assert preserved["total_preserved_facts"] == 4
            assert preserved["preserved_other_school_cutoffs"] == 1
            assert preserved["preserved_curve_facts"] == 1
            assert preserved["preserved_plan_facts"] == 1
            assert preserved["preserved_policy_facts"] == 1

            diff_by_code = {item["school_code"]: item for item in prev_body["diff_items"]}
            assert set(diff_by_code.keys()) == {"010104", "010401"}

            sz_diff = diff_by_code["010104"]
            assert sz_diff["action"] == "updated"
            assert sz_diff["confidence_grade"] == "B_high"
            assert sz_diff["mapped_data_fact_confidence"] == "verified"
            assert sz_diff["old_score"] == 590.0
            assert sz_diff["new_score"] == 595.5
            assert sz_diff["delta_score"] == 5.5
            assert sz_diff["interval_low"] == 594.0
            assert sz_diff["interval_high"] == 597.0
            assert isinstance(sz_diff["derived_rank"], int) and sz_diff["derived_rank"] > 0

            gx_diff = diff_by_code["010401"]
            assert gx_diff["action"] == "added"
            assert gx_diff["confidence_grade"] == "A_official"
            assert gx_diff["mapped_data_fact_confidence"] == "official"
            assert gx_diff["old_score"] is None
            assert gx_diff["new_score"] == 615.0
            assert gx_diff["delta_score"] is None
            assert gx_diff["derived_rank"] == 2100

            # Preview MUST NOT write anything to the database
            counts_after_preview = _table_counts(
                db_path, ("data_facts", "data_releases", "data_release_items")
            )
            assert counts_after_preview == counts_before_preview

            # ---- Step 2: Atomic One-Click Publish ----
            pub_resp = client.post(
                "/api/data/ops/evidence-calibration/release/publish",
                json={
                    "region": "西安",
                    "reference_year": 2026,
                    "admission_type": "统招",
                    "release_note": "P4-1 首批 A/B 级校准校上线",
                    "expected_preview_digest": prev_body["preview_digest"],
                },
                headers=headers,
            )
            assert pub_resp.status_code == 201, pub_resp.text
            pub_body = pub_resp.json()
            v2_release_id = pub_body["release"]["id"]
            assert v2_release_id != seeded["release_id"]
            assert pub_body["previous_release_id"] == seeded["release_id"]
            assert pub_body["added_count"] == 1
            assert pub_body["updated_count"] == 1
            assert pub_body["published_fact_count"] == 6  # 4 preserved + 2 newly published
            assert set(pub_body["published_calibrated_fact_ids"]) == {
                seeded["cal_b_id"],
                seeded["cal_a_id"],
            }

            # Verify DB writebacks, confidence mapping, and traceability
            async def _verify_after_publish():
                async with factory() as session:
                    cal_b = await session.get(CalibratedAdmissionFact, seeded["cal_b_id"])
                    cal_a = await session.get(CalibratedAdmissionFact, seeded["cal_a_id"])
                    assert cal_b is not None and cal_b.published_fact_id is not None
                    assert cal_a is not None and cal_a.published_fact_id is not None

                    # Blocked facts MUST still have published_fact_id == None
                    for blocked_id in (
                        seeded["cal_c_id"],
                        seeded["cal_d_id"],
                        seeded["cal_frozen_id"],
                        seeded["cal_superseded_id"],
                    ):
                        blocked_row = await session.get(CalibratedAdmissionFact, blocked_id)
                        assert blocked_row is not None and blocked_row.published_fact_id is None

                    df_b = await session.get(DataFact, cal_b.published_fact_id)
                    df_a = await session.get(DataFact, cal_a.published_fact_id)
                    assert df_b is not None and df_b.confidence == "verified"
                    assert df_a is not None and df_a.confidence == "official"
                    assert df_b.scope["canonical_admission"] is True
                    assert df_b.scope["confidence_grade"] == "B_high"
                    assert df_b.scope["calibrated_fact_id"] == cal_b.id
                    assert df_b.scope["fact_version"] == "v2026_b1"
                    assert df_b.value["effective_independent_samples"] == 4.5
                    assert df_b.value["interval_low"] == 594.0
                    assert df_b.value["interval_high"] == 597.0
                    assert df_b.value["rank_kind"] == "curve_derived"
                    assert seeded["evidence_id"] in df_b.evidence_ids

                    assert df_a.scope["canonical_admission"] is True
                    assert df_a.scope["confidence_grade"] == "A_official"
                    assert df_a.scope["calibrated_fact_id"] == cal_a.id
                    assert df_a.value["rank"] == 2100
                    assert df_a.value["rank_kind"] == "curve_derived"

                    # ---- Step 3: Real PublishedReferenceDataService Consumption ----
                    bundle = await PublishedReferenceDataService(session).load_historical_bundle(
                        "西安", 2027
                    )
                    assert bundle is not None
                    assert bundle.release_id == v2_release_id
                    assert len(bundle.rank_points) == 6
                    assert bundle.policy_summary == "2026年西安城六区总分640分，实行平行志愿。"

                    refs_by_name = {ref.name: ref for ref in bundle.school_references}
                    assert set(refs_by_name.keys()) == {
                        "西安市第一中学",
                        "西安市第三中学",
                        "西安高新第一中学",
                    }
                    # Untouched school + plan preserved!
                    assert refs_by_name["西安市第一中学"].score == 580.0
                    assert refs_by_name["西安市第一中学"].plan == 450
                    # Updated B_high school consumed!
                    assert refs_by_name["西安市第三中学"].score == 595.5
                    assert refs_by_name["西安市第三中学"].rank_kind == "curve_derived"
                    assert refs_by_name["西安市第三中学"].fact_id == df_b.id
                    # Added A_official school consumed!
                    assert refs_by_name["西安高新第一中学"].score == 615.0
                    assert refs_by_name["西安高新第一中学"].rank == 2100
                    assert refs_by_name["西安高新第一中学"].rank_kind == "curve_derived"
                    assert refs_by_name["西安高新第一中学"].fact_id == df_a.id

            asyncio.run(_verify_after_publish())

            # ---- Step 4: Idempotent Repeat-Publish Protection ----
            counts_after_v2 = _table_counts(
                db_path, ("data_facts", "data_releases", "data_release_items")
            )
            repeat_prev = client.post(
                "/api/data/ops/evidence-calibration/release/preview",
                json={"region": "西安", "reference_year": 2026, "admission_type": "统招"},
                headers=headers,
            )
            assert repeat_prev.status_code == 200
            repeat_prev_body = repeat_prev.json()
            assert repeat_prev_body["can_publish"] is False
            assert repeat_prev_body["unchanged_count"] == 2
            assert repeat_prev_body["changed_count"] == 0
            assert any(b["code"] == "no_changes_to_publish" for b in repeat_prev_body["blocking_reasons"])

            repeat_pub = client.post(
                "/api/data/ops/evidence-calibration/release/publish",
                json={"region": "西安", "reference_year": 2026, "admission_type": "统招"},
                headers=headers,
            )
            assert repeat_pub.status_code == 409
            assert (
                _table_counts(db_path, ("data_facts", "data_releases", "data_release_items"))
                == counts_after_v2
            )

            # ---- Step 5: One-Click Rollback & Real Consumer Restoration ----
            rb_resp = client.post(
                "/api/data/ops/evidence-calibration/release/rollback",
                json={
                    "target_release_id": seeded["release_id"],
                    "region": "西安",
                    "reference_year": 2026,
                    "reason": "演练一键回滚至基线稳定版",
                },
                headers=headers,
            )
            assert rb_resp.status_code == 200, rb_resp.text
            rb_body = rb_resp.json()
            v3_release_id = rb_body["new_release"]["id"]
            assert rb_body["rolled_back_from_release_id"] == v2_release_id
            assert rb_body["rolled_back_to_release_id"] == seeded["release_id"]
            assert rb_body["restored_fact_count"] == 5
            assert rb_body["synced_calibrated_facts_count"] == 2

            async def _verify_after_rollback():
                async with factory() as session:
                    # Immutable history: v1, v2, v3 all exist!
                    all_rel_ids = set(
                        (await session.scalars(select(DataRelease.id))).all()
                    )
                    assert {seeded["release_id"], v2_release_id, v3_release_id}.issubset(all_rel_ids)

                    # published_fact_id synced back to None since v1 predated calibrated facts
                    cal_b = await session.get(CalibratedAdmissionFact, seeded["cal_b_id"])
                    cal_a = await session.get(CalibratedAdmissionFact, seeded["cal_a_id"])
                    assert cal_b is not None and cal_b.published_fact_id is None
                    assert cal_a is not None and cal_a.published_fact_id is None

                    # Real PublishedReferenceDataService now reads pre-publish v1 state!
                    bundle = await PublishedReferenceDataService(session).load_historical_bundle(
                        "西安", 2027
                    )
                    assert bundle is not None
                    assert bundle.release_id == v3_release_id
                    refs_by_name = {ref.name: ref for ref in bundle.school_references}
                    assert set(refs_by_name.keys()) == {"西安市第一中学", "西安市第三中学"}
                    assert refs_by_name["西安市第一中学"].score == 580.0
                    assert refs_by_name["西安市第三中学"].score == 590.0
                    assert "西安高新第一中学" not in refs_by_name
                    assert len(bundle.rank_points) == 6
                    assert bundle.policy_summary == "2026年西安城六区总分640分，实行平行志愿。"

            asyncio.run(_verify_after_rollback())

            # ---- Step 6: Injected-Exception Atomic Rollback ----
            counts_before_crash = _table_counts(
                db_path, ("data_facts", "data_releases", "data_release_items")
            )

            async def _failing_add_release(self, release, facts):
                raise RuntimeError("injected_release_write_failure")

            monkeypatch.setattr(DataRepository, "add_release", _failing_add_release)

            async def _run_injected_failure():
                async with factory() as session:
                    with pytest.raises(RuntimeError, match="injected_release_write_failure"):
                        await publish_calibrated_release(
                            session,
                            region="西安",
                            reference_year=2026,
                            admission_type="统招",
                            actor="ops_admin",
                            release_note="故障注入回滚验证",
                        )

            asyncio.run(_run_injected_failure())

            # Verify 100% atomic rollback: zero partial DataFact, zero new DataRelease, published_fact_id still None!
            counts_after_crash = _table_counts(
                db_path, ("data_facts", "data_releases", "data_release_items")
            )
            assert counts_after_crash == counts_before_crash

            async def _verify_no_partial_writeback():
                async with factory() as session:
                    cal_b = await session.get(CalibratedAdmissionFact, seeded["cal_b_id"])
                    cal_a = await session.get(CalibratedAdmissionFact, seeded["cal_a_id"])
                    assert cal_b is not None and cal_b.published_fact_id is None
                    assert cal_a is not None and cal_a.published_fact_id is None

            asyncio.run(_verify_no_partial_writeback())
    finally:
        backend_app.dependency_overrides.pop(get_session, None)
        asyncio.run(engine.dispose())


# ---------------------------------------------------------------------------
# 4. Frontend 4th Sub-Tab & Zero Unsafe DOM Sinks
# ---------------------------------------------------------------------------


def test_p4_1_frontend_release_publish_tab_and_zero_innerhtml():
    js_source = EVIDENCE_CALIBRATION_JS.read_text(encoding="utf-8")
    html_source = INDEX_HTML.read_text(encoding="utf-8")

    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert forbidden not in js_source, f"Forbidden DOM sink {forbidden} found in evidence-calibration.js"

    assert "发布到预测包" in js_source
    assert "运行发布预演" in js_source
    assert "确认发布新版预测包" in js_source
    assert "回滚到上一稳定版" in js_source
    assert "data/ops/evidence-calibration/release/preview" in js_source
    assert "data/ops/evidence-calibration/release/publish" in js_source
    assert "data/ops/evidence-calibration/release/rollback" in js_source
    assert "X-CSRF-Token" in js_source
    assert "evidence-calibration.js?v=20261227-6" in html_source
    assert "styles.css?v=20261227-6" in html_source


def test_p4_1_auto_rollback_stale_digest_and_initial_release(tmp_path: Path, monkeypatch):
    """Verify initial publish (no base release), stale preview_digest 409, and auto previous_release_id rollback."""
    db_path = tmp_path / "p4_1_edge.db"
    db_url = f"sqlite+aiosqlite:///{db_path}"
    asyncio.run(_create_all_tables(db_url))
    engine, factory, override_session = _make_session_override(db_url)
    _setup_admin_env(tmp_path, monkeypatch)

    admin_module = _load_admin_portal_module()
    _patch_admin_proxy_to_backend_asgi(monkeypatch, admin_module)
    backend_app.dependency_overrides[get_session] = override_session

    async def _seed_one_ab():
        async with factory() as session:
            f1 = _make_calibrated_fact(
                school_name="西安铁一中学",
                school_code="010301",
                point_estimate=607.0,
                interval_low=606.0,
                interval_high=608.0,
                confidence_grade="B_high",
                fact_version="v1",
            )
            session.add(f1)
            await session.commit()
            return f1.id

    f1_id = asyncio.run(_seed_one_ab())

    try:
        with TestClient(admin_module.app) as client:
            login_resp = client.post(
                "/api/auth/login",
                json={"username": "ops_admin", "password": "AdminPass123!"},
            )
            assert login_resp.status_code == 200
            headers = {"X-CSRF-Token": login_resp.json()["csrf_token"]}

            # Dedicated /api/evidence-calibration/release/status works for admin
            st = client.get("/api/evidence-calibration/release/status", params={"region": "西安", "reference_year": 2026})
            assert st.status_code == 200
            st_body = st.json()
            assert st_body["current_release"] is None
            assert st_body["can_publish"] is True
            assert st_body["added_count"] == 1

            # Stale preview_digest rejected with 409
            stale = client.post(
                "/api/evidence-calibration/release/publish",
                json={
                    "region": "西安",
                    "reference_year": 2026,
                    "expected_preview_digest": "0" * 64,
                },
                headers=headers,
            )
            assert stale.status_code == 409

            # Publish initial v1 release
            pub1 = client.post(
                "/api/evidence-calibration/release/publish",
                json={
                    "region": "西安",
                    "reference_year": 2026,
                    "expected_preview_digest": st_body["preview_digest"],
                    "release_note": "首次初始发布",
                },
                headers=headers,
            )
            assert pub1.status_code == 201, pub1.text
            rel1_id = pub1.json()["release"]["id"]
            assert pub1.json()["previous_release_id"] is None

            # Rollback with no prior release -> 422
            no_prev_rb = client.post(
                "/api/evidence-calibration/release/rollback",
                json={"region": "西安", "reference_year": 2026},
                headers=headers,
            )
            assert no_prev_rb.status_code == 422

            # Add a second calibrated school and publish v2
            async def _add_second():
                async with factory() as session:
                    session.add(
                        _make_calibrated_fact(
                            school_name="西北工业大学附属中学",
                            school_code="010302",
                            point_estimate=612.0,
                            interval_low=612.0,
                            interval_high=612.0,
                            confidence_grade="A_official",
                            fact_version="v1",
                        )
                    )
                    await session.commit()

            asyncio.run(_add_second())

            pub2 = client.post(
                "/api/evidence-calibration/release/publish",
                json={"region": "西安", "reference_year": 2026, "release_note": "新增西工大附中"},
                headers=headers,
            )
            assert pub2.status_code == 201, pub2.text
            rel2_id = pub2.json()["release"]["id"]
            assert pub2.json()["previous_release_id"] == rel1_id

            # Auto-rollback (target_release_id omitted) resolves rel1_id automatically!
            auto_rb = client.post(
                "/api/evidence-calibration/release/rollback",
                json={"region": "西安", "reference_year": 2026, "reason": "自动回退上一稳定版"},
                headers=headers,
            )
            assert auto_rb.status_code == 200, auto_rb.text
            assert auto_rb.json()["rolled_back_from_release_id"] == rel2_id
            assert auto_rb.json()["rolled_back_to_release_id"] == rel1_id

            # Verify PublishedReferenceDataService has ONLY 西安铁一中学 (rel1 state) and f1 still linked!
            async def _verify_auto_rb():
                async with factory() as session:
                    f1 = await session.get(CalibratedAdmissionFact, f1_id)
                    assert f1 is not None and f1.published_fact_id is not None
                    bundle = await PublishedReferenceDataService(session).load_historical_bundle("西安", 2027)
                    assert bundle is not None
                    assert [r.name for r in bundle.school_references] == ["西安铁一中学"]

            asyncio.run(_verify_auto_rb())
    finally:
        backend_app.dependency_overrides.pop(get_session, None)
        asyncio.run(engine.dispose())
