"""Isolated end-to-end tests for P1-4 /ops/ Evidence & Calibration dashboard and pilot seeder."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import httpx
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import get_session
from app.domain.evidence_models import CalibratedAdmissionFact, RawAdmissionEvidence
from app.domain.models import Base
from app.main import app as backend_app

REPO_ROOT = Path(__file__).resolve().parents[2]
SEED_SCRIPT = REPO_ROOT / "backend" / "scripts" / "seed_p1_pilot_to_db.py"
ADMIN_PORTAL_MAIN = REPO_ROOT / "backend" / "admin_portal" / "main.py"
EVIDENCE_CALIBRATION_JS = (
    REPO_ROOT / "backend" / "admin_portal" / "static" / "evidence-calibration.js"
)


def _load_admin_portal_module(module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, ADMIN_PORTAL_MAIN)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_seed_module():
    spec = importlib.util.spec_from_file_location("seed_p1_pilot_to_db_qa", SEED_SCRIPT)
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

    return engine, _override_get_session


def _patch_admin_proxy_to_backend_asgi(monkeypatch, admin_module) -> None:
    """Route admin_portal httpx proxy calls in-process to backend_app via ASGITransport."""
    real_async_client = httpx.AsyncClient

    def _asgi_client(*args, **kwargs):
        kwargs.pop("transport", None)
        return real_async_client(
            *args,
            transport=httpx.ASGITransport(app=backend_app),
            **kwargs,
        )

    monkeypatch.setattr(admin_module.httpx, "AsyncClient", _asgi_client)


def test_ops_evidence_calibration_auth_empty_and_populated_drilldown(monkeypatch, tmp_path: Path):
    """Verify /ops/ auth enforcement, empty state, 27-school overview filtering, and drilldown."""
    # 1. Configure isolated SQLite DB for backend & isolated admin-portal data dir.
    isolated_db = tmp_path / "isolated_nextpath.db"
    db_url = f"sqlite+aiosqlite:///{isolated_db}"
    asyncio.run(_create_all_tables(db_url))

    admin_dir = tmp_path / "admin-data"
    monkeypatch.setenv("NEXT_PATH_ADMIN_DATA_DIR", str(admin_dir))
    monkeypatch.setenv("NEXT_PATH_ADMIN_USERNAME", "ops-admin")
    monkeypatch.setenv("NEXT_PATH_ADMIN_PASSWORD", "ops-secret-password-1")
    monkeypatch.setenv("NEXT_PATH_ADMIN_SESSION_SECRET", "ops-session-secret-qa")
    monkeypatch.setenv("DATA_ADMIN_KEY", "qa-data-admin-key")
    monkeypatch.setenv("NEXT_PATH_API_BASE", "http://testbackend/api/v1/data")
    monkeypatch.setattr(settings, "data_admin_key", "qa-data-admin-key")

    admin_module = _load_admin_portal_module("qa_admin_portal_ec")
    _patch_admin_proxy_to_backend_asgi(monkeypatch, admin_module)

    engine, session_override = _make_session_override(db_url)
    backend_app.dependency_overrides[get_session] = session_override
    try:
        # Direct backend API auth enforcement (403 without X-Data-Admin-Key).
        with TestClient(backend_app) as backend_client:
            assert backend_client.get("/api/v1/data/ops/evidence-calibration/overview").status_code == 403
            assert backend_client.get("/api/v1/data/ops/evidence-calibration/facts/nonexistent").status_code == 403

        with TestClient(admin_module.app, base_url="https://testserver") as client:
            prefix_headers = {"X-Forwarded-Prefix": "/ops", "X-Forwarded-Proto": "https"}

            # 2. Unauthenticated requests MUST be rejected (401 on API, 303 redirect on page).
            assert client.get("/api/evidence-calibration/overview").status_code == 401
            assert client.get("/api/evidence-calibration/facts/fake-id").status_code == 401
            assert client.get("/api/data/ops/evidence-calibration/overview").status_code == 401
            page_unauth = client.get("/", headers=prefix_headers, follow_redirects=False)
            assert page_unauth.status_code == 303
            assert page_unauth.headers["location"] == "/ops/login"

            # 3. Login as admin.
            login_resp = client.post(
                "/api/auth/login",
                headers=prefix_headers,
                json={"username": "ops-admin", "password": "ops-secret-password-1"},
            )
            assert login_resp.status_code == 200

            # Page renders with the new "证据与校准" tab and JS asset under /ops prefix.
            page_resp = client.get("/", headers=prefix_headers)
            assert page_resp.status_code == 200
            assert 'data-view="evidenceCalibration"' in page_resp.text
            assert "证据与校准" in page_resp.text
            assert "/ops/assets/evidence-calibration.js" in page_resp.text

            # 4. Empty DB state returns 200 with zeroed KPIs and empty items list.
            empty_resp = client.get("/api/evidence-calibration/overview")
            assert empty_resp.status_code == 200
            assert empty_resp.headers["cache-control"] == "private, no-store"
            empty_body = empty_resp.json()
            assert empty_body["kpis"]["raw_evidence_total"] == 0
            assert empty_body["kpis"]["covered_school_count"] == 0
            assert empty_body["kpis"]["active_calibrated_fact_count"] == 0
            assert empty_body["kpis"]["outlier_evidence_total"] == 0
            assert empty_body["kpis"]["safety_anchor_intercepted_count"] == 0
            assert empty_body["items"] == []
            assert empty_body["total"] == 0

            # Unknown fact detail returns 404.
            assert client.get("/api/evidence-calibration/facts/does-not-exist").status_code == 404

            # 5. Seed the 27-school pilot dataset into the isolated DB.
            seed_mod = _load_seed_module()
            seed_summary = asyncio.run(seed_mod.run_seed_pilot_to_db(database_url=db_url, dry_run=False))
            assert seed_summary["after"]["raw_evidence_rows"] == 263
            assert seed_summary["after"]["active_calibrated_fact_rows"] == 41

            # 6. Overview KPIs and full list on populated 27-school DB.
            overview_resp = client.get("/api/evidence-calibration/overview")
            assert overview_resp.status_code == 200
            assert overview_resp.headers["cache-control"] == "private, no-store"
            overview = overview_resp.json()

            kpis = overview["kpis"]
            assert kpis["raw_evidence_total"] == 263
            assert kpis["covered_school_count"] == 27
            assert kpis["active_calibrated_fact_count"] == 41
            assert kpis["confidence_grade_distribution"] == {
                "A_official": 0,
                "B_high": 0,
                "C_medium": 27,
                "D_low_lead": 14,
            }
            assert kpis["conflict_status_distribution"]["consistent"] == 24
            assert kpis["conflict_status_distribution"]["minor_spread"] == 17
            assert kpis["outlier_evidence_total"] == 8
            assert kpis["safety_anchor_intercepted_count"] == 41
            assert kpis["ranking_excluded_count"] == 14
            assert set(overview["filters"]["districts"]) == {"碑林区", "莲湖区"}

            # 7. Verify filters: district, confidence_grade, conflict_status, admission_type, q.
            beilin = client.get("/api/evidence-calibration/overview", params={"district": "碑林区"}).json()
            assert beilin["total"] > 0
            assert all(row["district"] == "碑林区" for row in beilin["items"])

            d_only = client.get("/api/evidence-calibration/overview", params={"confidence_grade": "D_low_lead"}).json()
            assert d_only["total"] == 14
            for row in d_only["items"]:
                assert row["confidence_grade"] == "D_low_lead"
                assert row["confidence_label"] == "线索待验证"
                assert row["display_value_mode"] == "hidden_unverified"
                assert row["display_score_text"] is None
                assert row["display_interval"] is None
                assert row["display_point_estimate"] is None
                assert row["ranking_excluded"] is True
                assert row["safety_anchor_eligible"] is False

            c_only = client.get("/api/evidence-calibration/overview", params={"confidence_grade": "C_medium"}).json()
            assert c_only["total"] == 27
            for row in c_only["items"]:
                assert row["confidence_label"] == "参考区间（存在波动）"
                assert row["display_value_mode"] == "interval_only"
                assert row["display_point_estimate"] is None
                assert row["display_interval"] is not None
                assert row["display_score_text"] is not None
                assert row["safety_anchor_eligible"] is False

            minor_only = client.get("/api/evidence-calibration/overview", params={"conflict_status": "minor_spread"}).json()
            assert minor_only["total"] == 17
            assert all(row["conflict_status"] == "minor_spread" for row in minor_only["items"])

            d2g_only = client.get("/api/evidence-calibration/overview", params={"admission_type": "定转统"}).json()
            assert d2g_only["total"] == 14
            assert all(row["admission_type"] == "定转统" for row in d2g_only["items"])

            # Search 西北工业大学附属中学 by code and drill down into outlier 604.0 & 5-step audit log.
            nwpu_search = client.get("/api/evidence-calibration/overview", params={"q": "010102"}).json()
            assert nwpu_search["total"] >= 1
            nwpu_general = next(r for r in nwpu_search["items"] if r["admission_type"] == "统招")
            assert nwpu_general["school_name"] == "西北工业大学附属中学"
            assert nwpu_general["outlier_evidence_count"] == 1
            assert nwpu_general["outlier_preview"][0]["score"] == pytest.approx(604.0)

            nwpu_detail_resp = client.get(f"/api/evidence-calibration/facts/{nwpu_general['id']}")
            assert nwpu_detail_resp.status_code == 200
            assert nwpu_detail_resp.headers["cache-control"] == "private, no-store"
            nwpu_detail = nwpu_detail_resp.json()
            assert nwpu_detail["fact"]["school_code"] == "010102"
            outliers = [ev for ev in nwpu_detail["raw_evidence"] if ev["is_outlier"]]
            assert len(outliers) == 1
            assert outliers[0]["numeric_min"] == pytest.approx(604.0)
            assert outliers[0]["evidence_role"] == "outlier"
            assert outliers[0]["origin_cluster_key"]
            assert len(nwpu_detail["audit"]["step_audit_log"]) == 5
            assert isinstance(nwpu_detail["audit"]["cross_validation_checks"], dict)
            assert len(nwpu_detail["clusters"]) >= 1

            # Verify 庆安高级中学 outlier 592.0 drilldown.
            qingan_search = client.get("/api/evidence-calibration/overview", params={"q": "庆安"}).json()
            qingan_general = next(r for r in qingan_search["items"] if r["admission_type"] == "统招")
            qingan_detail = client.get(f"/api/evidence-calibration/facts/{qingan_general['id']}").json()
            qingan_outliers = [ev for ev in qingan_detail["raw_evidence"] if ev["is_outlier"]]
            assert len(qingan_outliers) == 1
            assert qingan_outliers[0]["numeric_min"] == pytest.approx(592.0)

            # Verify /api/data/ops/evidence-calibration/overview proxy path also works with auth.
            data_proxy_resp = client.get("/api/data/ops/evidence-calibration/overview")
            assert data_proxy_resp.status_code == 200
            assert data_proxy_resp.json()["kpis"]["covered_school_count"] == 27
    finally:
        backend_app.dependency_overrides.pop(get_session, None)
        asyncio.run(engine.dispose())


def test_seed_p1_pilot_to_db_dry_run_and_double_run_idempotency(tmp_path: Path):
    """Verify CLI --dry-run makes zero writes and two consecutive apply runs are strictly idempotent."""
    db_file = tmp_path / "pilot_idempotent.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    asyncio.run(_create_all_tables(db_url))

    protected_tables = (
        "data_facts",
        "data_releases",
        "student_profiles",
        "exams",
        "student_reports",
    )

    def _table_row_counts() -> dict[str, int]:
        with sqlite3.connect(db_file) as conn:
            counts: dict[str, int] = {}
            for table in (*protected_tables, "raw_admission_evidence", "calibrated_admission_fact"):
                counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            return counts

    def _fact_ids() -> list[str]:
        with sqlite3.connect(db_file) as conn:
            return [
                row[0]
                for row in conn.execute("SELECT id FROM calibrated_admission_fact ORDER BY id").fetchall()
            ]

    # 1. Dry-run performs ZERO writes.
    dry_proc = subprocess.run(
        [sys.executable, str(SEED_SCRIPT), "--dry-run", "--database-url", db_url],
        capture_output=True,
        text=True,
        check=True,
    )
    dry_summary = json.loads(dry_proc.stdout)
    assert dry_summary["mode"] == "dry_run"
    assert dry_summary["tables_touched"] == []
    assert dry_summary["before"]["raw_evidence_rows"] == 0
    assert dry_summary["after"]["raw_evidence_rows"] == 0
    assert dry_summary["projected_seed"]["raw_evidence_items"] == 263
    assert dry_summary["projected_seed"]["calibrated_fact_items"] == 41
    assert dry_summary["excluded_outliers_count"] == 8
    counts_after_dry = _table_row_counts()
    assert all(v == 0 for v in counts_after_dry.values())

    # 2. First apply run seeds 27 schools / 263 raw evidence / 41 calibrated facts.
    run1_proc = subprocess.run(
        [sys.executable, str(SEED_SCRIPT), "--database-url", db_url],
        capture_output=True,
        text=True,
        check=True,
    )
    run1 = json.loads(run1_proc.stdout)
    assert run1["mode"] == "apply"
    assert run1["tables_touched"] == ["raw_admission_evidence", "calibrated_admission_fact"]
    assert run1["pilot_schools_count"] == 27
    assert run1["district_school_counts"] == {"碑林区": 15, "莲湖区": 12}
    assert run1["before"] == {
        "raw_evidence_rows": 0,
        "calibrated_fact_rows": 0,
        "active_calibrated_fact_rows": 0,
    }
    assert run1["after"] == {
        "raw_evidence_rows": 263,
        "calibrated_fact_rows": 41,
        "active_calibrated_fact_rows": 41,
    }
    assert run1["delta"] == {
        "raw_evidence_rows": 263,
        "calibrated_fact_rows": 41,
        "active_calibrated_fact_rows": 41,
    }
    outlier_pairs = {(item["school_code"], item["score"]) for item in run1["excluded_outliers"]}
    assert ("010102", 604.0) in outlier_pairs
    assert ("010313", 592.0) in outlier_pairs

    ids_after_run1 = _fact_ids()
    counts_after_run1 = _table_row_counts()
    assert counts_after_run1["raw_admission_evidence"] == 263
    assert counts_after_run1["calibrated_admission_fact"] == 41
    for tbl in protected_tables:
        assert counts_after_run1[tbl] == 0

    # 3. Second apply run is strictly idempotent (zero duplicates, zero delta, identical IDs).
    run2_proc = subprocess.run(
        [sys.executable, str(SEED_SCRIPT), "--database-url", db_url],
        capture_output=True,
        text=True,
        check=True,
    )
    run2 = json.loads(run2_proc.stdout)
    assert run2["before"] == run1["after"]
    assert run2["after"] == run1["after"]
    assert run2["delta"] == {
        "raw_evidence_rows": 0,
        "calibrated_fact_rows": 0,
        "active_calibrated_fact_rows": 0,
    }
    assert _fact_ids() == ids_after_run1
    counts_after_run2 = _table_row_counts()
    assert counts_after_run2 == counts_after_run1
    for tbl in protected_tables:
        assert counts_after_run2[tbl] == 0

    # 4. Text output mode also works cleanly.
    text_proc = subprocess.run(
        [sys.executable, str(SEED_SCRIPT), "--dry-run", "--format", "text", "--database-url", db_url],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "P1 Pilot Seed Summary (dry_run)" in text_proc.stdout
    assert "西北工业大学附属中学" in text_proc.stdout


def test_evidence_calibration_frontend_strictly_avoids_innerhtml_xss():
    """Guardrail test: evidence-calibration.js must never use innerHTML/outerHTML/insertAdjacentHTML."""
    js_source = EVIDENCE_CALIBRATION_JS.read_text(encoding="utf-8")
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert forbidden not in js_source, f"Forbidden DOM sink {forbidden} found in evidence-calibration.js"
    # Verify safeHttpUrl restricts links strictly to http/https schemes.
    assert "safeHttpUrl" in js_source
    assert "/^https?:\\/\\//i" in js_source


def test_ops_evidence_calibration_grades_superseded_and_readonly_method_guards(monkeypatch, tmp_path: Path):
    """Verify admin-only RBAC (B2), A/B/C/D & frozen_anomaly display/sort rules, superseded exclusion, and 405 on writes."""
    isolated_db = tmp_path / "grades_guard.db"
    db_url = f"sqlite+aiosqlite:///{isolated_db}"
    asyncio.run(_create_all_tables(db_url))

    async def _seed_grade_cases() -> dict[str, str]:
        eng = create_async_engine(db_url)
        factory = async_sessionmaker(eng, expire_on_commit=False, class_=AsyncSession)
        ids: dict[str, str] = {}
        try:
            async with factory() as session:
                rows = [
                    CalibratedAdmissionFact(
                        fact_version="v1",
                        engine_version="evidence_calibration_v1",
                        effective_status="active",
                        city="西安",
                        admission_unit="西安城六区",
                        district="碑林区",
                        school_name="官方校A",
                        school_code="990001",
                        campus="本部",
                        reference_year=2026,
                        batch="第一批次",
                        admission_type="统招",
                        metric_type="cutoff_score",
                        point_estimate=610.0,
                        interval_low=610.0,
                        interval_high=610.0,
                        score_full_mark=640.0,
                        highest_evidence_tier="L1",
                        raw_post_count=1,
                        effective_independent_samples=5.0,
                        independent_platform_count=1,
                        independent_cluster_count=1,
                        confidence_grade="A_official",
                        confidence_score=0.98,
                        can_enter_prediction_model=True,
                        can_serve_as_safety_anchor=True,
                        conflict_status="consistent",
                    ),
                    CalibratedAdmissionFact(
                        fact_version="v1",
                        engine_version="evidence_calibration_v1",
                        effective_status="active",
                        city="西安",
                        admission_unit="西安城六区",
                        district="莲湖区",
                        school_name="多源校B",
                        school_code="990002",
                        campus="本部",
                        reference_year=2026,
                        batch="第一批次",
                        admission_type="统招",
                        metric_type="cutoff_score",
                        point_estimate=588.5,
                        interval_low=587.0,
                        interval_high=590.0,
                        score_full_mark=640.0,
                        highest_evidence_tier="L2",
                        raw_post_count=6,
                        effective_independent_samples=4.2,
                        independent_platform_count=3,
                        independent_cluster_count=5,
                        confidence_grade="B_high",
                        confidence_score=0.86,
                        can_enter_prediction_model=True,
                        can_serve_as_safety_anchor=True,
                        conflict_status="consistent",
                    ),
                    CalibratedAdmissionFact(
                        fact_version="v0_old",
                        engine_version="evidence_calibration_v1",
                        effective_status="superseded",
                        city="西安",
                        admission_unit="西安城六区",
                        district="碑林区",
                        school_name="官方校A",
                        school_code="990001",
                        campus="本部",
                        reference_year=2026,
                        batch="第一批次",
                        admission_type="统招",
                        metric_type="cutoff_score",
                        point_estimate=600.0,
                        interval_low=600.0,
                        interval_high=600.0,
                        score_full_mark=640.0,
                        highest_evidence_tier="L3",
                        confidence_grade="C_medium",
                        can_enter_prediction_model=True,
                        can_serve_as_safety_anchor=False,
                        conflict_status="minor_spread",
                    ),
                    CalibratedAdmissionFact(
                        fact_version="v1",
                        engine_version="evidence_calibration_v1",
                        effective_status="frozen_anomaly",
                        city="西安",
                        admission_unit="西安城六区",
                        district="莲湖区",
                        school_name="异常冻结校",
                        school_code="990003",
                        campus="本部",
                        reference_year=2026,
                        batch="第二批次",
                        admission_type="统招",
                        metric_type="cutoff_score",
                        point_estimate=550.0,
                        interval_low=540.0,
                        interval_high=560.0,
                        score_full_mark=640.0,
                        highest_evidence_tier="L3",
                        confidence_grade="A_official",
                        can_enter_prediction_model=False,
                        can_serve_as_safety_anchor=False,
                        conflict_status="frozen_anomaly",
                    ),
                ]
                session.add_all(rows)
                await session.commit()
                for r in rows:
                    ids[r.school_name + ":" + r.effective_status] = r.id
        finally:
            await eng.dispose()
        return ids

    seeded_ids = asyncio.run(_seed_grade_cases())

    monkeypatch.setenv("NEXT_PATH_ADMIN_DATA_DIR", str(tmp_path / "admin-data"))
    monkeypatch.setenv("NEXT_PATH_ADMIN_USERNAME", "ops-admin")
    monkeypatch.setenv("NEXT_PATH_ADMIN_PASSWORD", "ops-secret-password-1")
    monkeypatch.setenv("NEXT_PATH_ADMIN_SESSION_SECRET", "ops-session-secret-qa2")
    monkeypatch.setenv("DATA_ADMIN_KEY", "qa-data-admin-key-2")
    monkeypatch.setenv("NEXT_PATH_API_BASE", "http://testbackend/api/v1/data")
    monkeypatch.setattr(settings, "data_admin_key", "qa-data-admin-key-2")

    admin_module = _load_admin_portal_module("qa_admin_portal_ec_grades")
    _patch_admin_proxy_to_backend_asgi(monkeypatch, admin_module)

    engine, session_override = _make_session_override(db_url)
    backend_app.dependency_overrides[get_session] = session_override
    try:
        with TestClient(admin_module.app, base_url="https://testserver") as client:
            # Create non-admin operator accounts (viewer, collector, reviewer) and a disabled account.
            with admin_module.connection() as db:
                for uname, role, active in (
                    ("qa-viewer", "viewer", 1),
                    ("qa-collector", "collector", 1),
                    ("qa-reviewer", "reviewer", 1),
                    ("qa-disabled", "viewer", 0),
                ):
                    db.execute(
                        "INSERT INTO admin_users (username, password_hash, role, is_active, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (uname, admin_module.password_hash(f"{uname}-pass-1"), role, active, 1, 1),
                    )

            assert (
                client.post(
                    "/api/auth/login", json={"username": "qa-disabled", "password": "qa-disabled-pass-1"}
                ).status_code
                == 401
            )

            # B2: Non-admin roles MUST receive 403 on BOTH dedicated routes AND generic /api/data proxy,
            # and path-normalization / dot-segment / encoded-traversal bypasses MUST be rejected (400/403).
            fact_id_a = seeded_ids["官方校A:active"]
            for uname in ("qa-viewer", "qa-collector", "qa-reviewer"):
                assert (
                    client.post(
                        "/api/auth/login", json={"username": uname, "password": f"{uname}-pass-1"}
                    ).status_code
                    == 200
                )
                assert client.get("/api/evidence-calibration/overview").status_code == 403
                assert client.get(f"/api/evidence-calibration/facts/{fact_id_a}").status_code == 403
                assert client.get("/api/data/ops/evidence-calibration/overview").status_code == 403
                assert client.get(f"/api/data/ops/evidence-calibration/facts/{fact_id_a}").status_code == 403

                for bypass_url in (
                    "/api/data//ops/evidence-calibration/overview",
                    "/api/data/ops//evidence-calibration/overview",
                    "/api/data/ops/%2e%2e/ops/evidence-calibration/overview",
                    f"/api/data/ops/%2e%2e/ops/evidence-calibration/facts/{fact_id_a}",
                    "/api/data/ops/%252e%252e/ops/evidence-calibration/overview",
                    "/api/data/ops/%2e/evidence-calibration/overview",
                    "/api/data/ops/evidence-calibration%2Foverview",
                    "/api/data/ops%5cevidence-calibration/overview",
                    "/api/analysis/foo/%2e%2e/family-outcomes",
                ):
                    resp = client.get(bypass_url)
                    assert resp.status_code in (400, 403), f"{uname} bypass not blocked for {bypass_url}: {resp.status_code}"

            # Also verify raw ASGI literal `.` / `..` / backslash paths (as delivered by uvicorn after decoding)
            # are strictly rejected with 400/403 even with a valid viewer session cookie.
            viewer_cookie = f"{admin_module.SESSION_COOKIE}={admin_module.issue_session('qa-viewer')}".encode("ascii")

            async def _raw_asgi_get(scope_path: str, raw_path: bytes | None = None) -> int:
                status_holder = {"code": 0}
                scope = {
                    "type": "http",
                    "asgi": {"version": "3.0"},
                    "http_version": "1.1",
                    "method": "GET",
                    "scheme": "https",
                    "path": scope_path,
                    "raw_path": raw_path if raw_path is not None else scope_path.encode("latin-1"),
                    "query_string": b"",
                    "headers": [(b"host", b"testserver"), (b"cookie", viewer_cookie)],
                    "client": ("127.0.0.1", 12345),
                    "server": ("testserver", 443),
                }

                async def _receive():
                    return {"type": "http.request", "body": b"", "more_body": False}

                async def _send(message):
                    if message["type"] == "http.response.start":
                        status_holder["code"] = message["status"]

                await admin_module.app(scope, _receive, _send)
                return status_holder["code"]

            for literal_path in (
                "/api/data/ops/../ops/evidence-calibration/overview",
                "/api/data/ops/foo/../evidence-calibration/overview",
                "/api/data/ops/./evidence-calibration/overview",
                "/api/data/ops/model-service/../evidence-calibration/overview",
                f"/api/data/ops/foo/../evidence-calibration/facts/{fact_id_a}",
                "/api/data/ops\\evidence-calibration/overview",
                "/api/analysis/foo/../family-outcomes",
            ):
                code = asyncio.run(_raw_asgi_get(literal_path))
                assert code in (400, 403), f"Raw ASGI literal bypass not blocked for {literal_path}: {code}"

            # Login as admin -> 200 on read endpoints, 405 on write methods.
            assert (
                client.post(
                    "/api/auth/login", json={"username": "ops-admin", "password": "ops-secret-password-1"}
                ).status_code
                == 200
            )
            assert client.post("/api/evidence-calibration/overview", json={}).status_code == 405

            body = client.get("/api/evidence-calibration/overview").json()
            # Superseded fact MUST be excluded: only 3 non-superseded facts remain.
            assert body["kpis"]["active_calibrated_fact_count"] == 3
            assert body["kpis"]["covered_school_count"] == 3
            assert body["kpis"]["safety_anchor_eligible_count"] == 2
            assert body["kpis"]["safety_anchor_intercepted_count"] == 1
            assert body["kpis"]["confidence_grade_distribution"] == {
                "A_official": 1,
                "B_high": 1,
                "C_medium": 0,
                "D_low_lead": 1,  # frozen_anomaly forced to D_low_lead
            }
            assert body["kpis"]["conflict_status_distribution"]["frozen_anomaly"] == 1

            # N5: frozen_anomaly with raw A_official must sort AFTER B_high within same district (莲湖区).
            lianhu_codes = [row["school_code"] for row in body["items"] if row["district"] == "莲湖区"]
            assert lianhu_codes == ["990002", "990003"]

            by_code = {row["school_code"]: row for row in body["items"]}
            assert by_code["990001"]["display_value_mode"] == "exact"
            assert by_code["990001"]["display_point_estimate"] == pytest.approx(610.0)
            assert by_code["990001"]["safety_anchor_eligible"] is True

            assert by_code["990002"]["display_value_mode"] == "narrow_interval"
            assert by_code["990002"]["display_point_estimate"] is None
            assert by_code["990002"]["safety_anchor_eligible"] is True

            assert by_code["990003"]["confidence_grade"] == "D_low_lead"
            assert by_code["990003"]["display_value_mode"] == "hidden_unverified"
            assert by_code["990003"]["display_score_text"] is None
            assert by_code["990003"]["ranking_excluded"] is True
            assert by_code["990003"]["safety_anchor_eligible"] is False
    finally:
        backend_app.dependency_overrides.pop(get_session, None)
        asyncio.run(engine.dispose())


def test_seed_p1_pilot_cloud_backend_only_layout_with_repo_root(tmp_path: Path):
    """B1: Simulate cloud `/opt/nextpath-api` backend-only layout with separate read-only `--repo-root`."""
    from app.services.evidence_calibration.pilot_loader import (
        OPTIONAL_PILOT_EVIDENCE_FILES,
        REQUIRED_PILOT_EVIDENCE_FILES,
    )

    # 1. Create a cloud backend-only directory containing ONLY `app/` and `scripts/seed_p1_pilot_to_db.py`.
    cloud_app_dir = tmp_path / "opt-nextpath-api"
    shutil.copytree(
        REPO_ROOT / "backend" / "app",
        cloud_app_dir / "app",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    (cloud_app_dir / "scripts").mkdir(parents=True)
    cloud_script = cloud_app_dir / "scripts" / "seed_p1_pilot_to_db.py"
    shutil.copy2(SEED_SCRIPT, cloud_script)

    cloud_db = tmp_path / "cloud_var" / "nextpath.db"
    cloud_db_url = f"sqlite+aiosqlite:///{cloud_db}"

    # Clean env with NO PYTHONPATH pointing to the repo checkout.
    clean_env = {"PATH": str(Path(sys.executable).parent)}

    # 2. `--list-evidence-files` works in backend-only layout without ModuleNotFoundError.
    list_proc = subprocess.run(
        [sys.executable, str(cloud_script), "--list-evidence-files"],
        cwd=str(cloud_app_dir),
        env=clean_env,
        capture_output=True,
        text=True,
        check=True,
    )
    manifest = json.loads(list_proc.stdout)
    assert len(manifest["required_files"]) == 10

    # 3. Running without `--repo-root` in backend-only layout fails cleanly with exit 2 and Chinese guidance.
    missing_proc = subprocess.run(
        [sys.executable, str(cloud_script), "--dry-run", "--database-url", cloud_db_url],
        cwd=str(cloud_app_dir),
        env=clean_env,
        capture_output=True,
        text=True,
    )
    assert missing_proc.returncode == 2
    assert "ModuleNotFoundError" not in missing_proc.stderr
    assert "Traceback" not in missing_proc.stderr
    assert "--repo-root" in missing_proc.stderr
    assert "2025-curve-rows.json" in missing_proc.stderr
    assert not cloud_db.exists()

    # 4. Sync ONLY the read-only `docs/...` evidence files into a separate directory (NO `backend/` dir inside!).
    evidence_dir = tmp_path / "pilot-evidence-readonly"
    for rel in (*REQUIRED_PILOT_EVIDENCE_FILES, *OPTIONAL_PILOT_EVIDENCE_FILES):
        src = REPO_ROOT / rel
        if src.is_file():
            dst = evidence_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    # 5. `--dry-run --repo-root` succeeds with zero DB creation.
    dry_proc = subprocess.run(
        [
            sys.executable,
            str(cloud_script),
            "--dry-run",
            "--repo-root",
            str(evidence_dir),
            "--database-url",
            cloud_db_url,
        ],
        cwd=str(cloud_app_dir),
        env=clean_env,
        capture_output=True,
        text=True,
        check=True,
    )
    dry_out = json.loads(dry_proc.stdout)
    assert dry_out["projected_seed"] == {"raw_evidence_items": 263, "calibrated_fact_items": 41}
    assert not cloud_db.exists()

    # 6. Real apply with `--evidence-root` succeeds and populates 263 raw / 41 calibrated rows.
    apply_proc = subprocess.run(
        [
            sys.executable,
            str(cloud_script),
            "--evidence-root",
            str(evidence_dir),
            "--database-url",
            cloud_db_url,
        ],
        cwd=str(cloud_app_dir),
        env=clean_env,
        capture_output=True,
        text=True,
        check=True,
    )
    apply_out = json.loads(apply_proc.stdout)
    assert apply_out["after"] == {
        "raw_evidence_rows": 263,
        "calibrated_fact_rows": 41,
        "active_calibrated_fact_rows": 41,
    }
    assert apply_out["excluded_outliers_count"] == 8


def test_seed_p1_pilot_atomic_rollback_and_version_switch_single_active(monkeypatch, tmp_path: Path):
    """N1 & N2: Verify atomic SQLite rollback on mid-run failure and single-active semantics on version switch."""
    seed_mod = _load_seed_module()

    # ---- N1: Inject exception on 2nd calibrate_scope call -> full rollback (0 raw, 0 facts) ----
    rollback_db = tmp_path / "atomic_rollback.db"
    rollback_url = f"sqlite+aiosqlite:///{rollback_db}"
    asyncio.run(_create_all_tables(rollback_url))

    orig_calibrate = seed_mod.EvidenceCalibrationService.calibrate_scope
    call_counter = {"n": 0}

    async def _failing_calibrate(self, *args, **kwargs):
        call_counter["n"] += 1
        if call_counter["n"] == 2:
            raise RuntimeError("injected mid-run calibration error")
        return await orig_calibrate(self, *args, **kwargs)

    monkeypatch.setattr(seed_mod.EvidenceCalibrationService, "calibrate_scope", _failing_calibrate)
    with pytest.raises(RuntimeError, match="injected mid-run calibration error"):
        asyncio.run(seed_mod.run_seed_pilot_to_db(database_url=rollback_url, dry_run=False))

    with sqlite3.connect(rollback_db) as conn:
        raw_after_fail = conn.execute("SELECT COUNT(*) FROM raw_admission_evidence").fetchone()[0]
        fact_after_fail = conn.execute("SELECT COUNT(*) FROM calibrated_admission_fact").fetchone()[0]
    assert raw_after_fail == 0, f"Expected atomic rollback of raw_admission_evidence, got {raw_after_fail}"
    assert fact_after_fail == 0, f"Expected atomic rollback of calibrated_admission_fact, got {fact_after_fail}"

    # Restore original method for N2 check.
    monkeypatch.setattr(seed_mod.EvidenceCalibrationService, "calibrate_scope", orig_calibrate)

    # ---- N2: Switch --fact-version from v1 to v2 -> previous v1 superseded, strictly 41 active facts ----
    version_db = tmp_path / "version_switch.db"
    version_url = f"sqlite+aiosqlite:///{version_db}"
    asyncio.run(_create_all_tables(version_url))

    v1 = asyncio.run(
        seed_mod.run_seed_pilot_to_db(database_url=version_url, dry_run=False, fact_version="pilot_2026_v1")
    )
    assert v1["after"] == {
        "raw_evidence_rows": 263,
        "calibrated_fact_rows": 41,
        "active_calibrated_fact_rows": 41,
    }

    v2 = asyncio.run(
        seed_mod.run_seed_pilot_to_db(database_url=version_url, dry_run=False, fact_version="pilot_2026_v2")
    )
    assert v2["after"] == {
        "raw_evidence_rows": 263,
        "calibrated_fact_rows": 82,
        "active_calibrated_fact_rows": 41,
    }
    with sqlite3.connect(version_db) as conn:
        v1_statuses = {
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT effective_status FROM calibrated_admission_fact WHERE fact_version = 'pilot_2026_v1'"
            ).fetchall()
        }
        v2_active = conn.execute(
            "SELECT COUNT(*) FROM calibrated_admission_fact "
            "WHERE fact_version = 'pilot_2026_v2' AND effective_status != 'superseded'"
        ).fetchone()[0]
    assert v1_statuses == {"superseded"}
    assert v2_active == 41

