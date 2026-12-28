"""Isolated end-to-end tests for P2-2 citywide 116-school ingestion and /ops/ Data Gap Radar."""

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
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import get_session
from app.domain.models import Base
from app.main import app as backend_app
from app.services.evidence_calibration.citywide_loader import (
    load_citywide_dataset_bundle,
    load_citywide_school_specs,
)
from app.services.evidence_calibration.pilot_loader import (
    OPTIONAL_PILOT_EVIDENCE_FILES,
    REQUIRED_PILOT_EVIDENCE_FILES,
    load_pilot_dataset_bundle,
)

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
    spec = importlib.util.spec_from_file_location("seed_p2_citywide_qa", SEED_SCRIPT)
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
    real_async_client = httpx.AsyncClient

    def _asgi_client(*args, **kwargs):
        kwargs.pop("transport", None)
        return real_async_client(
            *args,
            transport=httpx.ASGITransport(app=backend_app),
            **kwargs,
        )

    monkeypatch.setattr(admin_module.httpx, "AsyncClient", _asgi_client)


def test_citywide_116_loader_identity_aliases_and_pilot27_backward_compatibility():
    """Verify 116 canonical schools, collision-free 010617 resolution, and 100% pilot27 ID compatibility."""
    specs = load_citywide_school_specs(REPO_ROOT)
    assert len(specs) == 116
    assert len({s.school_id for s in specs}) == 116

    # Verify shared school_code `010617` keeps two completely distinct school_id / id_key / campus entries.
    shared_010617 = [s for s in specs if s.school_code == "010617"]
    assert len(shared_010617) == 2
    assert {s.school_name for s in shared_010617} == {"铁一中陆港高级中学", "西咸新区铁一中金湾中学"}
    assert {s.campus for s in shared_010617} == {"陆港", "金湾"}
    assert len({s.school_id for s in shared_010617}) == 2
    assert len({s.id_key for s in shared_010617}) == 2

    # Verify cross-district official plan_district preservation for 西安高级中学.
    xigao = next(s for s in specs if s.school_code == "010530")
    assert xigao.district == "莲湖区"
    assert xigao.plan_district == "未央区"

    cw_bundle = load_citywide_dataset_bundle(REPO_ROOT)
    pilot_bundle = load_pilot_dataset_bundle(REPO_ROOT)

    # All raw evidence IDs must be unique across all 116 schools.
    cw_all = cw_bundle.all_raw_evidence
    assert len(cw_all) == len({item.id for item in cw_all})
    assert len(cw_all) >= 900

    # Every single pilot27 evidence ID must exist identically in the citywide bundle.
    pilot_ids = {item.id for item in pilot_bundle.all_raw_evidence}
    cw_ids = {item.id for item in cw_all}
    assert pilot_ids.issubset(cw_ids)

    # Verify ambiguous `010617` resolves strictly by name/campus and never collides.
    lugang = cw_bundle.resolver.resolve("铁一中陆港高级中学")
    jinwan = cw_bundle.resolver.resolve("西咸新区铁一中金湾中学")
    assert lugang is not None and jinwan is not None
    assert lugang.school_id != jinwan.school_id
    assert cw_bundle.resolver.resolve(None, school_code="010617") is None
    assert cw_bundle.resolver.resolve(None, school_code="010617", campus="陆港").school_id == lugang.school_id
    assert cw_bundle.resolver.resolve(None, school_code="010617", campus="金湾").school_id == jinwan.school_id

    # Verify non-116 schools (e.g. new 陆港学校) are NOT mistakenly merged into 陕西师范大学陆港高级中学.
    assert cw_bundle.resolver.resolve("西安市浐灞国际港陕西师范大学陆港学校(普高)") is None
    assert cw_bundle.resolver.resolve("西安市浐灞国际港陕西师范大学陆港中学(普高)").school_code == "010624"

    # Verify 2025 handbook `补录<count>` vacancy counts (e.g. 237/252/349) are NEVER ingested as 820-scale cutoffs.
    for ev in cw_bundle.historical_cutoff_evidence:
        if ev.reference_year == 2025 and ev.numeric_min is not None:
            assert ev.numeric_min >= 450.0, f"Unexpected non-score 2025 value {ev.numeric_min} for {ev.school_name}"


def test_seed_all116_dry_run_idempotency_upgrade_and_table_isolation(tmp_path: Path):
    """Verify --scope all116 dry-run, double-run idempotency, pilot27->all116 upgrade, and table isolation."""
    db_file = tmp_path / "citywide_116.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    asyncio.run(_create_all_tables(db_url))

    protected_tables = (
        "data_facts",
        "data_releases",
        "student_profiles",
        "exams",
        "student_reports",
    )

    def _counts() -> dict[str, int]:
        with sqlite3.connect(db_file) as conn:
            return {
                tbl: int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
                for tbl in (*protected_tables, "raw_admission_evidence", "calibrated_admission_fact")
            }

    def _active_fact_ids() -> list[str]:
        with sqlite3.connect(db_file) as conn:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT id FROM calibrated_admission_fact WHERE effective_status != 'superseded' ORDER BY id"
                ).fetchall()
            ]

    # 1. Dry-run performs ZERO writes.
    dry_proc = subprocess.run(
        [sys.executable, str(SEED_SCRIPT), "--scope", "all116", "--dry-run", "--database-url", db_url],
        capture_output=True,
        text=True,
        check=True,
    )
    dry_out = json.loads(dry_proc.stdout)
    assert dry_out["mode"] == "dry_run"
    assert dry_out["scope"] == "all116"
    assert dry_out["target_schools_count"] == 116
    assert dry_out["tables_touched"] == []
    assert dry_out["projected_seed"]["raw_evidence_items"] == 956
    assert dry_out["projected_seed"]["calibrated_fact_items"] == 145
    assert all(v == 0 for v in _counts().values())

    # 2. First apply run seeds all 116 schools (956 raw rows, 145 calibrated facts).
    run1_proc = subprocess.run(
        [sys.executable, str(SEED_SCRIPT), "--scope", "all116", "--database-url", db_url],
        capture_output=True,
        text=True,
        check=True,
    )
    run1 = json.loads(run1_proc.stdout)
    assert run1["mode"] == "apply"
    assert run1["scope"] == "all116"
    assert run1["fact_version"] == "citywide_2026_v1"
    assert run1["target_schools_count"] == 116
    assert run1["tables_touched"] == ["raw_admission_evidence", "calibrated_admission_fact"]
    assert run1["after"] == {
        "raw_evidence_rows": 956,
        "calibrated_fact_rows": 145,
        "active_calibrated_fact_rows": 145,
    }
    assert run1["general_grade_distribution"] == {
        "A_official": 0,
        "B_high": 54,
        "C_medium": 46,
        "D_low_lead": 16,
    }
    assert run1["excluded_outliers_count"] == 19
    counts_run1 = _counts()
    for tbl in protected_tables:
        assert counts_run1[tbl] == 0

    ids_run1 = _active_fact_ids()
    assert len(ids_run1) == 145

    # 3. Second consecutive run via `--all-schools` is strictly idempotent (zero delta, identical IDs).
    run2_proc = subprocess.run(
        [sys.executable, str(SEED_SCRIPT), "--all-schools", "--database-url", db_url],
        capture_output=True,
        text=True,
        check=True,
    )
    run2 = json.loads(run2_proc.stdout)
    assert run2["scope"] == "all116"
    assert run2["before"] == run1["after"]
    assert run2["after"] == run1["after"]
    assert run2["delta"] == {
        "raw_evidence_rows": 0,
        "calibrated_fact_rows": 0,
        "active_calibrated_fact_rows": 0,
    }
    assert _active_fact_ids() == ids_run1
    assert _counts() == counts_run1

    # 4. Text output mode works cleanly for all116.
    text_proc = subprocess.run(
        [sys.executable, str(SEED_SCRIPT), "--scope", "all116", "--dry-run", "--format", "text", "--database-url", db_url],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "P2 Citywide 116-School Seed Summary (dry_run)" in text_proc.stdout
    assert "116-School 统招 Grades" in text_proc.stdout

    # 5. Seamless upgrade path: pilot27 -> all116 supersedes pilot_2026_v1 cleanly with zero raw duplication.
    upgrade_db = tmp_path / "upgrade_pilot_to_116.db"
    upgrade_url = f"sqlite+aiosqlite:///{upgrade_db}"
    asyncio.run(_create_all_tables(upgrade_url))
    subprocess.run(
        [sys.executable, str(SEED_SCRIPT), "--scope", "pilot27", "--database-url", upgrade_url],
        capture_output=True,
        text=True,
        check=True,
    )
    up_proc = subprocess.run(
        [sys.executable, str(SEED_SCRIPT), "--scope", "all116", "--database-url", upgrade_url],
        capture_output=True,
        text=True,
        check=True,
    )
    up_out = json.loads(up_proc.stdout)
    assert up_out["after"]["raw_evidence_rows"] == 956
    assert up_out["after"]["active_calibrated_fact_rows"] == 145


def test_seed_all116_cloud_backend_only_layout_and_atomic_rollback(monkeypatch, tmp_path: Path):
    """Verify all116 works in cloud backend-only layout with --repo-root and rolls back atomically on error."""
    cloud_app_dir = tmp_path / "opt-nextpath-api"
    shutil.copytree(
        REPO_ROOT / "backend" / "app",
        cloud_app_dir / "app",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    (cloud_app_dir / "scripts").mkdir(parents=True)
    cloud_script = cloud_app_dir / "scripts" / "seed_p1_pilot_to_db.py"
    shutil.copy2(SEED_SCRIPT, cloud_script)

    evidence_dir = tmp_path / "readonly-evidence"
    for rel in (*REQUIRED_PILOT_EVIDENCE_FILES, *OPTIONAL_PILOT_EVIDENCE_FILES):
        src = REPO_ROOT / rel
        if src.is_file():
            dst = evidence_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    cloud_db = tmp_path / "cloud.db"
    cloud_db_url = f"sqlite+aiosqlite:///{cloud_db}"
    clean_env = {"PATH": str(Path(sys.executable).parent)}

    proc = subprocess.run(
        [
            sys.executable,
            str(cloud_script),
            "--scope",
            "all116",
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
    out = json.loads(proc.stdout)
    assert out["after"] == {
        "raw_evidence_rows": 956,
        "calibrated_fact_rows": 145,
        "active_calibrated_fact_rows": 145,
    }

    # Atomic rollback on mid-run exception in all116 mode.
    seed_mod = _load_seed_module()
    rb_db = tmp_path / "rollback_116.db"
    rb_url = f"sqlite+aiosqlite:///{rb_db}"
    asyncio.run(_create_all_tables(rb_url))

    orig_cal = seed_mod.EvidenceCalibrationService.calibrate_scope
    calls = {"n": 0}

    async def _boom(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 5:
            raise RuntimeError("injected citywide calibration failure")
        return await orig_cal(self, *args, **kwargs)

    monkeypatch.setattr(seed_mod.EvidenceCalibrationService, "calibrate_scope", _boom)
    with pytest.raises(RuntimeError, match="injected citywide calibration failure"):
        asyncio.run(seed_mod.run_seed_pilot_to_db(database_url=rb_url, dry_run=False, scope="all116"))

    with sqlite3.connect(rb_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM raw_admission_evidence").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM calibrated_admission_fact").fetchone()[0] == 0


def test_ops_gap_radar_auth_rbac_traversal_and_citywide_116_analytics(monkeypatch, tmp_path: Path):
    """Verify /ops/ Gap Radar admin-only RBAC, path traversal defense, and 116-school analytics."""
    isolated_db = tmp_path / "gap_radar_116.db"
    db_url = f"sqlite+aiosqlite:///{isolated_db}"
    asyncio.run(_create_all_tables(db_url))

    monkeypatch.setenv("NEXT_PATH_ADMIN_DATA_DIR", str(tmp_path / "admin-data"))
    monkeypatch.setenv("NEXT_PATH_ADMIN_USERNAME", "ops-admin")
    monkeypatch.setenv("NEXT_PATH_ADMIN_PASSWORD", "ops-secret-password-1")
    monkeypatch.setenv("NEXT_PATH_ADMIN_SESSION_SECRET", "ops-session-secret-p2")
    monkeypatch.setenv("DATA_ADMIN_KEY", "p2-data-admin-key")
    monkeypatch.setenv("NEXT_PATH_API_BASE", "http://testbackend/api/v1/data")
    monkeypatch.setattr(settings, "data_admin_key", "p2-data-admin-key")

    admin_module = _load_admin_portal_module("qa_admin_portal_p2_gap_radar")
    _patch_admin_proxy_to_backend_asgi(monkeypatch, admin_module)

    engine, session_override = _make_session_override(db_url)
    backend_app.dependency_overrides[get_session] = session_override
    try:
        # 1. Direct backend API without X-Data-Admin-Key -> 403.
        with TestClient(backend_app) as backend_client:
            assert backend_client.get("/api/v1/data/ops/evidence-calibration/gap-radar").status_code == 403

        with TestClient(admin_module.app, base_url="https://testserver") as client:
            # 2. Unauthenticated -> 401.
            assert client.get("/api/evidence-calibration/gap-radar").status_code == 401
            assert client.get("/api/data/ops/evidence-calibration/gap-radar").status_code == 401

            # Create non-admin accounts and verify strict 403 + traversal defense (400/403).
            with admin_module.connection() as db:
                for uname, role in (("p2-viewer", "viewer"), ("p2-collector", "collector"), ("p2-analyst", "analyst")):
                    db.execute(
                        "INSERT INTO admin_users (username, password_hash, role, is_active, created_at, updated_at) "
                        "VALUES (?, ?, ?, 1, 1, 1)",
                        (uname, admin_module.password_hash(f"{uname}-pass-1"), role),
                    )

            for uname in ("p2-viewer", "p2-collector", "p2-analyst"):
                assert (
                    client.post(
                        "/api/auth/login", json={"username": uname, "password": f"{uname}-pass-1"}
                    ).status_code
                    == 200
                )
                assert client.get("/api/evidence-calibration/gap-radar").status_code == 403
                assert client.get("/api/data/ops/evidence-calibration/gap-radar").status_code == 403
                for bypass in (
                    "/api/data/ops/%2e%2e/ops/evidence-calibration/gap-radar",
                    "/api/data/ops/%252e%252e/ops/evidence-calibration/gap-radar",
                    "/api/data/ops//evidence-calibration/gap-radar",
                    "/api/data/ops/evidence-calibration%2Fgap-radar",
                ):
                    resp = client.get(bypass)
                    assert resp.status_code in (400, 403), f"{uname} bypass not blocked for {bypass}: {resp.status_code}"

            # Raw ASGI literal dot-segment traversal check.
            viewer_cookie = f"{admin_module.SESSION_COOKIE}={admin_module.issue_session('p2-viewer')}".encode("ascii")

            async def _raw_asgi_get(scope_path: str) -> int:
                holder = {"code": 0}
                scope = {
                    "type": "http",
                    "asgi": {"version": "3.0"},
                    "http_version": "1.1",
                    "method": "GET",
                    "scheme": "https",
                    "path": scope_path,
                    "raw_path": scope_path.encode("latin-1"),
                    "query_string": b"",
                    "headers": [(b"host", b"testserver"), (b"cookie", viewer_cookie)],
                    "client": ("127.0.0.1", 12345),
                    "server": ("testserver", 443),
                }

                async def _receive():
                    return {"type": "http.request", "body": b"", "more_body": False}

                async def _send(msg):
                    if msg["type"] == "http.response.start":
                        holder["code"] = msg["status"]

                await admin_module.app(scope, _receive, _send)
                return holder["code"]

            for literal in (
                "/api/data/ops/../ops/evidence-calibration/gap-radar",
                "/api/data/ops/./evidence-calibration/gap-radar",
            ):
                assert asyncio.run(_raw_asgi_get(literal)) in (400, 403)

            # 3. Login as admin -> empty state returns 200 with zeroed stats, POST -> 405.
            assert (
                client.post(
                    "/api/auth/login", json={"username": "ops-admin", "password": "ops-secret-password-1"}
                ).status_code
                == 200
            )
            assert client.post("/api/evidence-calibration/gap-radar", json={}).status_code == 405

            empty_resp = client.get("/api/evidence-calibration/gap-radar")
            assert empty_resp.status_code == 200
            assert empty_resp.headers["cache-control"] == "private, no-store"
            empty_data = empty_resp.json()
            assert empty_data["summary"]["total_schools"] == 0
            assert empty_data["districts"] == []
            assert empty_data["items"] == []

            # 4. Seed all 116 Xi'an schools into isolated DB.
            seed_mod = _load_seed_module()
            seed_out = asyncio.run(
                seed_mod.run_seed_pilot_to_db(database_url=db_url, dry_run=False, scope="all116")
            )
            assert seed_out["after"]["raw_evidence_rows"] == 956
            assert seed_out["after"]["active_calibrated_fact_rows"] == 145

            # 5. Overview counts all 116 schools distinctly (including both 010617 campuses!).
            ov_resp = client.get("/api/evidence-calibration/overview")
            assert ov_resp.status_code == 200
            ov = ov_resp.json()
            assert ov["kpis"]["covered_school_count"] == 116
            assert ov["kpis"]["raw_covered_school_count"] == 116
            assert ov["kpis"]["raw_evidence_total"] == 956
            assert ov["kpis"]["active_calibrated_fact_count"] == 145
            assert ov["kpis"]["outlier_evidence_total"] == 19
            assert len(ov["filters"]["districts"]) == 13

            # 6. Full Gap Radar check across all 116 schools.
            radar_resp = client.get("/api/evidence-calibration/gap-radar")
            assert radar_resp.status_code == 200
            assert radar_resp.headers["cache-control"] == "private, no-store"
            radar = radar_resp.json()

            summary = radar["summary"]
            assert summary["citywide_roster_total"] == 116
            assert summary["total_schools"] == 116
            assert summary["calibrated_schools"] == 116
            assert summary["no_2026_evidence_count"] == 3
            assert summary["single_source_count"] == 10
            assert summary["below_b_count"] == 62
            assert summary["healthy_school_count"] == 47  # 54 B_high minus 7 B_high schools with excluded outliers
            assert summary["severe_conflict_count"] == 8  # 5 bimodal_split + 3 frozen_anomaly
            assert summary["outlier_evidence_total"] == 19
            assert summary["priority_distribution"]["P0"] == 6  # 3 zero-2026 + 3 frozen_anomaly

            districts = radar["districts"]
            assert len(districts) == 13
            assert sum(d["total_schools"] for d in districts) == 116
            assert sum(d["calibrated_schools"] for d in districts) == 116

            items = radar["items"]
            assert radar["total"] == 116
            assert len(items) == 116

            # Top items MUST be P0 (zero-2026 & frozen_anomaly), sorted by priority_score descending.
            scores = [it["priority_score"] for it in items]
            assert scores == sorted(scores, reverse=True)
            top6_names = {it["school_name"] for it in items[:6]}
            assert {
                "西安市第八十九中学分校",
                "西安思源中学",
                "西咸新区黄冈泾河中学",
                "西安市东城第一中学",
                "高新一中陆港中学",
                "西安市第五十五中学",
            } == top6_names
            for it in items[:6]:
                assert it["priority_level"] == "P0"
                assert it["recommended_action_summary"]

            # Verify filter by gap_type=no_2026_evidence.
            zero_resp = client.get(
                "/api/evidence-calibration/gap-radar", params={"gap_type": "no_2026_evidence"}
            ).json()
            assert zero_resp["total"] == 3
            assert {it["school_code"] for it in zero_resp["items"]} == {"010219", "010133", "011408"}
            for it in zero_resp["items"]:
                assert it["l2_needed_for_b_high"] == 5
                assert it["platforms_needed_for_b_high"] == 2

            # Verify filter by district=西咸新区 & gap_type=single_source.
            xixian_single = client.get(
                "/api/evidence-calibration/gap-radar",
                params={"district": "西咸新区", "gap_type": "single_source"},
            ).json()
            assert xixian_single["total"] >= 5
            assert all(it["district"] == "西咸新区" for it in xixian_single["items"])
            assert any(it["school_name"] == "西咸新区铁一中金湾中学" for it in xixian_single["items"])

            # Verify filter by gap_type=conflict_or_outlier includes both severe conflicts and outlier schools.
            conflict_only = client.get(
                "/api/evidence-calibration/gap-radar", params={"gap_type": "conflict_or_outlier"}
            ).json()
            assert conflict_only["total"] >= 20
            assert all("conflict_or_outlier" in it["gap_types"] for it in conflict_only["items"])

            # Verify `010617` 陆港 fact drilldown does NOT mix in `010617` 金湾 as a related fact.
            lugang_item = next(it for it in items if it["school_name"] == "铁一中陆港高级中学")
            lugang_detail = client.get(f"/api/evidence-calibration/facts/{lugang_item['fact_id']}").json()
            assert lugang_detail["fact"]["campus"] == "陆港"
            assert all(r["id"] != next(it["fact_id"] for it in items if it["school_name"] == "西咸新区铁一中金湾中学") for r in lugang_detail["related_facts"])

            # Verify admission_type=定转统 returns all 29 D2G calibrated scopes.
            d2g_radar = client.get(
                "/api/evidence-calibration/gap-radar", params={"admission_type": "定转统"}
            ).json()
            assert d2g_radar["summary"]["total_schools"] == 29
            assert d2g_radar["total"] == 29

            # Generic /api/data proxy path also works for admin.
            proxy_resp = client.get("/api/data/ops/evidence-calibration/gap-radar")
            assert proxy_resp.status_code == 200
            assert proxy_resp.json()["summary"]["total_schools"] == 116
    finally:
        backend_app.dependency_overrides.pop(get_session, None)
        asyncio.run(engine.dispose())


def test_gap_radar_frontend_xss_and_csv_export_guards():
    """Verify Gap Radar UI hooks, CSV formula-injection protection, and strict zero-innerHTML XSS hygiene."""
    js_source = EVIDENCE_CALIBRATION_JS.read_text(encoding="utf-8")
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert forbidden not in js_source, f"Forbidden DOM sink {forbidden} found in evidence-calibration.js"
    for required_symbol in (
        "evidence-calibration/gap-radar",
        "exportGapRadarCsv",
        "exportGapRadarJson",
        "csvEscapeCell",
        "数据缺口雷达",
        "导出 CSV 缺口清单",
    ):
        assert required_symbol in js_source
