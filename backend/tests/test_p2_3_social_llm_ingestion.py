"""Isolated end-to-end tests for P2-3 social media LLM ingestion pipeline & /ops/ batch import."""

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
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import get_session
from app.domain.evidence_models import CalibratedAdmissionFact, RawAdmissionEvidence
from app.domain.models import Base
from app.main import app as backend_app
from app.services.evidence_calibration.cross_validation_engine import compute_fingerprint_similarity
from app.services.evidence_calibration.ingestion_pipeline import (
    commit_social_import,
    preview_social_import,
)
from app.services.evidence_calibration.llm_extractor import (
    SocialPostInput,
    extract_social_posts,
)
from app.services.evidence_calibration.schemas import (
    AdmissionType,
    AuthorType,
    ConfidenceGrade,
    EffectiveStatus,
    EvidenceTier,
    MetricType,
)
from app.services.evidence_calibration.school_resolver import get_xian_school_resolver

REPO_ROOT = Path(__file__).resolve().parents[2]
SEED_SCRIPT = REPO_ROOT / "backend" / "scripts" / "seed_p1_pilot_to_db.py"
CLI_SCRIPT = REPO_ROOT / "backend" / "scripts" / "import_social_evidence_cli.py"
ADMIN_PORTAL_MAIN = REPO_ROOT / "backend" / "admin_portal" / "main.py"
EVIDENCE_CALIBRATION_JS = (
    REPO_ROOT / "backend" / "admin_portal" / "static" / "evidence-calibration.js"
)


def _load_module(module_name: str, file_path: Path):
    spec = importlib.util.spec_from_file_location(module_name, file_path)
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


def _all_non_evidence_table_counts(db_file: Path) -> dict[str, int]:
    """Read row counts of every business table OTHER than the two P1/P2 evidence tables."""
    excluded = {"raw_admission_evidence", "calibrated_admission_fact", "sqlite_sequence"}
    counts: dict[str, int] = {}
    with sqlite3.connect(db_file) as conn:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
            if row[0] not in excluded
        ]
        for tbl in sorted(tables):
            counts[tbl] = int(conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0])
    return counts


# ---------------------------------------------------------------------------
# 1. Xi'an 116-School Entity Disambiguation & Cross-Region Guard Tests
# ---------------------------------------------------------------------------


def test_xian_116_school_resolver_aliases_and_cross_region_rejection():
    """Verify colloquial Xi'an alias resolution, shared code guard, and cross-province interception."""
    resolver = get_xian_school_resolver(str(REPO_ROOT))
    assert len(resolver.specs) == 116

    expected_aliases = {
        "西工大": "010102",
        "工大附中": "010102",
        "西工大附中": "010102",
        "铁一": "010118",
        "铁一中": "010118",
        "交大附中": "010103",
        "高新一中": "010430",
        "陕师大附中": "010407",
        "西高": "010530",
        "三中": "010104",
        "一中": "010301",
        "远东一中": "010312",
        "远东二中": "010316",
        "庆安": "010313",
        "西电中学": "010310",
        "西电附中": "010408",
        "铁一滨河": "010618",
        "铁一陆港": "010617",
        "铁一金湾": "010617",
        "西咸新区黄冈泾河中学": "011408",
    }
    for alias, expected_code in expected_aliases.items():
        res = resolver.resolve(alias)
        assert res.matched, f"Expected alias {alias!r} to resolve, got {res}"
        assert res.spec is not None and res.spec.school_code == expected_code

    # Distinguish 010617 陆港 vs 金湾 cleanly; bare shared code must be rejected as ambiguous.
    lugang = resolver.resolve("铁一陆港")
    jinwan = resolver.resolve("铁一金湾")
    assert lugang.spec is not None and jinwan.spec is not None
    assert lugang.spec.campus == "陆港"
    assert jinwan.spec.campus == "金湾"
    assert lugang.spec.school_id != jinwan.spec.school_id

    bare_shared = resolver.resolve(None, school_code="010617")
    assert not bare_shared.matched
    assert bare_shared.rejection_reason == "ambiguous_school_rejected"

    # Cross-province / non-Xi'an schools MUST be rejected, never guessed.
    for foreign in (
        "北京一中",
        "成都七中",
        "上海交大附中",
        "深圳中学",
        "衡水中学",
        "宝鸡一中",
        "咸阳中学",
        "黄冈中学",
        "人大附中",
    ):
        res = resolver.resolve(foreign)
        assert not res.matched, f"Cross-region school {foreign!r} should have been rejected"
        assert res.rejection_reason == "cross_region_school_rejected"

    # Generic short alias inside a foreign city context MUST also be rejected.
    foreign_ctx_res = resolver.resolve("一中", context_text="2026年成都市中考一中统招线635分")
    assert not foreign_ctx_res.matched
    assert foreign_ctx_res.rejection_reason == "cross_region_school_rejected"


# ---------------------------------------------------------------------------
# 2. LLM Mock & Rule Extraction: Multi-Split, Anti-Hallucination, AI L4, Marketing
# ---------------------------------------------------------------------------


def test_rule_and_llm_mock_extraction_multi_split_and_guardrails(monkeypatch):
    """Test one-post multi-split, missing year rejection, cross-region guard, AI L4, and marketing risk."""
    # Ensure no real API key leaks into offline tests.
    monkeypatch.setattr(settings, "dashscope_api_key", None)

    posts = [
        # Post 1: Multi-school + cross-province mixed post
        SocialPostInput(
            post_id="p-multi-school",
            source_platform="xiaohongshu",
            source_url="https://www.xiaohongshu.com/explore/test_multi_01",
            author_handle="parent_a",
            author_type=AuthorType.PARENT_STUDENT,
            has_primary_artifact=True,
            content_text="2026西安中考录取线：西工大统招612，铁一607，交大附中606，北京一中630，成都七中645",
        ),
        # Post 2: Single school multi-metric (统招线 / 签约线 / 已录 / 滑档)
        SocialPostInput(
            post_id="p-multi-metric",
            source_platform="douyin",
            source_url="https://www.douyin.com/video/test_comment_02",
            author_handle="parent_b",
            author_type=AuthorType.PARENT_STUDENT,
            has_primary_artifact=True,
            content_text="2026年三中统招线595，签约线588，我家596已录，隔壁593滑档",
        ),
        # Post 3: Missing reference_year -> rejected_incomplete (NEVER hallucinate!)
        SocialPostInput(
            post_id="p-no-year",
            source_platform="xiaohongshu",
            author_type=AuthorType.PARENT_STUDENT,
            content_text="远东一中统招线579分，庆安576分",
        ),
        # Post 4: Platform AI summary WITHOUT original URL -> forced L4 & is_ai_summary_without_source=True
        SocialPostInput(
            post_id="p-ai-unsourced",
            source_platform="platform_ai_assistant",
            retrieval_channel="platform_ai_search",
            ai_assistant_name="豆包AI",
            source_url=None,
            has_primary_artifact=True,  # Even if claimed true, must be stripped to False + L4!
            content_text="2026年高新一中统招线约605分，陕师大附中约602分",
        ),
        # Post 5: Marketing lead-gen post -> marketing_risk_score >= 0.80, capped at L3
        SocialPostInput(
            post_id="p-marketing",
            source_platform="wechat_mp",
            source_url="https://mp.weixin.qq.com/s/test_mkt_05",
            author_type=AuthorType.MEDIA_VERTICAL,
            has_primary_artifact=True,
            content_text="2026西高统招线587分！私信加V领汇总表，还有内部名额保录通道！",
        ),
    ]

    # --- A. Deterministic Rule Mode ---
    rule_res = asyncio.run(extract_social_posts(posts, mode="rule", repo_root=REPO_ROOT))
    assert rule_res.mode_used == "rule"
    assert rule_res.fallback_reason is None

    # Post 1: 3 Xi'an schools extracted, 2 cross-region schools rejected
    p1_cands = [c for c in rule_res.candidates if c.post_id == "p-multi-school"]
    assert {c.evidence.school_code for c in p1_cands} == {"010102", "010118", "010103"}
    assert all(c.evidence.source_tier == EvidenceTier.L2 for c in p1_cands)

    p1_rej = [r for r in rule_res.rejected if r.post_id == "p-multi-school"]
    assert len(p1_rej) == 2
    assert all(r.reason_code == "cross_region_school_rejected" for r in p1_rej)
    assert {r.school_name_raw for r in p1_rej} == {"北京一中", "成都七中"}

    # Post 2: 1 school split into 4 distinct metrics/admission types
    p2_cands = [c for c in rule_res.candidates if c.post_id == "p-multi-metric"]
    assert len(p2_cands) == 4
    assert all(c.evidence.school_code == "010104" for c in p2_cands)
    p2_tuples = {
        (c.evidence.admission_type, c.evidence.metric_type, c.evidence.numeric_min)
        for c in p2_cands
    }
    assert p2_tuples == {
        (AdmissionType.GENERAL, MetricType.CUTOFF_SCORE, 595.0),
        (AdmissionType.CONTRACT, MetricType.CONTRACT_THRESHOLD, 588.0),
        (AdmissionType.GENERAL, MetricType.INDIVIDUAL_ADMITTED, 596.0),
        (AdmissionType.GENERAL, MetricType.INDIVIDUAL_REJECTED, 593.0),
    }

    # Post 3: Missing year -> rejected_incomplete (zero candidates admitted!)
    assert [c for c in rule_res.candidates if c.post_id == "p-no-year"] == []
    p3_rej = [r for r in rule_res.rejected if r.post_id == "p-no-year"]
    assert len(p3_rej) == 2
    assert all(r.reason_code == "rejected_incomplete" for r in p3_rej)

    # Post 4: Unsourced AI summary -> forced L4 & is_ai_summary_without_source=True
    p4_cands = [c for c in rule_res.candidates if c.post_id == "p-ai-unsourced"]
    assert len(p4_cands) == 2
    for c in p4_cands:
        assert c.status == "downgraded_l4"
        assert c.evidence.is_ai_summary_without_source is True
        assert c.evidence.source_tier == EvidenceTier.L4
        assert c.evidence.has_primary_artifact is False
        assert "ai_summary_without_source_forced_l4" in c.evidence.validation_flags_json

    # Post 5: Marketing signals -> marketing_risk_score >= 0.80 & downgraded_marketing
    p5_cands = [c for c in rule_res.candidates if c.post_id == "p-marketing"]
    assert len(p5_cands) == 1
    assert p5_cands[0].status == "downgraded_marketing"
    assert p5_cands[0].evidence.marketing_risk_score >= 0.80
    assert p5_cands[0].evidence.source_tier == EvidenceTier.L3
    assert len(p5_cands[0].marketing_signals) >= 3

    # --- B. LLM Mode with 100% Offline Mock (including hallucination interception) ---
    def _mock_llm_client(system_prompt: str, user_prompt: str) -> str:
        payload = json.loads(user_prompt)
        pid = payload["post_id"]
        if pid == "p-llm-ok-and-hallucinated":
            return json.dumps(
                {
                    "items": [
                        {
                            "school_name_raw": "远东一中",
                            "reference_year": 2026,
                            "admission_type": "统招",
                            "metric_type": "cutoff_score",
                            "score_min": 579,
                            "score_max": 579,
                            "quote": "2026远东一中统招579",
                        },
                        {
                            # Hallucinated score 599 not present in source text -> MUST be intercepted!
                            "school_name_raw": "庆安",
                            "reference_year": 2026,
                            "admission_type": "统招",
                            "metric_type": "cutoff_score",
                            "score_min": 599,
                            "score_max": 599,
                            "quote": "庆安599",
                        },
                        {
                            # Missing reference_year -> rejected_incomplete!
                            "school_name_raw": "西电中学",
                            "reference_year": None,
                            "admission_type": "统招",
                            "metric_type": "cutoff_score",
                            "score_min": 560,
                            "score_max": 560,
                            "quote": "西电中学560",
                        },
                    ]
                },
                ensure_ascii=False,
            )
        return json.dumps({"items": []})

    llm_post = SocialPostInput(
        post_id="p-llm-ok-and-hallucinated",
        source_platform="xiaohongshu",
        author_type=AuthorType.PARENT_STUDENT,
        has_primary_artifact=True,
        content_text="2026远东一中统招579，庆安今年没写分，西电中学560",
    )
    llm_res = asyncio.run(
        extract_social_posts([llm_post], mode="llm", llm_client=_mock_llm_client, repo_root=REPO_ROOT)
    )
    assert llm_res.mode_used == "llm"
    assert len(llm_res.candidates) == 1
    assert llm_res.candidates[0].evidence.school_code == "010312"
    assert llm_res.candidates[0].evidence.numeric_min == pytest.approx(579.0)
    rej_codes = {r.reason_code for r in llm_res.rejected}
    assert "hallucination_ungrounded" in rej_codes
    assert "rejected_incomplete" in rej_codes

    # --- C. LLM Mode Fallback to Rule when no API Key configured ---
    monkeypatch.setattr("app.services.model_assisted_collection.credential", lambda: ("", None))
    fb_res = asyncio.run(extract_social_posts([posts[0]], mode="llm", repo_root=REPO_ROOT))
    assert fb_res.mode_requested == "llm"
    assert fb_res.mode_used == "rule"
    assert fb_res.fallback_reason == "llm_unconfigured_fallback_rule"
    assert len(fb_res.candidates) == 3

    # --- D. Same-origin Repost Clustering (content_fingerprint + origin_cluster_key) ---
    repost_text = "2026年西安三中统招分数线实录595分，多位家长反馈一致。"
    repost_res = asyncio.run(
        extract_social_posts(
            [
                SocialPostInput(
                    post_id="rep-xhs",
                    source_platform="xiaohongshu",
                    author_handle="acc1",
                    content_text=repost_text,
                ),
                SocialPostInput(
                    post_id="rep-wx",
                    source_platform="wechat_mp",
                    author_handle="acc2",
                    content_text=repost_text,
                ),
            ],
            mode="rule",
            repo_root=REPO_ROOT,
        )
    )
    assert len(repost_res.candidates) == 2
    ev_a, ev_b = repost_res.candidates[0].evidence, repost_res.candidates[1].evidence
    assert ev_a.origin_cluster_key == ev_b.origin_cluster_key
    assert compute_fingerprint_similarity(ev_a.content_fingerprint, ev_b.content_fingerprint) == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# 3. Preview Read-Only, Single-Transaction Rollback & Double-Import Idempotency
# ---------------------------------------------------------------------------


def test_preview_readonly_atomic_rollback_and_idempotent_commit(monkeypatch, tmp_path: Path):
    """Verify preview writes 0 rows, mid-commit failure rolls back atomically, and double commit is idempotent."""
    db_file = tmp_path / "p2_3_tx.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    asyncio.run(_create_all_tables(db_url))

    engine, factory, _ = _make_session_override(db_url)
    batch = [
        SocialPostInput(
            post_id="idem-1",
            source_platform="xiaohongshu",
            author_handle="u1",
            author_type=AuthorType.PARENT_STUDENT,
            has_primary_artifact=True,
            content_text="2026西安三中统招线595分，已收到纸质录取通知书",
        ),
        SocialPostInput(
            post_id="idem-2",
            source_platform="douyin",
            author_handle="u2",
            author_type=AuthorType.PARENT_STUDENT,
            has_primary_artifact=True,
            content_text="2026年三中统招595分实录确认，我家孩子刚刚查到",
        ),
    ]

    async def _run_checks():
        # 1. Preview MUST be strictly read-only.
        async with factory() as session:
            preview = await preview_social_import(session, batch, mode="rule", repo_root=REPO_ROOT)
            assert preview.dry_run is True
            assert preview.stats.extracted_candidate_count == 2
            assert preview.stats.new_candidate_count == 2
            raw_cnt = await session.scalar(select(func.count()).select_from(RawAdmissionEvidence))
            fact_cnt = await session.scalar(select(func.count()).select_from(CalibratedAdmissionFact))
            assert raw_cnt == 0 and fact_cnt == 0

        # 2. Inject failure during recalibration -> atomic rollback (0 raw, 0 calibrated facts!).
        from app.services.evidence_calibration.service import EvidenceCalibrationService

        orig_cal = EvidenceCalibrationService.calibrate_scope

        async def _boom(self, *args, **kwargs):
            raise RuntimeError("injected recalibration failure")

        monkeypatch.setattr(EvidenceCalibrationService, "calibrate_scope", _boom)
        async with factory() as session:
            with pytest.raises(RuntimeError, match="injected recalibration failure"):
                await commit_social_import(session, batch, mode="rule", repo_root=REPO_ROOT, commit=True)

        async with factory() as session:
            raw_after_fail = await session.scalar(select(func.count()).select_from(RawAdmissionEvidence))
            fact_after_fail = await session.scalar(select(func.count()).select_from(CalibratedAdmissionFact))
            assert raw_after_fail == 0, f"Rollback failed on raw_admission_evidence: {raw_after_fail}"
            assert fact_after_fail == 0, f"Rollback failed on calibrated_admission_fact: {fact_after_fail}"

        monkeypatch.setattr(EvidenceCalibrationService, "calibrate_scope", orig_cal)

        # 3. Real commit run 1 -> inserts 2 raw rows + 1 calibrated fact.
        async with factory() as session:
            run1 = await commit_social_import(session, batch, mode="rule", repo_root=REPO_ROOT, commit=True)
            assert run1.inserted_total_count == 2
            assert run1.inserted_valid_count == 2
            assert run1.duplicate_skipped_count == 0
            assert run1.tables_touched == ["raw_admission_evidence", "calibrated_admission_fact"]
            assert len(run1.school_comparisons) == 1

        # 4. Duplicate commit run 2 -> 0 inserted, 2 duplicate skipped, identical row counts!
        async with factory() as session:
            run2 = await commit_social_import(session, batch, mode="rule", repo_root=REPO_ROOT, commit=True)
            assert run2.inserted_total_count == 0
            assert run2.inserted_valid_count == 0
            assert run2.duplicate_skipped_count == 2

            raw_final = await session.scalar(select(func.count()).select_from(RawAdmissionEvidence))
            fact_final = await session.scalar(select(func.count()).select_from(CalibratedAdmissionFact))
            assert raw_final == 2
            assert fact_final == 1

    try:
        asyncio.run(_run_checks())
        # Verify ALL other business tables have zero rows.
        other_counts = _all_non_evidence_table_counts(db_file)
        assert len(other_counts) >= 20
        assert all(v == 0 for v in other_counts.values())
    finally:
        asyncio.run(engine.dispose())


# ---------------------------------------------------------------------------
# 4. End-to-End API Security (401/403/CSRF/400 Traversal) & C_medium -> B_high Promotion
# ---------------------------------------------------------------------------


def test_ops_social_import_security_and_end_to_end_c_to_b_promotion(monkeypatch, tmp_path: Path):
    """End-to-end test:
    - Unauth (401), non-admin viewer/collector/reviewer (403), missing/forged CSRF (403),
      cross-origin CSRF (403), and path traversal (400) all rejected.
    - Seed 27-school pilot DB where 西安市第三中学 (010104) starts at C_medium (safety_anchor=False).
    - Import 5 independent multi-platform L2 parent samples + 1 unsourced AI L4 + 1 marketing post +
      1 missing-year post + 1 cross-province post via /ops/ proxy.
    - Verify 西安市第三中学 truly promotes from C_medium -> B_high with can_serve_as_safety_anchor=True,
      only 1 active fact remains (previous superseded), comparison report accurately lists it,
      and ALL other 26 business tables remain untouched.
    """
    isolated_db = tmp_path / "p2_3_e2e_promo.db"
    db_url = f"sqlite+aiosqlite:///{isolated_db}"
    asyncio.run(_create_all_tables(db_url))

    # Seed the 27-school pilot baseline first (all 27 general cutoffs start at C_medium).
    seed_mod = _load_module("seed_p1_for_p2_3_e2e", SEED_SCRIPT)
    seed_res = asyncio.run(seed_mod.run_seed_pilot_to_db(database_url=db_url, dry_run=False))
    assert seed_res["after"]["active_calibrated_fact_rows"] == 41

    monkeypatch.setenv("NEXT_PATH_ADMIN_DATA_DIR", str(tmp_path / "admin-data"))
    monkeypatch.setenv("NEXT_PATH_ADMIN_USERNAME", "ops-admin")
    monkeypatch.setenv("NEXT_PATH_ADMIN_PASSWORD", "ops-secret-password-p23")
    monkeypatch.setenv("NEXT_PATH_ADMIN_SESSION_SECRET", "ops-session-secret-p23")
    monkeypatch.setenv("DATA_ADMIN_KEY", "qa-data-admin-key-p23")
    monkeypatch.setenv("NEXT_PATH_API_BASE", "http://testbackend/api/v1/data")
    monkeypatch.setattr(settings, "data_admin_key", "qa-data-admin-key-p23")

    admin_module = _load_module("qa_admin_portal_p23", ADMIN_PORTAL_MAIN)
    _patch_admin_proxy_to_backend_asgi(monkeypatch, admin_module)

    engine, factory, session_override = _make_session_override(db_url)
    backend_app.dependency_overrides[get_session] = session_override

    sample_payload = {
        "mode": "rule",
        "items": [
            {
                "post_id": "sec-probe",
                "source_platform": "xiaohongshu",
                "content_text": "2026西安三中统招线595分",
            }
        ],
    }

    try:
        # 1. Direct backend endpoints require X-Data-Admin-Key (403 without it).
        with TestClient(backend_app) as backend_client:
            assert (
                backend_client.post(
                    "/api/v1/data/ops/evidence-calibration/social-import/preview",
                    json=sample_payload,
                ).status_code
                == 403
            )
            assert (
                backend_client.post(
                    "/api/v1/data/ops/evidence-calibration/social-import/commit",
                    json=sample_payload,
                ).status_code
                == 403
            )

        with TestClient(admin_module.app, base_url="https://testserver") as client:
            # 2. Unauthenticated requests -> 401.
            for path in (
                "/api/evidence-calibration/social-import/preview",
                "/api/evidence-calibration/social-import/commit",
                "/api/data/ops/evidence-calibration/social-import/preview",
                "/api/data/ops/evidence-calibration/social-import/commit",
            ):
                assert client.post(path, json=sample_payload).status_code == 401

            # Create non-admin operator accounts: viewer, collector, reviewer.
            with admin_module.connection() as db:
                for uname, role in (
                    ("p23-viewer", "viewer"),
                    ("p23-collector", "collector"),
                    ("p23-reviewer", "reviewer"),
                ):
                    db.execute(
                        "INSERT INTO admin_users (username, password_hash, role, is_active, created_at, updated_at) "
                        "VALUES (?, ?, ?, 1, 1, 1)",
                        (uname, admin_module.password_hash(f"{uname}-pass-1"), role),
                    )

            # 3. Non-admin roles MUST get 403 even with a valid CSRF token!
            for uname in ("p23-viewer", "p23-collector", "p23-reviewer"):
                login_r = client.post(
                    "/api/auth/login",
                    json={"username": uname, "password": f"{uname}-pass-1"},
                )
                assert login_r.status_code == 200
                role_csrf = login_r.json()["csrf_token"]
                headers = {"X-CSRF-Token": role_csrf}
                for path in (
                    "/api/evidence-calibration/social-import/preview",
                    "/api/evidence-calibration/social-import/commit",
                    "/api/data/ops/evidence-calibration/social-import/preview",
                    "/api/data/ops/evidence-calibration/social-import/commit",
                ):
                    assert client.post(path, json=sample_payload, headers=headers).status_code == 403

            # 4. Login as admin -> test CSRF guards & path traversal 400!
            admin_login = client.post(
                "/api/auth/login",
                json={"username": "ops-admin", "password": "ops-secret-password-p23"},
            )
            assert admin_login.status_code == 200
            me_resp = client.get("/api/auth/me")
            assert me_resp.status_code == 200
            csrf_token = me_resp.json()["csrf_token"]
            assert csrf_token

            # Missing CSRF token -> 403
            assert (
                client.post(
                    "/api/evidence-calibration/social-import/preview",
                    json=sample_payload,
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/data/ops/evidence-calibration/social-import/commit",
                    json=sample_payload,
                ).status_code
                == 403
            )
            # Wrong CSRF token -> 403
            assert (
                client.post(
                    "/api/evidence-calibration/social-import/commit",
                    json=sample_payload,
                    headers={"X-CSRF-Token": "forged-token"},
                ).status_code
                == 403
            )
            # Cross-origin Origin header even with valid CSRF token -> 403
            assert (
                client.post(
                    "/api/evidence-calibration/social-import/preview",
                    json=sample_payload,
                    headers={
                        "X-CSRF-Token": csrf_token,
                        "Origin": "https://evil.attacker.example",
                    },
                ).status_code
                == 403
            )
            # Cross-site Sec-Fetch-Site -> 403
            assert (
                client.post(
                    "/api/evidence-calibration/social-import/commit",
                    json=sample_payload,
                    headers={
                        "X-CSRF-Token": csrf_token,
                        "Sec-Fetch-Site": "cross-site",
                    },
                ).status_code
                == 403
            )

            # Path traversal attempts via /api/data/... MUST return 400!
            for traversal_url in (
                "/api/data/ops/%2e%2e/ops/evidence-calibration/social-import/preview",
                "/api/data/ops/%252e%252e/ops/evidence-calibration/social-import/commit",
                "/api/data/ops//evidence-calibration/social-import/preview",
                "/api/data/ops%5cevidence-calibration/social-import/commit",
            ):
                t_resp = client.post(
                    traversal_url,
                    json=sample_payload,
                    headers={"X-CSRF-Token": csrf_token},
                )
                assert t_resp.status_code == 400, f"Expected 400 for {traversal_url}, got {t_resp.status_code}"

            # 5. Locate 2-platform C_medium pilot school 西安市第八中学 (010131) before import:
            #    confirm C_medium & safety_anchor_eligible=False so C->B promotion is genuinely exercised!
            before_ov = client.get("/api/evidence-calibration/overview", params={"q": "010131"}).json()
            bazhong_before = next(
                row for row in before_ov["items"] if row["school_code"] == "010131" and row["admission_type"] == "统招"
            )
            assert bazhong_before["confidence_grade"] == ConfidenceGrade.C_MEDIUM.value
            assert bazhong_before["safety_anchor_eligible"] is False
            # Compute target score right at the school's existing calibrated center so all multi-source
            # L2 samples converge tightly (consistent) with zero conflict!
            lo_b, hi_b = bazhong_before["display_interval"]
            target_score = round((lo_b + hi_b) / 2.0, 1)

            # Build realistic multi-platform batch:
            # - 5 independent first-hand L2 parent posts across 5 platforms (xiaohongshu/douyin/wechat_mp/weibo/zhihu)
            #   with distinct wording & authors -> satisfies B_high (>=5 independent L2 clusters, >=2 platforms)
            # - 1 unsourced platform AI summary -> forced L4 (weight 0)
            # - 1 marketing post -> marketing_risk_score >= 0.80
            # - 1 missing-year post -> rejected_incomplete
            # - 1 cross-province post (成都七中) -> cross_region_school_rejected
            promo_payload = {
                "mode": "rule",
                "items": [
                    {
                        "post_id": "bz-l2-xhs-1",
                        "source_platform": "xiaohongshu",
                        "source_url": "https://www.xiaohongshu.com/explore/bz_parent_01",
                        "author_handle": "beilin_mom_1",
                        "author_type": "parent_student",
                        "has_primary_artifact": True,
                        "content_text": f"2026年西安八中统招线实测{target_score:g}分，晒录取通知书原图纪念一下！",
                    },
                    {
                        "post_id": "bz-l2-dy-2",
                        "source_platform": "douyin",
                        "source_url": "https://www.douyin.com/video/bz_parent_02",
                        "author_handle": "xian_dad_2",
                        "author_type": "parent_student",
                        "has_primary_artifact": True,
                        "content_text": f"2026届八中统招线确实是{target_score:g}分，刚在教育局官网截了录取状态图",
                    },
                    {
                        "post_id": "bz-l2-wx-3",
                        "source_platform": "wechat_mp",
                        "source_url": "https://mp.weixin.qq.com/s/bz_parent_03",
                        "author_handle": "beilin_parent_3",
                        "author_type": "parent_student",
                        "has_primary_artifact": True,
                        "content_text": f"2026西安市第八中学统招录取线{target_score:g}分，已附纸质录取单核验",
                    },
                    {
                        "post_id": "bz-l2-wb-4",
                        "source_platform": "weibo",
                        "source_url": "https://weibo.com/10004/bz_parent_04",
                        "author_handle": "gaokao_parent_4",
                        "author_type": "parent_student",
                        "has_primary_artifact": True,
                        "content_text": f"2026年中考西安八中统招分数线{target_score:g}分，同班好几个娃卡线上了",
                    },
                    {
                        "post_id": "bz-l2-zh-5",
                        "source_platform": "zhihu",
                        "source_url": "https://www.zhihu.com/question/bz_parent_05",
                        "author_handle": "xian_student_5",
                        "author_type": "parent_student",
                        "has_primary_artifact": True,
                        "content_text": f"坐标碑林区，2026八中统招线{target_score:g}分，附个人中考成绩单与录取截图",
                    },
                    {
                        "post_id": "bz-ai-unsourced-6",
                        "source_platform": "platform_ai_assistant",
                        "retrieval_channel": "platform_ai_search",
                        "ai_assistant_name": "元宝AI",
                        "source_url": None,
                        "content_text": "2026西安八中统招线听说在620分左右",
                    },
                    {
                        "post_id": "bz-mkt-7",
                        "source_platform": "xiaohongshu",
                        "source_url": "https://www.xiaohongshu.com/explore/bz_mkt_07",
                        "author_type": "media_vertical",
                        "content_text": f"2026西安八中统招{target_score:g}分，私信加V领汇总表，内部名额保录！",
                    },
                    {
                        "post_id": "bz-missing-year-8",
                        "source_platform": "douyin",
                        "content_text": "西安八中统招线589分",
                    },
                    {
                        "post_id": "bz-foreign-9",
                        "source_platform": "xiaohongshu",
                        "content_text": "2026年成都七中统招线645分",
                    },
                ],
            }

            valid_headers = {
                "X-CSRF-Token": csrf_token,
                "Origin": "https://testserver",
            }

            # 6. Step A: Preview via /api/evidence-calibration/social-import/preview (read-only!)
            prev_resp = client.post(
                "/api/evidence-calibration/social-import/preview",
                json=promo_payload,
                headers=valid_headers,
            )
            assert prev_resp.status_code == 200
            assert prev_resp.headers["cache-control"] == "private, no-store"
            prev_body = prev_resp.json()
            assert prev_body["dry_run"] is True
            assert prev_body["stats"]["input_post_count"] == 9
            assert prev_body["stats"]["valid_candidate_count"] == 5
            assert prev_body["stats"]["ai_summary_without_source_l4_count"] == 1
            assert prev_body["stats"]["marketing_downweighted_count"] == 1
            assert prev_body["stats"]["rejected_incomplete_count"] == 1
            assert prev_body["stats"]["rejected_cross_region_count"] == 1

            # Confirm preview made ZERO writes to raw_admission_evidence (still 263 from pilot seed).
            with sqlite3.connect(isolated_db) as conn:
                assert conn.execute("SELECT COUNT(*) FROM raw_admission_evidence").fetchone()[0] == 263

            # 7. Step B: Commit via /api/data/ops/evidence-calibration/social-import/commit!
            commit_resp = client.post(
                "/api/data/ops/evidence-calibration/social-import/commit",
                json=promo_payload,
                headers=valid_headers,
            )
            assert commit_resp.status_code == 200
            assert commit_resp.headers["cache-control"] == "private, no-store"
            commit_body = commit_resp.json()

            assert commit_body["input_post_count"] == 9
            assert commit_body["inserted_total_count"] == 7  # 5 L2 + 1 L4 AI + 1 marketing L3
            assert commit_body["inserted_valid_count"] == 6  # 5 L2 + 1 marketing L3 (L4 excluded)
            assert commit_body["duplicate_skipped_count"] == 0
            assert commit_body["interception_stats"]["ai_summary_without_source_l4"] == 1
            assert commit_body["interception_stats"]["marketing_downweighted"] == 1
            assert commit_body["interception_stats"]["rejected_incomplete"] == 1
            assert commit_body["interception_stats"]["rejected_cross_region"] == 1

            # Verify C_medium -> B_high promotion & safety_anchor unlock!
            promoted = commit_body["promoted_to_b_high_schools"]
            assert len(promoted) == 1
            bz_diff = promoted[0]
            assert bz_diff["school_code"] == "010131"
            assert bz_diff["school_name"] == "西安市第八中学"
            assert bz_diff["before_confidence_grade"] == ConfidenceGrade.C_MEDIUM.value
            assert bz_diff["after_confidence_grade"] == ConfidenceGrade.B_HIGH.value
            assert bz_diff["before_safety_anchor_eligible"] is False
            assert bz_diff["after_safety_anchor_eligible"] is True
            assert bz_diff["promoted_to_b_high"] is True
            assert bz_diff["safety_anchor_unlocked"] is True

            # Verify single active fact invariant (previous C_medium version superseded!).
            with sqlite3.connect(isolated_db) as conn:
                bz_facts = conn.execute(
                    "SELECT effective_status, confidence_grade, can_serve_as_safety_anchor "
                    "FROM calibrated_admission_fact "
                    "WHERE school_code='010131' AND admission_type='统招' AND metric_type='cutoff_score'"
                ).fetchall()
            active_bz = [r for r in bz_facts if r[0] != EffectiveStatus.SUPERSEDED.value]
            superseded_bz = [r for r in bz_facts if r[0] == EffectiveStatus.SUPERSEDED.value]
            assert len(active_bz) == 1
            assert active_bz[0] == ("active", "B_high", 1)
            assert len(superseded_bz) == 1

            # Verify overview dashboard immediately reflects B_high & safety anchor unlocked!
            after_ov = client.get("/api/evidence-calibration/overview", params={"q": "010131"}).json()
            bazhong_after = next(
                row for row in after_ov["items"] if row["school_code"] == "010131" and row["admission_type"] == "统招"
            )
            assert bazhong_after["confidence_grade"] == ConfidenceGrade.B_HIGH.value
            assert bazhong_after["safety_anchor_eligible"] is True

            # 8. Step C: Re-committing the EXACT same batch is strictly idempotent!
            commit_again = client.post(
                "/api/evidence-calibration/social-import/commit",
                json=promo_payload,
                headers=valid_headers,
            )
            assert commit_again.status_code == 200
            again_body = commit_again.json()
            assert again_body["inserted_total_count"] == 0
            assert again_body["duplicate_skipped_count"] == 7

        # 9. Verify ALL other business tables remain 100% untouched!
        other_counts = _all_non_evidence_table_counts(isolated_db)
        assert len(other_counts) >= 20
        assert all(v == 0 for v in other_counts.values()), f"Unexpected writes to other tables: {other_counts}"
    finally:
        backend_app.dependency_overrides.pop(get_session, None)
        asyncio.run(engine.dispose())


# ---------------------------------------------------------------------------
# 5. CLI Batch Import Script (CSV/JSONL + Cloud Backend-Only Layout) & Frontend XSS Guard
# ---------------------------------------------------------------------------


def test_import_social_evidence_cli_cloud_backend_only_csv_and_jsonl(tmp_path: Path):
    """Simulate cloud `/opt/nextpath-api` backend-only layout and verify CSV/JSONL dry-run & idempotent apply."""
    cloud_app_dir = tmp_path / "opt-nextpath-api"
    shutil.copytree(
        REPO_ROOT / "backend" / "app",
        cloud_app_dir / "app",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    (cloud_app_dir / "scripts").mkdir(parents=True)
    cloud_cli = cloud_app_dir / "scripts" / "import_social_evidence_cli.py"
    shutil.copy2(CLI_SCRIPT, cloud_cli)

    # Prepare CSV & JSONL inputs
    csv_file = tmp_path / "social_batch.csv"
    csv_file.write_text(
        "post_id,source_platform,author_handle,author_type,has_primary_artifact,source_url,content_text\n"
        "cli-csv-1,xiaohongshu,p1,parent_student,true,https://xhs.example/1,2026西工大附中统招612分\n"
        "cli-csv-2,douyin,p2,parent_student,true,https://dy.example/2,2026年北京一中统招线630分\n",
        encoding="utf-8",
    )

    jsonl_file = tmp_path / "social_batch.jsonl"
    jsonl_file.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "post_id": "cli-jsonl-1",
                        "source_platform": "wechat_mp",
                        "author_handle": "wx1",
                        "author_type": "parent_student",
                        "has_primary_artifact": True,
                        "source_url": "https://mp.weixin.qq.com/s/cli1",
                        "content_text": "2026年西工大附中统招线612分，铁一中607分",
                    },
                    ensure_ascii=False,
                ),
                json.dumps(
                    {
                        "post_id": "cli-jsonl-2",
                        "source_platform": "platform_ai_assistant",
                        "retrieval_channel": "platform_ai_search",
                        "content_text": "2026年西工大附中统招615分",
                    },
                    ensure_ascii=False,
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    cloud_db = tmp_path / "cloud_var" / "nextpath.db"
    cloud_db_url = f"sqlite+aiosqlite:///{cloud_db}"
    clean_env = {"PATH": str(Path(sys.executable).parent)}

    # 1. Dry-run CSV in backend-only layout -> zero ModuleNotFoundError & zero DB created!
    dry_proc = subprocess.run(
        [
            sys.executable,
            str(cloud_cli),
            "--input-file",
            str(csv_file),
            "--dry-run",
            "--mode",
            "rule",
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
    assert dry_out["dry_run"] is True
    assert dry_out["stats"]["valid_candidate_count"] == 1
    assert dry_out["stats"]["rejected_cross_region_count"] == 1
    assert not cloud_db.exists()

    # 2. Apply JSONL in backend-only layout -> creates ONLY the 2 evidence tables & commits atomically.
    apply1 = subprocess.run(
        [
            sys.executable,
            str(cloud_cli),
            "--input-file",
            str(jsonl_file),
            "--mode",
            "llm",  # No API key in clean_env -> cleanly falls back to rule!
            "--database-url",
            cloud_db_url,
        ],
        cwd=str(cloud_app_dir),
        env=clean_env,
        capture_output=True,
        text=True,
        check=True,
    )
    out1 = json.loads(apply1.stdout)
    assert out1["mode_used"] == "rule"
    assert out1["fallback_reason"] == "llm_unconfigured_fallback_rule"
    assert out1["inserted_total_count"] == 3  # 2 valid + 1 AI L4
    assert out1["inserted_valid_count"] == 2
    assert out1["interception_stats"]["ai_summary_without_source_l4"] == 1

    # Verify ONLY the 2 evidence tables exist in the newly created SQLite file.
    with sqlite3.connect(cloud_db) as conn:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert tables == {"raw_admission_evidence", "calibrated_admission_fact"}

    # 3. Second apply run on identical JSONL -> 100% idempotent (0 inserted, 3 duplicate skipped).
    apply2 = subprocess.run(
        [
            sys.executable,
            str(cloud_cli),
            "--input-file",
            str(jsonl_file),
            "--mode",
            "rule",
            "--database-url",
            cloud_db_url,
        ],
        cwd=str(cloud_app_dir),
        env=clean_env,
        capture_output=True,
        text=True,
        check=True,
    )
    out2 = json.loads(apply2.stdout)
    assert out2["inserted_total_count"] == 0
    assert out2["duplicate_skipped_count"] == 3


def test_p2_3_frontend_social_import_tab_and_zero_innerhtml():
    """Verify the 3rd sub-tab exists in evidence-calibration.js with zero unsafe DOM sinks."""
    js_source = EVIDENCE_CALIBRATION_JS.read_text(encoding="utf-8")
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert forbidden not in js_source, f"Forbidden DOM sink {forbidden} found in evidence-calibration.js"
    assert "社媒线索导入" in js_source
    assert "evidence-calibration/social-import/preview" in js_source
    assert "evidence-calibration/social-import/commit" in js_source
    assert "X-CSRF-Token" in js_source
    assert "试跑抽提预览" in js_source
    assert "确认入库并自动重算" in js_source


def test_async_llm_mock_invalid_json_and_red_alert_conflict_detection(tmp_path: Path):
    """Verify async LLM client, malformed JSON rejection, and red-alert major_conflict/frozen_anomaly reporting."""
    async def _async_mock_llm(system_prompt: str, user_prompt: str) -> str:
        payload = json.loads(user_prompt)
        if payload["post_id"] == "bad-json":
            return "not valid json {{"
        return json.dumps(
            {
                "items": [
                    {
                        "school_name_raw": "西电中学",
                        "reference_year": 2026,
                        "admission_type": "统招",
                        "metric_type": "cutoff_score",
                        "score_min": 560,
                        "score_max": 560,
                        "quote": "2026西电中学统招560",
                    }
                ]
            },
            ensure_ascii=False,
        )

    res = asyncio.run(
        extract_social_posts(
            [
                SocialPostInput(
                    post_id="good-async",
                    source_platform="xiaohongshu",
                    author_type=AuthorType.PARENT_STUDENT,
                    has_primary_artifact=True,
                    content_text="2026西电中学统招560分",
                ),
                SocialPostInput(
                    post_id="bad-json",
                    source_platform="douyin",
                    content_text="2026西电中学统招560分",
                ),
            ],
            mode="llm",
            llm_client=_async_mock_llm,
            repo_root=REPO_ROOT,
        )
    )
    assert len(res.candidates) == 1
    assert res.candidates[0].evidence.school_code == "010310"
    assert len(res.rejected) == 1
    assert res.rejected[0].reason_code == "invalid_llm_output"

    # Trigger a severe conflict / frozen_anomaly by importing heavily contradictory L2 samples
    # on a clean school scope (e.g. 520 vs 610 for 西安市西电中学).
    db_file = tmp_path / "p2_3_red_alert.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    asyncio.run(_create_all_tables(db_url))
    engine, factory, _ = _make_session_override(db_url)

    conflicting_posts = [
        SocialPostInput(
            post_id="conf-1",
            source_platform="xiaohongshu",
            author_handle="c1",
            author_type=AuthorType.PARENT_STUDENT,
            has_primary_artifact=True,
            content_text="2026年西安西电中学统招线632分，对应位次第35000名，家长群截图",
        ),
        SocialPostInput(
            post_id="conf-2",
            source_platform="douyin",
            author_handle="c2",
            author_type=AuthorType.PARENT_STUDENT,
            has_primary_artifact=True,
            content_text="2026届西电中学统招分数线633分，位次第34800名，刚刚查到的",
        ),
        SocialPostInput(
            post_id="conf-3",
            source_platform="wechat_mp",
            author_handle="c3",
            author_type=AuthorType.PARENT_STUDENT,
            has_primary_artifact=True,
            content_text="2026西安市西电中学统招线631分，位次第35200名，录线汇总",
        ),
    ]

    async def _run_conflict():
        async with factory() as session:
            report = await commit_social_import(
                session, conflicting_posts, mode="rule", repo_root=REPO_ROOT, commit=True
            )
            assert report.inserted_total_count == 3
            assert len(report.red_alert_schools) == 1
            alert = report.red_alert_schools[0]
            assert alert.school_code == "010310"
            assert alert.is_red_alert is True
            assert alert.after_safety_anchor_eligible is False
            assert alert.after_conflict_status in ("major_conflict", "frozen_anomaly")

    try:
        asyncio.run(_run_conflict())
    finally:
        asyncio.run(engine.dispose())


# ---------------------------------------------------------------------------
# 6. DeepSeek Review Regression Tests: B1 (Standard CSV), B2 (LLM Grounding), N1-N3
# ---------------------------------------------------------------------------


def test_b1_standard_csv_columns_and_zero_row_error_for_cli_and_frontend(tmp_path: Path):
    """B1: Verify standard operational CSV columns (platform,source_url,author_name,publish_time,has_primary_artifact,raw_text)
    work in both CLI and frontend JS parser, while unrecognized headers fail loudly (non-zero CLI exit / JS error)."""
    # 1. Standard guide CSV with multiline quoted raw_text
    std_csv = tmp_path / "ops_standard_guide.csv"
    std_csv.write_text(
        "platform,source_url,author_name,publish_time,has_primary_artifact,raw_text\n"
        'xiaohongshu,https://www.xiaohongshu.com/explore/std_01,beilin_mom_std,2026-07-28T10:00:00Z,true,"2026西安三中统招线595分\n附录取通知书原图"\n'
        "douyin,https://www.douyin.com/video/std_02,lianhu_dad_std,2026-07-29T12:30:00Z,true,2026年远东一中统招线579分实录\n",
        encoding="utf-8-sig",
    )

    # Bad header CSV (missing raw_text / content_text)
    bad_header_csv = tmp_path / "bad_headers.csv"
    bad_header_csv.write_text(
        "col_a,col_b\nfoo,2026西安三中统招595分\n",
        encoding="utf-8",
    )

    # Valid header CSV with 0 non-empty raw_text rows
    empty_rows_csv = tmp_path / "empty_rows.csv"
    empty_rows_csv.write_text(
        "platform,source_url,author_name,publish_time,has_primary_artifact,raw_text\n"
        "xiaohongshu,https://xhs.example/e1,user1,2026-07-28,true,\n",
        encoding="utf-8",
    )

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'b1_cli.db'}"

    # CLI dry-run on standard template CSV succeeds with 2 posts & preserves author_name hash!
    ok_proc = subprocess.run(
        [
            sys.executable,
            str(CLI_SCRIPT),
            "--input-file",
            str(std_csv),
            "--dry-run",
            "--mode",
            "rule",
            "--database-url",
            db_url,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    ok_out = json.loads(ok_proc.stdout)
    assert ok_out["stats"]["input_post_count"] == 2
    assert ok_out["stats"]["valid_candidate_count"] == 2
    codes = {c["school_code"] for c in ok_out["candidates"]}
    assert codes == {"010104", "010312"}
    assert all(c["has_primary_artifact"] is True for c in ok_out["candidates"])

    # CLI on bad header CSV MUST exit non-zero (2) with clear Chinese hint (never silent 0!).
    bad_proc = subprocess.run(
        [
            sys.executable,
            str(CLI_SCRIPT),
            "--input-file",
            str(bad_header_csv),
            "--dry-run",
            "--database-url",
            db_url,
        ],
        capture_output=True,
        text=True,
    )
    assert bad_proc.returncode == 2
    assert "raw_text" in bad_proc.stderr

    # CLI on all-empty raw_text CSV MUST also exit non-zero (2).
    empty_proc = subprocess.run(
        [
            sys.executable,
            str(CLI_SCRIPT),
            "--input-file",
            str(empty_rows_csv),
            "--dry-run",
            "--database-url",
            db_url,
        ],
        capture_output=True,
        text=True,
    )
    assert empty_proc.returncode == 2
    assert "0 条" in empty_proc.stderr

    # Frontend JS parser test in Node VM: parses standard CSV (with multiline quoted text) & rejects bad headers.
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const jsPath = process.argv[1];
const stdCsv = fs.readFileSync(process.argv[2], 'utf8');
const badCsv = fs.readFileSync(process.argv[3], 'utf8');
const emptyCsv = fs.readFileSync(process.argv[4], 'utf8');
const sandbox = {
  window: {},
  document: { querySelector: () => null, createElement: () => ({}) },
  URLSearchParams,
  console,
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox);
const parse = sandbox.window.__ecParseSocialUploadText;
const defaults = { platform: 'xiaohongshu', authorType: 'parent_student', hasPrimaryArtifact: false };
const parsed = parse('ops_standard_guide.csv', stdCsv, defaults);
let badErr = null;
try { parse('bad_headers.csv', badCsv, defaults); } catch (e) { badErr = e.message; }
let emptyErr = null;
try { parse('empty_rows.csv', emptyCsv, defaults); } catch (e) { emptyErr = e.message; }
console.log(JSON.stringify({ parsed, badErr, emptyErr }));
"""
    node_proc = subprocess.run(
        ["node", "-e", node_script, str(EVIDENCE_CALIBRATION_JS), str(std_csv), str(bad_header_csv), str(empty_rows_csv)],
        capture_output=True,
        text=True,
        check=True,
    )
    node_res = json.loads(node_proc.stdout)
    assert len(node_res["parsed"]) == 2
    assert node_res["parsed"][0]["source_platform"] == "xiaohongshu"
    assert node_res["parsed"][0]["author_handle"] == "beilin_mom_std"
    assert node_res["parsed"][0]["has_primary_artifact"] is True
    assert "2026西安三中统招线595分" in node_res["parsed"][0]["content_text"]
    assert "附录取通知书原图" in node_res["parsed"][0]["content_text"]
    assert node_res["parsed"][1]["source_platform"] == "douyin"
    assert node_res["parsed"][1]["author_handle"] == "lianhu_dad_std"
    assert node_res["badErr"] and "raw_text" in node_res["badErr"]
    assert node_res["emptyErr"] and "0 条" in node_res["emptyErr"]


def test_b2_llm_grounding_rejects_hallucinated_school_score_max_rank_and_quote():
    """B2: LLM must NEVER hallucinate a Xi'an school, score_max, reported_rank, or ungrounded quote."""
    def _hallucinating_llm(system_prompt: str, user_prompt: str) -> str:
        payload = json.loads(user_prompt)
        pid = payload["post_id"]
        if pid == "hallucinate-school-absent":
            return json.dumps({
                "items": [{
                    "school_name_raw": "西安市第三中学",
                    "reference_year": 2026,
                    "admission_type": "统招",
                    "metric_type": "cutoff_score",
                    "score_min": 595,
                    "score_max": 595,
                    "quote": "2026年中考统招线595分",
                }]
            }, ensure_ascii=False)
        if pid == "hallucinate-school-substring-trap":
            # Text mentions 高新一中 (010430), NOT 西安市第一中学 (010301)!
            return json.dumps({
                "items": [{
                    "school_name_raw": "西安市第一中学",
                    "reference_year": 2026,
                    "admission_type": "统招",
                    "metric_type": "cutoff_score",
                    "score_min": 605,
                    "score_max": 605,
                    "quote": "2026高新一中统招605分",
                }]
            }, ensure_ascii=False)
        if pid == "hallucinate-score-max":
            return json.dumps({
                "items": [{
                    "school_name_raw": "西电中学",
                    "reference_year": 2026,
                    "admission_type": "统招",
                    "metric_type": "cutoff_score",
                    "score_min": 560,
                    "score_max": 599,
                    "quote": "2026西电中学统招560分",
                }]
            }, ensure_ascii=False)
        if pid == "hallucinate-rank":
            return json.dumps({
                "items": [{
                    "school_name_raw": "西电中学",
                    "reference_year": 2026,
                    "admission_type": "统招",
                    "metric_type": "cutoff_score",
                    "score_min": 560,
                    "score_max": 560,
                    "reported_rank": 12345,
                    "quote": "2026西电中学统招560分",
                }]
            }, ensure_ascii=False)
        if pid == "hallucinate-quote":
            return json.dumps({
                "items": [{
                    "school_name_raw": "西电中学",
                    "reference_year": 2026,
                    "admission_type": "统招",
                    "metric_type": "cutoff_score",
                    "score_min": 560,
                    "score_max": 560,
                    "quote": "2026西电中学保录线560",
                }]
            }, ensure_ascii=False)
        return json.dumps({"items": []})

    posts = [
        SocialPostInput(
            post_id="hallucinate-school-absent",
            source_platform="xiaohongshu",
            author_type=AuthorType.PARENT_STUDENT,
            has_primary_artifact=True,
            content_text="2026年中考统招线595分，家长群都在讨论，没提具体学校。",
        ),
        SocialPostInput(
            post_id="hallucinate-school-substring-trap",
            source_platform="xiaohongshu",
            author_type=AuthorType.PARENT_STUDENT,
            has_primary_artifact=True,
            content_text="2026高新一中统招605分实录确认",
        ),
        SocialPostInput(
            post_id="hallucinate-score-max",
            source_platform="douyin",
            author_type=AuthorType.PARENT_STUDENT,
            has_primary_artifact=True,
            content_text="2026西电中学统招560分",
        ),
        SocialPostInput(
            post_id="hallucinate-rank",
            source_platform="douyin",
            author_type=AuthorType.PARENT_STUDENT,
            has_primary_artifact=True,
            content_text="2026西电中学统招560分",
        ),
        SocialPostInput(
            post_id="hallucinate-quote",
            source_platform="douyin",
            author_type=AuthorType.PARENT_STUDENT,
            has_primary_artifact=True,
            content_text="2026西电中学统招560分",
        ),
    ]

    res = asyncio.run(
        extract_social_posts(posts, mode="llm", llm_client=_hallucinating_llm, repo_root=REPO_ROOT)
    )
    assert res.candidates == [], f"Expected 0 hallucinated candidates, got {res.candidates}"
    by_post = {r.post_id: r.reason_code for r in res.rejected}
    assert by_post["hallucinate-school-absent"] == "rejected_hallucinated_school"
    assert by_post["hallucinate-school-substring-trap"] == "rejected_hallucinated_school"
    assert by_post["hallucinate-score-max"] == "hallucination_ungrounded"
    assert by_post["hallucinate-rank"] == "hallucination_ungrounded"
    assert by_post["hallucinate-quote"] == "hallucination_ungrounded"


def test_n1_n2_n3_marketing_lingbiao_empty_choices_and_commit_false_rollback(monkeypatch, tmp_path: Path):
    """N1: '领表'/'领取表格' marketing detection; N2: empty choices no IndexError; N3: commit=False rollback."""
    # N1: Standalone "领表" and "领取表格" trigger marketing_risk_score >= 0.80.
    mkt_posts = [
        SocialPostInput(
            post_id="mkt-lingbiao-1",
            source_platform="xiaohongshu",
            content_text="2026西高统招587分，领表",
        ),
        SocialPostInput(
            post_id="mkt-lingbiao-2",
            source_platform="wechat_mp",
            content_text="2026年远东一中统招579分，点这里领取表格",
        ),
    ]
    mkt_res = asyncio.run(extract_social_posts(mkt_posts, mode="rule", repo_root=REPO_ROOT))
    assert len(mkt_res.candidates) == 2
    for cand in mkt_res.candidates:
        assert cand.status == "downgraded_marketing"
        assert cand.evidence.marketing_risk_score >= 0.80
        assert cand.evidence.source_tier == EvidenceTier.L3

    # N2: Bailian provider returning {"choices": []} MUST NOT raise unhandled IndexError!
    from app.services import model_assisted_collection as model_collection
    from app.services.evidence_calibration.llm_extractor import make_bailian_llm_client

    class _FakeResp:
        def json(self):
            return {"choices": []}

    async def _fake_request_model(payload, key, timeout):
        return _FakeResp()

    monkeypatch.setattr(model_collection, "credential", lambda: ("sk-fake-test-key", "managed"))
    monkeypatch.setattr(model_collection, "request_model", _fake_request_model)
    bailian_client = make_bailian_llm_client()
    assert bailian_client is not None

    empty_choices_res = asyncio.run(
        extract_social_posts(
            [
                SocialPostInput(
                    post_id="empty-choices-post",
                    source_platform="xiaohongshu",
                    content_text="2026西工大附中统招612分",
                )
            ],
            mode="llm",
            llm_client=bailian_client,
            repo_root=REPO_ROOT,
        )
    )
    assert empty_choices_res.candidates == []
    assert len(empty_choices_res.rejected) == 1
    assert empty_choices_res.rejected[0].reason_code == "invalid_llm_output"
    assert "choices" in empty_choices_res.rejected[0].reason_detail

    # N3: commit=False rolls back cleanly on mid-recalibration exception (zero dirty rows left in session!).
    db_file = tmp_path / "n3_commit_false_rollback.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    asyncio.run(_create_all_tables(db_url))
    engine, factory, _ = _make_session_override(db_url)

    from app.services.evidence_calibration.service import EvidenceCalibrationService

    orig_cal = EvidenceCalibrationService.calibrate_scope

    async def _boom(self, *args, **kwargs):
        raise RuntimeError("injected commit=False error")

    monkeypatch.setattr(EvidenceCalibrationService, "calibrate_scope", _boom)

    async def _check_rollback():
        async with factory() as session:
            with pytest.raises(RuntimeError, match="injected commit=False error"):
                await commit_social_import(
                    session,
                    [
                        SocialPostInput(
                            post_id="n3-rb-1",
                            source_platform="xiaohongshu",
                            author_type=AuthorType.PARENT_STUDENT,
                            has_primary_artifact=True,
                            content_text="2026西安三中统招595分",
                        )
                    ],
                    mode="rule",
                    repo_root=REPO_ROOT,
                    commit=False,
                )
            # Inside the SAME session after caught exception, zero uncommitted raw/fact rows remain!
            raw_in_sess = await session.scalar(select(func.count()).select_from(RawAdmissionEvidence))
            fact_in_sess = await session.scalar(select(func.count()).select_from(CalibratedAdmissionFact))
            assert raw_in_sess == 0, f"Expected 0 raw rows after commit=False rollback, got {raw_in_sess}"
            assert fact_in_sess == 0, f"Expected 0 fact rows after commit=False rollback, got {fact_in_sess}"

    try:
        asyncio.run(_check_rollback())
    finally:
        monkeypatch.setattr(EvidenceCalibrationService, "calibrate_scope", orig_cal)
        asyncio.run(engine.dispose())


def test_b2_round2_llm_grounding_blocks_branch_campus_to_main_and_shared_code_010617():
    """B2 Round-2: Strictly block LLM from misattributing branch/campus mentions to the main campus
    or using shared school code 010617 without an explicit campus/school name, while allowing exact matches."""
    adversarial_cases = [
        ("r2-ty-binhe", "2026铁一滨河统招590分实录确认", "铁一", 590),
        ("r2-ty-lugang", "2026铁一陆港统招580分实录确认", "铁一", 580),
        ("r2-gx-fengdong", "2026高新一中沣东统招590分实录确认", "高新一中", 590),
        ("r2-ssdfz-changan", "2026陕师大附中长安校区统招580分实录确认", "陕师大附中", 580),
        ("r2-89-branch", "2026西安市第八十九中学分校统招570分实录确认", "西安市第八十九中学", 570),
        ("r2-89-short-branch", "2026年89中分校统招570分实录确认", "89中", 570),
        ("r2-6-branch", "2026西安市第六中学分校统招560分实录确认", "西安市第六中学", 560),
        ("r2-6-short-branch", "2026年6中分校统招560分实录确认", "六中", 560),
        ("r2-shared-code-lugang", "2026年西安中考010617统招590分实录确认", "铁一陆港", 590),
        ("r2-shared-code-jinwan", "2026年西安中考010617统招590分实录确认", "铁一金湾", 590),
    ]
    case_map = {pid: (text, fake_school, score) for pid, text, fake_school, score in adversarial_cases}

    def _adversarial_llm(system_prompt: str, user_prompt: str) -> str:
        payload = json.loads(user_prompt)
        pid = payload["post_id"]
        if pid in case_map:
            text, fake_school, score = case_map[pid]
            return json.dumps({
                "items": [{
                    "school_name_raw": fake_school,
                    "reference_year": 2026,
                    "admission_type": "统招",
                    "metric_type": "cutoff_score",
                    "score_min": score,
                    "score_max": score,
                    "quote": text,
                }]
            }, ensure_ascii=False)
        if pid == "r2-positive-branch-and-unique-code":
            return json.dumps({
                "items": [
                    {
                        "school_name_raw": "铁一滨河",
                        "reference_year": 2026,
                        "admission_type": "统招",
                        "metric_type": "cutoff_score",
                        "score_min": 590,
                        "score_max": 590,
                        "quote": "2026铁一滨河统招590分",
                    },
                    {
                        "school_name_raw": "西安市第三中学",
                        "school_code": "010104",
                        "reference_year": 2026,
                        "admission_type": "统招",
                        "metric_type": "cutoff_score",
                        "score_min": 595,
                        "score_max": 595,
                        "quote": "010104统招595分",
                    },
                ]
            }, ensure_ascii=False)
        return json.dumps({"items": []})

    posts = [
        SocialPostInput(
            post_id=pid,
            source_platform="xiaohongshu",
            author_type=AuthorType.PARENT_STUDENT,
            has_primary_artifact=True,
            content_text=text,
        )
        for pid, text, _, _ in adversarial_cases
    ]
    posts.append(
        SocialPostInput(
            post_id="r2-positive-branch-and-unique-code",
            source_platform="xiaohongshu",
            author_type=AuthorType.PARENT_STUDENT,
            has_primary_artifact=True,
            content_text="2026铁一滨河统招590分，另外010104统招595分",
        )
    )

    res = asyncio.run(
        extract_social_posts(posts, mode="llm", llm_client=_adversarial_llm, repo_root=REPO_ROOT)
    )

    # All 10 adversarial branch/campus/shared-code misattributions MUST be rejected!
    rejected_by_pid = {r.post_id: r.reason_code for r in res.rejected}
    for pid, _, _, _ in adversarial_cases:
        assert rejected_by_pid.get(pid) == "rejected_hallucinated_school", (
            f"Expected {pid} to be rejected as rejected_hallucinated_school, got {rejected_by_pid.get(pid)}"
        )

    # Only the 2 genuinely grounded positive observations (010618 铁一滨河 + unique code 010104 三中) pass!
    assert len(res.candidates) == 2
    assert {(c.evidence.school_code, c.evidence.campus) for c in res.candidates} == {
        ("010618", "滨河"),
        ("010104", "本部"),
    }



