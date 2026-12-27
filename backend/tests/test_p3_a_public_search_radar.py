"""Isolated offline tests for P3-A public_search_radar fused into DataService & scheduler."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sqlite3
from typing import Any, Sequence

from fastapi import HTTPException
import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.domain.evidence_models import CalibratedAdmissionFact, RawAdmissionEvidence
from app.domain.models import Base, CollectionJob, CollectionRun, DataEvidence, DataFact, OperationAlert
from app.domain.schemas import CollectionJobCreate
from app.services.data_service import DataService
from app.services.evidence_calibration.pilot_loader import ADMISSION_UNIT_XIAN_SIX
from app.services.evidence_calibration.public_search_radar import (
    PUBLIC_SEARCH_RADAR_COLLECTION_TYPE,
    BochaSearchClient,
    PublicSearchHit,
    PublicSearchRadarConfig,
    SerperSearchClient,
    TavilySearchClient,
    build_public_search_client,
    build_school_search_query,
    detect_source_platform,
    select_priority_gap_schools,
)
from app.services.evidence_calibration.schemas import (
    AdmissionType,
    AuthorType,
    CalibrationScope,
    ConfidenceGrade,
    ConflictStatus,
    CrossValidationContext,
    EffectiveStatus,
    EvidenceTier,
    MetricType,
    RawEvidenceCreate,
    ScoreBasis,
)
from app.services.evidence_calibration.school_resolver import get_xian_school_resolver
from app.services.evidence_calibration.service import EvidenceCalibrationService
from app.workers import scheduler as scheduler_worker

REPO_ROOT = Path(__file__).resolve().parents[2]


async def _init_isolated_db(tmp_path: Path, filename: str):
    db_file = tmp_path / filename
    db_url = f"sqlite+aiosqlite:///{db_file}"
    engine = create_async_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    return db_file, engine, factory


def _table_row_counts(db_file: Path, *, exclude: set[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    with sqlite3.connect(db_file) as conn:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
            if row[0] not in exclude and row[0] != "sqlite_sequence"
        ]
        for tbl in sorted(tables):
            counts[tbl] = int(conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0])
    return counts


class MockPublicSearchClient:
    """Offline injectable mock search client implementing PublicSearchClient."""

    provider_name = "mock_radar"

    def __init__(
        self,
        *,
        responses_by_school: dict[str, Sequence[PublicSearchHit]] | None = None,
        errors_by_school: dict[str, Exception] | None = None,
    ) -> None:
        self.responses_by_school = dict(responses_by_school or {})
        self.errors_by_school = dict(errors_by_school or {})
        self.recorded_queries: list[str] = []

    async def search(
        self,
        query: str,
        *,
        max_results: int = 5,
        timeout_seconds: float = 20.0,
    ) -> Sequence[PublicSearchHit]:
        self.recorded_queries.append(query)
        for school_key, exc in self.errors_by_school.items():
            if school_key in query:
                raise exc
        for school_key, hits in self.responses_by_school.items():
            if school_key in query:
                return list(hits)[:max_results]
        return []


async def _seed_gap_radar_fixture(session: AsyncSession) -> dict[str, Any]:
    """Seed representative Xi'an 2026 schools across all gap tiers + one legacy DataFact."""
    # Seed a legacy DataFact to verify public_search_radar NEVER mutates data_facts.
    legacy_fact = DataFact(
        fact_type="admission",
        entity_name="西安高新第一中学",
        field="统招计划",
        region="西安",
        reference_year=2026,
        scope={"batch": "第一批次"},
        value={"count": 800, "unit": "人"},
        evidence_ids=[],
        confidence="official",
        status="approved",
        created_by="test-seed",
    )
    session.add(legacy_fact)

    cal_service = EvidenceCalibrationService(session)
    resolver = get_xian_school_resolver(str(REPO_ROOT))
    ctx_2026 = CrossValidationContext(target_score_full_mark=640.0)

    def _scope_for(name: str) -> CalibrationScope:
        spec = resolver.resolve(name).spec
        assert spec is not None
        return CalibrationScope(
            city="西安",
            admission_unit=ADMISSION_UNIT_XIAN_SIX,
            district=spec.district,
            plan_district=spec.plan_district,
            school_id=spec.school_id,
            school_name=spec.school_name,
            school_code=spec.school_code,
            campus=spec.campus,
            reference_year=2026,
            batch=spec.batch,
            admission_type=AdmissionType.GENERAL,
            metric_type=MetricType.CUTOFF_SCORE,
        )

    # 1. Zero-2026-evidence school: 西安市远东第一中学 (010312, 莲湖区) -> D_low_lead / no_2026_evidence
    scope_zero = _scope_for("西安市远东第一中学")
    await cal_service.calibrate_scope(scope_zero, context=ctx_2026, fact_version="seed_v1", commit=False)

    # 2. Single-source school: 西安市庆安高级中学 (010313, 莲湖区) -> C_medium / single_source
    scope_single = _scope_for("西安市庆安高级中学")
    await cal_service.ingest_raw_evidence(
        [
            RawEvidenceCreate(
                id="seed-qingan-single-1",
                source_platform="xiaohongshu",
                source_url="https://www.xiaohongshu.com/explore/seed-qingan-1",
                source_post_id="seed-qa-1",
                author_type=AuthorType.PARENT_STUDENT,
                source_tier=EvidenceTier.L2,
                has_primary_artifact=True,
                admission_unit=scope_single.admission_unit,
                district=scope_single.district,
                plan_district=scope_single.plan_district,
                school_id=scope_single.school_id,
                school_name=scope_single.school_name,
                school_code=scope_single.school_code,
                campus=scope_single.campus,
                reference_year=2026,
                batch=scope_single.batch,
                admission_type=AdmissionType.GENERAL,
                metric_type=MetricType.CUTOFF_SCORE,
                raw_value="572",
                numeric_min=572.0,
                numeric_max=572.0,
                score_full_mark=640.0,
                score_basis=ScoreBasis.WITH_PE,
                content_fingerprint="seedqingan2026cutoff572",
                origin_cluster_key="seed-cluster-qa-1",
            )
        ],
        commit=False,
    )
    await cal_service.calibrate_scope(scope_single, context=ctx_2026, fact_version="seed_v1", commit=False)

    # 3. Severe-conflict school: 西安市第六中学 (010105, 碑林区) -> bimodal/major conflict across 2 platforms
    scope_conflict = _scope_for("西安市第六中学")
    await cal_service.ingest_raw_evidence(
        [
            RawEvidenceCreate(
                id="seed-6z-conflict-1",
                source_platform="xiaohongshu",
                source_url="https://www.xiaohongshu.com/explore/seed-6z-1",
                source_post_id="seed-6z-1",
                author_type=AuthorType.PARENT_STUDENT,
                source_tier=EvidenceTier.L2,
                has_primary_artifact=True,
                admission_unit=scope_conflict.admission_unit,
                district=scope_conflict.district,
                plan_district=scope_conflict.plan_district,
                school_id=scope_conflict.school_id,
                school_name=scope_conflict.school_name,
                school_code=scope_conflict.school_code,
                campus=scope_conflict.campus,
                reference_year=2026,
                batch=scope_conflict.batch,
                admission_type=AdmissionType.GENERAL,
                metric_type=MetricType.CUTOFF_SCORE,
                raw_value="555",
                numeric_min=555.0,
                numeric_max=555.0,
                score_full_mark=640.0,
                score_basis=ScoreBasis.WITH_PE,
                content_fingerprint="seed6zconflictlow555",
                origin_cluster_key="seed-cluster-6z-1",
            ),
            RawEvidenceCreate(
                id="seed-6z-conflict-2",
                source_platform="douyin",
                source_url="https://www.douyin.com/video/seed-6z-2",
                source_post_id="seed-6z-2",
                author_type=AuthorType.PARENT_STUDENT,
                source_tier=EvidenceTier.L2,
                has_primary_artifact=True,
                admission_unit=scope_conflict.admission_unit,
                district=scope_conflict.district,
                plan_district=scope_conflict.plan_district,
                school_id=scope_conflict.school_id,
                school_name=scope_conflict.school_name,
                school_code=scope_conflict.school_code,
                campus=scope_conflict.campus,
                reference_year=2026,
                batch=scope_conflict.batch,
                admission_type=AdmissionType.GENERAL,
                metric_type=MetricType.CUTOFF_SCORE,
                raw_value="592",
                numeric_min=592.0,
                numeric_max=592.0,
                score_full_mark=640.0,
                score_basis=ScoreBasis.WITH_PE,
                content_fingerprint="seed6zconflicthigh592",
                origin_cluster_key="seed-cluster-6z-2",
            ),
        ],
        commit=False,
    )
    await cal_service.calibrate_scope(scope_conflict, context=ctx_2026, fact_version="seed_v1", commit=False)

    # 4. Needs-L2 C_medium school (3 L2 clusters across 2 platforms -> needs 2 more L2 clusters to promote C->B):
    #    西安市铁一中学 (010118, 碑林区)
    scope_needs_l2 = _scope_for("西安市铁一中学")
    await cal_service.ingest_raw_evidence(
        [
            RawEvidenceCreate(
                id=f"seed-tyz-l2-{idx}",
                source_platform=plat,
                source_url=f"https://www.{plat}.com/post/seed-tyz-{idx}",
                source_post_id=f"seed-tyz-{idx}",
                author_type=AuthorType.PARENT_STUDENT,
                source_tier=EvidenceTier.L2,
                has_primary_artifact=True,
                admission_unit=scope_needs_l2.admission_unit,
                district=scope_needs_l2.district,
                plan_district=scope_needs_l2.plan_district,
                school_id=scope_needs_l2.school_id,
                school_name=scope_needs_l2.school_name,
                school_code=scope_needs_l2.school_code,
                campus=scope_needs_l2.campus,
                reference_year=2026,
                batch=scope_needs_l2.batch,
                admission_type=AdmissionType.GENERAL,
                metric_type=MetricType.CUTOFF_SCORE,
                raw_value="621",
                numeric_min=621.0,
                numeric_max=621.0,
                score_full_mark=640.0,
                score_basis=ScoreBasis.WITH_PE,
                content_fingerprint=f"seedtyzl2sample{idx}uniquebody{idx * 77}",
                origin_cluster_key=f"seed-cluster-tyz-{idx}",
            )
            for idx, plat in [(1, "xiaohongshu"), (2, "douyin"), (3, "xiaohongshu")]
        ],
        commit=False,
    )
    tyz_fact = await cal_service.calibrate_scope(
        scope_needs_l2, context=ctx_2026, fact_version="seed_v1", commit=False
    )
    assert tyz_fact.confidence_grade == ConfidenceGrade.C_MEDIUM.value

    # 5. Healthy B_high school (5 L2 clusters across 2 platforms): 西安高新第一中学 (010430, 雁塔区)
    scope_healthy = _scope_for("西安高新第一中学")
    await cal_service.ingest_raw_evidence(
        [
            RawEvidenceCreate(
                id=f"seed-gxyz-l2-{idx}",
                source_platform="xiaohongshu" if idx % 2 == 0 else "douyin",
                source_url=f"https://www.example.com/gxyz-{idx}",
                source_post_id=f"seed-gxyz-{idx}",
                author_type=AuthorType.PARENT_STUDENT,
                source_tier=EvidenceTier.L2,
                has_primary_artifact=True,
                admission_unit=scope_healthy.admission_unit,
                district=scope_healthy.district,
                plan_district=scope_healthy.plan_district,
                school_id=scope_healthy.school_id,
                school_name=scope_healthy.school_name,
                school_code=scope_healthy.school_code,
                campus=scope_healthy.campus,
                reference_year=2026,
                batch=scope_healthy.batch,
                admission_type=AdmissionType.GENERAL,
                metric_type=MetricType.CUTOFF_SCORE,
                raw_value="621",
                numeric_min=621.0,
                numeric_max=621.0,
                score_full_mark=640.0,
                score_basis=ScoreBasis.WITH_PE,
                content_fingerprint=f"seedgxyzl2sample{idx}distinct{idx * 91}",
                origin_cluster_key=f"seed-cluster-gxyz-{idx}",
            )
            for idx in range(1, 6)
        ],
        commit=False,
    )
    gxyz_fact = await cal_service.calibrate_scope(
        scope_healthy, context=ctx_2026, fact_version="seed_v1", commit=False
    )
    assert gxyz_fact.confidence_grade == ConfidenceGrade.B_HIGH.value

    await session.commit()
    return {
        "legacy_fact_id": legacy_fact.id,
        "tyz_before_grade": tyz_fact.confidence_grade,
        "gxyz_before_grade": gxyz_fact.confidence_grade,
    }


# ---------------------------------------------------------------------------
# 1. Pure Unit Tests: Priority Ordering, Query Generation, Platform Detection & Search Adapters
# ---------------------------------------------------------------------------


def test_gap_priority_ordering_query_generation_and_platform_detection():
    """Verify exact gap priority order (zero-2026 -> single-source -> severe-conflict -> needs-L2),
    Xi'an 2026 640-point query format, and URL-based platform identification."""
    items = [
        {
            "school_code": "010430",
            "school_name": "西安高新第一中学",
            "campus": "本部",
            "batch": "第一批次",
            "reference_year": 2026,
            "admission_type": "统招",
            "primary_gap_type": "healthy",
            "gap_types": ["healthy"],
            "priority_level": "OK",
            "priority_score": 0,
            "effective_independent_samples": 15.0,
            "conflict_status": ConflictStatus.CONSISTENT.value,
            "effective_status": EffectiveStatus.ACTIVE.value,
        },
        {
            "school_code": "010118",
            "school_name": "西安市铁一中学",
            "campus": "本部",
            "batch": "第一批次",
            "reference_year": 2026,
            "admission_type": "统招",
            "primary_gap_type": "below_b_threshold",
            "gap_types": ["below_b_threshold"],
            "priority_level": "P2",
            "priority_score": 58,
            "effective_independent_samples": 3.0,
            "conflict_status": ConflictStatus.CONSISTENT.value,
            "effective_status": EffectiveStatus.ACTIVE.value,
        },
        {
            "school_code": "010105",
            "school_name": "西安市第六中学",
            "campus": "本部",
            "batch": "第二批次",
            "reference_year": 2026,
            "admission_type": "统招",
            "primary_gap_type": "conflict_or_outlier",
            "gap_types": ["conflict_or_outlier", "below_b_threshold"],
            "priority_level": "P0",
            "priority_score": 90,
            "effective_independent_samples": 2.0,
            "conflict_status": ConflictStatus.MAJOR_CONFLICT.value,
            "effective_status": EffectiveStatus.DOWNGRADED.value,
        },
        {
            "school_code": "010313",
            "school_name": "西安市庆安高级中学",
            "campus": "本部",
            "batch": "第二批次",
            "reference_year": 2026,
            "admission_type": "统招",
            "primary_gap_type": "single_source",
            "gap_types": ["single_source", "below_b_threshold"],
            "priority_level": "P1",
            "priority_score": 74,
            "effective_independent_samples": 1.0,
            "conflict_status": ConflictStatus.INSUFFICIENT.value,
            "effective_status": EffectiveStatus.ACTIVE.value,
        },
        {
            "school_code": "010312",
            "school_name": "西安市远东第一中学",
            "campus": "本部",
            "batch": "第二批次",
            "reference_year": 2026,
            "admission_type": "统招",
            "primary_gap_type": "no_2026_evidence",
            "gap_types": ["no_2026_evidence", "below_b_threshold"],
            "priority_level": "P0",
            "priority_score": 95,
            "effective_independent_samples": 0.0,
            "conflict_status": ConflictStatus.INSUFFICIENT.value,
            "effective_status": EffectiveStatus.ACTIVE.value,
        },
    ]

    ordered = select_priority_gap_schools(items, max_schools=10)
    assert [s["school_name"] for s in ordered] == [
        "西安市远东第一中学",  # 1. zero-2026-evidence
        "西安市庆安高级中学",  # 2. single-source
        "西安市第六中学",      # 3. severe-conflict
        "西安市铁一中学",      # 4. needs-L2
    ]
    assert [s["_radar_bucket"] for s in ordered] == [
        "no_2026_evidence",
        "single_source",
        "severe_conflict",
        "needs_l2",
    ]

    q = build_school_search_query(ordered[0])
    assert "西安" in q and "2026年中考" in q and "西安市远东第一中学" in q and "640分制" in q

    # Platform detection
    assert detect_source_platform("https://mp.weixin.qq.com/s/abcdef") == "wechat_mp"
    assert detect_source_platform("https://zhuanlan.zhihu.com/p/123456") == "zhihu"
    assert detect_source_platform("https://www.xiaohongshu.com/explore/abc") == "xiaohongshu"
    assert detect_source_platform("https://edu.xa.gov.cn/xwzx/1.html") == "xian_edu_official"
    assert detect_source_platform("https://xa.bendibao.com/edu/20260715/1.shtml") == "web_public"


def test_pluggable_search_adapters_bocha_tavily_serper_offline_parsing():
    """Verify Bocha, Tavily, and Serper HTTP adapters parse real response schemas offline."""

    async def _run():
        def bocha_handler(request: httpx.Request) -> httpx.Response:
            assert request.headers["authorization"] == "Bearer bocha-test-key"
            body = json.loads(request.content.decode())
            assert body["summary"] is True and body["count"] == 3
            return httpx.Response(
                200,
                json={
                    "code": 200,
                    "data": {
                        "webPages": {
                            "value": [
                                {
                                    "name": "2026年西安远东一中统招线",
                                    "url": "https://mp.weixin.qq.com/s/bocha-yd1z",
                                    "snippet": "2026年西安市远东第一中学统招分数线568分。",
                                    "summary": "2026年西安中考640分制，西安市远东第一中学统招线568分。",
                                    "siteName": "西安升学观察",
                                    "datePublished": "2026-07-16T08:00:00Z",
                                }
                            ]
                        }
                    },
                },
            )

        bocha = BochaSearchClient("bocha-test-key", transport=httpx.MockTransport(bocha_handler))
        b_hits = await bocha.search("西安 2026年中考 西安市远东第一中学", max_results=3)
        assert len(b_hits) == 1
        assert b_hits[0].url == "https://mp.weixin.qq.com/s/bocha-yd1z"
        assert "568分" in (b_hits[0].content or "")
        assert b_hits[0].provider == "bocha"

        def tavily_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode())
            assert body["api_key"] == "tavily-test-key"
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "2026西安中考知乎实录",
                            "url": "https://zhuanlan.zhihu.com/p/20260718",
                            "content": "2026年西安市庆安高级中学统招线572分",
                            "raw_content": "2026年西安中考（640分制）庆安高级中学统招分数线572分。",
                            "published_date": "2026-07-18",
                        }
                    ]
                },
            )

        tavily = TavilySearchClient("tavily-test-key", transport=httpx.MockTransport(tavily_handler))
        t_hits = await tavily.search("西安 2026年中考 西安市庆安高级中学", max_results=3)
        assert len(t_hits) == 1
        assert t_hits[0].url == "https://zhuanlan.zhihu.com/p/20260718"
        assert t_hits[0].provider == "tavily"

        def serper_handler(request: httpx.Request) -> httpx.Response:
            assert request.headers["x-api-key"] == "serper-test-key"
            body = json.loads(request.content.decode())
            assert body["gl"] == "cn" and body["hl"] == "zh-cn"
            return httpx.Response(
                200,
                json={
                    "organic": [
                        {
                            "title": "西安2026中考分数线汇总",
                            "link": "https://xa.bendibao.com/edu/20260720/cutoffs.shtml",
                            "snippet": "2026年西安市铁一中学统招分数线618分（640分制）。",
                            "date": "2026-07-20",
                        }
                    ]
                },
            )

        serper = SerperSearchClient("serper-test-key", transport=httpx.MockTransport(serper_handler))
        s_hits = await serper.search("西安 2026年中考 西安市铁一中学", max_results=3)
        assert len(s_hits) == 1
        assert s_hits[0].url == "https://xa.bendibao.com/edu/20260720/cutoffs.shtml"
        assert s_hits[0].provider == "serper"

        # Factory unconfigured checks
        c_disabled, reason_disabled = build_public_search_client(PublicSearchRadarConfig(provider="disabled"))
        assert c_disabled is None and reason_disabled and "disabled" in reason_disabled
        c_nokey, reason_nokey = build_public_search_client(
            PublicSearchRadarConfig(provider="bocha", api_key=None)
        )
        assert c_nokey is None and reason_nokey and "PUBLIC_SEARCH_API_KEY" in reason_nokey

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 2. Unconfigured Graceful Skip (DataService.run_collection_job & scheduler.run_due_jobs)
# ---------------------------------------------------------------------------


def test_unconfigured_api_key_gracefully_skips_without_crashing_scheduler(tmp_path, monkeypatch):
    """When provider=disabled or API key is missing, run_collection_job & scheduler gracefully
    record `skipped_unconfigured` with an explicit reason and zero crashes."""
    monkeypatch.setattr(settings, "public_search_provider", "bocha")
    monkeypatch.setattr(settings, "public_search_api_key", None)

    async def _run():
        db_file, engine, factory = await _init_isolated_db(tmp_path, "radar_unconfigured.db")
        try:
            async with factory() as session:
                await _seed_gap_radar_fixture(session)
                service = DataService(session)
                job = await service.create_collection_job(
                    CollectionJobCreate(
                        name="西安2026公开搜索定时雷达",
                        target_url="https://nextpath.top/ops/gap-radar",
                        collection_type=PUBLIC_SEARCH_RADAR_COLLECTION_TYPE,
                        region="西安",
                        data_type="admission",
                        interval_minutes=720,
                        timeout_seconds=20,
                        is_active=True,
                    )
                )

                before_raw = await session.scalar(select(func.count(RawAdmissionEvidence.id)))
                before_facts = await session.scalar(select(func.count(DataFact.id)))

                # 1. Direct execution via DataService.run_collection_job
                ingestion = await service.run_collection_job(
                    job.id, "data-scheduler", trigger_type="scheduled"
                )
                assert ingestion.status == "skipped_unconfigured"
                assert ingestion.ingestion_type == PUBLIC_SEARCH_RADAR_COLLECTION_TYPE
                assert ingestion.error_message and "PUBLIC_SEARCH_API_KEY" in ingestion.error_message

                runs = await service.list_collection_runs(job_id=job.id)
                assert len(runs) == 1
                assert runs[0].status == "skipped_unconfigured"
                assert runs[0].item_count == 0
                assert runs[0].changed_count == 0
                assert runs[0].error_message and "PUBLIC_SEARCH_API_KEY" in runs[0].error_message

                detail = await service.collection_run_detail(runs[0].id)
                assert len(detail.steps) == 1
                assert detail.steps[0].step_name == PUBLIC_SEARCH_RADAR_COLLECTION_TYPE
                assert detail.steps[0].status == "skipped_unconfigured"
                assert detail.steps[0].output_payload["status"] == "skipped_unconfigured"

                refreshed_job = await session.get(CollectionJob, job.id)
                assert refreshed_job is not None
                assert refreshed_job.last_status == "skipped_unconfigured"
                assert refreshed_job.last_run_at is not None

                # Zero side effects on raw_admission_evidence and legacy data_facts
                assert await session.scalar(select(func.count(RawAdmissionEvidence.id))) == before_raw
                assert await session.scalar(select(func.count(DataFact.id))) == before_facts

                # 2. Verify scheduler.run_due_jobs() handles disabled provider cleanly too
                monkeypatch.setattr(settings, "public_search_provider", "disabled")
                refreshed_job.last_run_at = None
                await session.commit()

            monkeypatch.setattr(scheduler_worker, "SessionLocal", factory)
            executed = await scheduler_worker.run_due_jobs()
            assert executed == 1

            async with factory() as session:
                runs_after = await DataService(session).list_collection_runs(job_id=job.id)
                assert len(runs_after) == 2
                assert runs_after[0].status == "skipped_unconfigured"
                assert runs_after[0].error_message and "disabled" in runs_after[0].error_message
        finally:
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 3. End-to-End Mock Search -> DataService.run_collection_job -> P1/P2 Tables + C->B Promotion + Idempotency
# ---------------------------------------------------------------------------


def test_public_search_radar_end_to_end_recalibration_promotion_and_idempotency(tmp_path):
    """Verify full fused pipeline:
    gap_radar -> Mock search -> SocialPostInput -> commit_social_import -> 5-step recalibration
    (including C_medium -> B_high promotion) -> collection_runs summary -> legacy data_facts untouched
    -> second run strictly idempotent (zero duplicate rows)."""

    async def _run():
        db_file, engine, factory = await _init_isolated_db(tmp_path, "radar_e2e.db")
        try:
            async with factory() as session:
                await _seed_gap_radar_fixture(session)
                service = DataService(session)
                job = await service.create_collection_job(
                    CollectionJobCreate(
                        name="西安2026缺口校公开搜索雷达",
                        target_url="https://nextpath.top/ops/gap-radar",
                        collection_type=PUBLIC_SEARCH_RADAR_COLLECTION_TYPE,
                        region="西安",
                        data_type="admission",
                        interval_minutes=720,
                        timeout_seconds=20,
                        is_active=True,
                    )
                )

            # Snapshot ALL non-evidence, non-scheduler tables BEFORE running radar.
            scheduler_and_evidence_tables = {
                "raw_admission_evidence",
                "calibrated_admission_fact",
                "collection_jobs",
                "collection_runs",
                "processing_steps",
                "data_ingestions",
            }
            before_other_tables = _table_row_counts(db_file, exclude=scheduler_and_evidence_tables)
            assert before_other_tables["data_facts"] == 1
            assert before_other_tables["data_evidence"] == 0

            mock_client = MockPublicSearchClient(
                responses_by_school={
                    "西安市远东第一中学": [
                        PublicSearchHit(
                            title="2026年西安城六区普高统招线汇总",
                            url="https://mp.weixin.qq.com/s/xian-2026-yd1z-01",
                            snippet="2026年西安中考640分制，西安市远东第一中学统招分数线568分。",
                            site_name="西安升学早知道",
                        ),
                    ],
                    "西安市庆安高级中学": [
                        PublicSearchHit(
                            title="2026西安中考录取线家长交流",
                            url="https://zhuanlan.zhihu.com/p/2026071901",
                            snippet="2026年西安市庆安高级中学统招分数线572分（640分制）。",
                            site_name="知乎",
                        ),
                    ],
                    "西安市第六中学": [
                        PublicSearchHit(
                            title="2026年西安市第六中学统招实录",
                            url="https://xa.bendibao.com/edu/20260719/6z.shtml",
                            snippet="2026年西安市第六中学统招分数线570分。",
                            site_name="西安本地宝",
                        ),
                    ],
                    "西安市铁一中学": [
                        # 2 new multi-platform L2 primary-artifact posts on top of 3 seeded L2 clusters
                        # -> 5 L2 clusters across >=2 platforms -> promotes C_medium -> B_high!
                        PublicSearchHit(
                            title="2026西安铁一中录取通知书实拍",
                            url="https://mp.weixin.qq.com/s/tyz-2026-l2-artifact-1",
                            snippet="2026年西安市铁一中学统招分数线621分，附官方录取通知截图核验。",
                            site_name="西安本地家长圈",
                            has_primary_artifact=True,
                        ),
                        PublicSearchHit(
                            title="2026年铁一中本部录取线复核",
                            url="https://zhuanlan.zhihu.com/p/2026072099",
                            snippet="2026年西安市铁一中学统招线621分，已核对录取结果截图。",
                            site_name="知乎家长实录",
                            has_primary_artifact=True,
                        ),
                    ],
                }
            )

            # Run #1 via DataService.run_collection_job
            async with factory() as session:
                service = DataService(session, public_search_client=mock_client)
                before_raw_count = await session.scalar(select(func.count(RawAdmissionEvidence.id)))

                ingestion_1 = await service.run_collection_job(
                    job.id,
                    "data-scheduler",
                    trigger_type="scheduled",
                    radar_config=PublicSearchRadarConfig(
                        provider="bocha",
                        api_key="mock-unused",
                        max_schools_per_run=5,
                        max_results_per_school=5,
                        extract_mode="rule",
                    ),
                    repo_root=REPO_ROOT,
                )

                assert ingestion_1.status == "succeeded"
                summary_1 = json.loads(ingestion_1.extraction_text or "{}")
                assert summary_1["scanned_schools_count"] == 4  # healthy 高新一中 excluded!
                assert summary_1["search_results_count"] == 5
                assert summary_1["inserted_valid_count"] == 5
                assert summary_1["duplicate_skipped_count"] == 0
                assert summary_1["intercepted_count"] == 0
                assert "西安市铁一中学" in summary_1["promoted_to_b_high_schools"]
                assert summary_1["tables_touched_by_evidence_import"] == [
                    "raw_admission_evidence",
                    "calibrated_admission_fact",
                ]

                # Confirm priority scan order: zero-2026 -> single-source -> severe-conflict -> needs-L2
                assert [s["school_name"] for s in summary_1["scanned_schools"]] == [
                    "西安市远东第一中学",
                    "西安市庆安高级中学",
                    "西安市第六中学",
                    "西安市铁一中学",
                ]
                assert all("西安高新第一中学" not in q for q in mock_client.recorded_queries)

                # Verify raw_admission_evidence rows preserved real source_url & detected platform
                after_raw_count = await session.scalar(select(func.count(RawAdmissionEvidence.id)))
                assert after_raw_count == before_raw_count + 5

                new_rows = list(
                    (
                        await session.execute(
                            select(RawAdmissionEvidence).where(
                                RawAdmissionEvidence.source_post_id.like("radar-%")
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert len(new_rows) == 5
                platforms_seen = {r.source_platform for r in new_rows}
                assert {"wechat_mp", "zhihu", "web_public"} <= platforms_seen
                assert all(r.source_url and r.source_url.startswith("https://") for r in new_rows)

                # Verify 5-step recalibration promoted 西安市铁一中学 from C_medium -> B_high!
                tyz_active = (
                    await session.execute(
                        select(CalibratedAdmissionFact).where(
                            CalibratedAdmissionFact.school_code == "010118",
                            CalibratedAdmissionFact.reference_year == 2026,
                            CalibratedAdmissionFact.effective_status != EffectiveStatus.SUPERSEDED.value,
                        )
                    )
                ).scalars().one()
                assert tyz_active.confidence_grade == ConfidenceGrade.B_HIGH.value
                assert tyz_active.can_serve_as_safety_anchor is True

                # Verify zero-2026 school (远东一中) now has active calibrated fact with 2026 evidence
                yd_active = (
                    await session.execute(
                        select(CalibratedAdmissionFact).where(
                            CalibratedAdmissionFact.school_code == "010312",
                            CalibratedAdmissionFact.reference_year == 2026,
                            CalibratedAdmissionFact.effective_status != EffectiveStatus.SUPERSEDED.value,
                        )
                    )
                ).scalars().one()
                assert yd_active.raw_post_count == 1
                assert yd_active.interval_low is not None and yd_active.interval_high is not None
                assert yd_active.interval_low <= 568.0 <= yd_active.interval_high

                # Verify collection_runs & processing_steps persisted summary accurately
                runs_1 = await service.list_collection_runs(job_id=job.id)
                assert len(runs_1) == 1
                assert runs_1[0].status == "succeeded"
                assert runs_1[0].item_count == 5
                assert runs_1[0].changed_count == 5
                detail_1 = await service.collection_run_detail(runs_1[0].id)
                assert detail_1.steps[0].output_payload["promoted_to_b_high_schools"] == ["西安市铁一中学"]

                refreshed_job = await session.get(CollectionJob, job.id)
                assert refreshed_job is not None
                assert refreshed_job.last_status == "succeeded"
                assert "西安市铁一中学" in (refreshed_job.last_message or "")

                fact_count_after_run1 = await session.scalar(select(func.count(CalibratedAdmissionFact.id)))

            # Confirm EVERY other business table (including legacy data_facts & data_evidence) had ZERO edits!
            after_other_tables = _table_row_counts(db_file, exclude=scheduler_and_evidence_tables)
            assert after_other_tables == before_other_tables

            # Run #2 with identical mock results -> strictly idempotent (zero duplicate rows, zero fact churn!)
            async with factory() as session:
                service = DataService(session, public_search_client=mock_client)
                ingestion_2 = await service.run_collection_job(
                    job.id,
                    "data-scheduler",
                    trigger_type="scheduled",
                    radar_config=PublicSearchRadarConfig(
                        provider="bocha",
                        api_key="mock-unused",
                        max_schools_per_run=5,
                        max_results_per_school=5,
                        extract_mode="rule",
                    ),
                    repo_root=REPO_ROOT,
                )
                assert ingestion_2.status == "unchanged"
                summary_2 = json.loads(ingestion_2.extraction_text or "{}")
                assert summary_2["inserted_total_count"] == 0
                assert summary_2["inserted_valid_count"] == 0
                assert summary_2["duplicate_skipped_count"] >= 3  # 3 remaining non-healthy schools skipped

                # Strict row-count idempotency
                assert await session.scalar(select(func.count(RawAdmissionEvidence.id))) == after_raw_count
                assert await session.scalar(select(func.count(CalibratedAdmissionFact.id))) == fact_count_after_run1
                assert await session.scalar(select(func.count(DataFact.id))) == 1
                assert await session.scalar(select(func.count(DataEvidence.id))) == 0
        finally:
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. Interception (No-URL / Incomplete / Cross-Region) & Per-School Timeout Fault Isolation
# ---------------------------------------------------------------------------


def test_intercepts_no_url_and_incomplete_and_isolates_per_school_timeout(tmp_path):
    """Verify:
      - Missing/invalid/localhost URLs are intercepted before ingestion (never treated as valid source).
      - Incomplete (no year/score) and cross-region hits are intercepted cleanly.
      - Network timeout on one school is recorded as partial_failed without blocking remaining schools."""

    async def _run():
        db_file, engine, factory = await _init_isolated_db(tmp_path, "radar_fault_isolation.db")
        try:
            async with factory() as session:
                await _seed_gap_radar_fixture(session)
                service = DataService(session)
                job = await service.create_collection_job(
                    CollectionJobCreate(
                        name="西安2026容错与拦截验证雷达",
                        target_url="https://nextpath.top/ops/gap-radar",
                        collection_type=PUBLIC_SEARCH_RADAR_COLLECTION_TYPE,
                        region="西安",
                        data_type="admission",
                        is_active=True,
                    )
                )

            mock_client = MockPublicSearchClient(
                errors_by_school={
                    # School #1 (highest priority zero-2026) times out!
                    "西安市远东第一中学": httpx.ReadTimeout("simulated search API read timeout"),
                },
                responses_by_school={
                    # School #2 (single-source) returns mix of no-URL, localhost-URL, incomplete, cross-region & 1 valid hit
                    "西安市庆安高级中学": [
                        PublicSearchHit(
                            title="无URL摘要1",
                            url=None,
                            snippet="2026年西安市庆安高级中学统招分数线575分。",
                        ),
                        PublicSearchHit(
                            title="空URL摘要2",
                            url="   ",
                            snippet="2026年西安市庆安高级中学统招分数线576分。",
                        ),
                        PublicSearchHit(
                            title="内网非法URL",
                            url="http://127.0.0.1:8080/internal-leak",
                            snippet="2026年西安市庆安高级中学统招分数线577分。",
                        ),
                        PublicSearchHit(
                            title="残缺内容缺分数",
                            url="https://zhuanlan.zhihu.com/p/incomplete-qa-01",
                            snippet="西安市庆安高级中学教学质量挺不错的，大家怎么看？",
                        ),
                        PublicSearchHit(
                            title="跨省外地学校",
                            url="https://mp.weixin.qq.com/s/chengdu-qizhong-2026",
                            snippet="2026年成都七中统招分数线635分。",
                        ),
                        PublicSearchHit(
                            title="2026西安庆安高级中学统招线真实报道",
                            url="https://mp.weixin.qq.com/s/valid-qingan-2026-573",
                            snippet="2026年西安市庆安高级中学统招分数线573分（640分制）。",
                            site_name="西安中招参考",
                        ),
                    ],
                    # School #3 (severe-conflict) still runs despite School #1 timeout!
                    "西安市第六中学": [
                        PublicSearchHit(
                            title="2026西安市第六中学统招实录",
                            url="https://xa.bendibao.com/edu/20260722/6z-valid.shtml",
                            snippet="2026年西安市第六中学统招分数线571分。",
                        ),
                    ],
                },
            )

            async with factory() as session:
                service = DataService(session, public_search_client=mock_client)
                before_raw = await session.scalar(select(func.count(RawAdmissionEvidence.id)))

                ingestion = await service.run_collection_job(
                    job.id,
                    "data-scheduler",
                    trigger_type="scheduled",
                    radar_config=PublicSearchRadarConfig(
                        provider="tavily",
                        api_key="mock-unused",
                        max_schools_per_run=3,
                        max_results_per_school=10,
                        extract_mode="rule",
                    ),
                    repo_root=REPO_ROOT,
                )

                assert ingestion.status == "partial_failed"
                summary = json.loads(ingestion.extraction_text or "{}")

                # School #1 timed out, yet Schools #2 and #3 were still scanned and ingested!
                assert summary["scanned_schools_count"] == 3
                assert summary["school_errors_count"] == 1
                assert summary["school_errors"][0]["school_name"] == "西安市远东第一中学"
                assert summary["school_errors"][0]["error_type"] == "ReadTimeout"

                # 3 bad/missing URLs + 1 incomplete + 1 cross-region intercepted; only 2 valid hits persisted!
                assert summary["intercepted_no_url_count"] == 3
                assert summary["intercepted_breakdown"]["missing_or_invalid_url"] == 3
                assert summary["intercepted_breakdown"]["rejected_incomplete"] >= 1
                assert summary["intercepted_breakdown"]["rejected_cross_region"] >= 1
                assert summary["intercepted_count"] >= 5
                assert summary["inserted_valid_count"] == 2
                assert summary["inserted_total_count"] == 2

                # Verify ONLY the 2 valid URL-backed rows entered raw_admission_evidence
                after_raw = await session.scalar(select(func.count(RawAdmissionEvidence.id)))
                assert after_raw == before_raw + 2
                radar_rows = list(
                    (
                        await session.execute(
                            select(RawAdmissionEvidence).where(
                                RawAdmissionEvidence.source_post_id.like("radar-%")
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert {r.source_url for r in radar_rows} == {
                    "https://mp.weixin.qq.com/s/valid-qingan-2026-573",
                    "https://xa.bendibao.com/edu/20260722/6z-valid.shtml",
                }

                # Verify CollectionRun recorded partial_failed accurately & legacy data_facts untouched
                runs = await service.list_collection_runs(job_id=job.id)
                assert len(runs) == 1
                assert runs[0].status == "partial_failed"
                assert runs[0].changed_count == 2
                assert runs[0].error_message and "ReadTimeout" in runs[0].error_message
                assert await session.scalar(select(func.count(DataFact.id))) == 1
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_title_school_with_score_only_snippet_and_job_hint_overrides(tmp_path):
    """Verify title+snippet merging when school name is only in title, and safe job extraction_hint overrides."""

    async def _run():
        db_file, engine, factory = await _init_isolated_db(tmp_path, "radar_overrides.db")
        try:
            async with factory() as session:
                await _seed_gap_radar_fixture(session)
                service = DataService(session)
                job = await service.create_collection_job(
                    CollectionJobCreate(
                        name="莲湖区定向公开搜索雷达",
                        target_url="https://nextpath.top/ops/gap-radar",
                        collection_type=PUBLIC_SEARCH_RADAR_COLLECTION_TYPE,
                        region="西安",
                        data_type="admission",
                        # Include both safe overrides and an unsafe api_key attempt that must be ignored
                        extraction_hint=json.dumps(
                            {
                                "district": "莲湖区",
                                "max_schools_per_run": 1,
                                "api_key": "injected-secret-must-be-ignored",
                                "provider": "bocha",
                            },
                            ensure_ascii=False,
                        ),
                        is_active=True,
                    )
                )

            mock_client = MockPublicSearchClient(
                responses_by_school={
                    "西安市远东第一中学": [
                        PublicSearchHit(
                            # School name ONLY appears in title; score appears in snippet
                            title="2026年西安市远东第一中学统招录取分数线公布",
                            url="https://xa.bendibao.com/edu/20260725/yd1z-title-only.shtml",
                            snippet="2026年统招分数线为569分（640分制），供考生参考。",
                        )
                    ]
                }
            )

            async with factory() as session:
                service = DataService(session, public_search_client=mock_client)
                ingestion = await service.run_collection_job(
                    job.id,
                    "data-scheduler",
                    trigger_type="scheduled",
                    repo_root=REPO_ROOT,
                )
                assert ingestion.status == "succeeded"
                summary = json.loads(ingestion.extraction_text or "{}")
                assert summary["scanned_schools_count"] == 1
                assert summary["scanned_schools"][0]["school_name"] == "西安市远东第一中学"
                assert summary["inserted_valid_count"] == 1
                assert summary["intercepted_count"] == 0

                # Also verify invalid/localhost target_url is rejected when creating radar job
                with pytest.raises(ValueError):
                    await service.create_collection_job(
                        CollectionJobCreate(
                            name="非法本地雷达地址",
                            target_url="http://127.0.0.1:9000/radar",
                            collection_type=PUBLIC_SEARCH_RADAR_COLLECTION_TYPE,
                        )
                    )
        finally:
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 5. DeepSeek Review Blocker Regressions (B1 Rollback MissingGreenlet & B2 Poison-Pill URL/Hit)
# ---------------------------------------------------------------------------


def test_b1_commit_social_import_rollback_records_failed_run_without_missing_greenlet(
    tmp_path, monkeypatch
):
    """B1 regression: when commit_social_import / calibrate_scope raises and rolls back the session,
    DataService._run_public_search_radar_job must NOT hit MissingGreenlet on expired ORM instances;
    it must persist the failed CollectionRun, ProcessingStep, job.last_*, and surface the root error."""

    async def _run():
        db_file, engine, factory = await _init_isolated_db(tmp_path, "radar_b1_rollback.db")
        try:
            async with factory() as session:
                await _seed_gap_radar_fixture(session)
                service = DataService(session)
                job = await service.create_collection_job(
                    CollectionJobCreate(
                        name="西安2026回滚容错测试雷达",
                        target_url="https://nextpath.top/ops/gap-radar",
                        collection_type=PUBLIC_SEARCH_RADAR_COLLECTION_TYPE,
                        region="西安",
                        data_type="admission",
                        is_active=True,
                    )
                )

            mock_client = MockPublicSearchClient(
                responses_by_school={
                    "西安市远东第一中学": [
                        PublicSearchHit(
                            title="2026年西安市远东第一中学统招线",
                            url="https://mp.weixin.qq.com/s/b1-trigger-rollback-1",
                            snippet="2026年西安中考640分制，西安市远东第一中学统招分数线568分。",
                        )
                    ]
                }
            )

            async def _boom(*args, **kwargs):
                raise RuntimeError("simulated calibration engine failure")

            monkeypatch.setattr(EvidenceCalibrationService, "calibrate_scope", _boom)

            async with factory() as session:
                before_raw = await session.scalar(select(func.count(RawAdmissionEvidence.id)))
                service = DataService(session, public_search_client=mock_client)

                with pytest.raises(HTTPException) as exc_info:
                    await service.run_collection_job(
                        job.id,
                        "data-scheduler",
                        trigger_type="scheduled",
                        radar_config=PublicSearchRadarConfig(
                            provider="bocha",
                            api_key="mock-unused",
                            max_schools_per_run=1,
                            max_results_per_school=3,
                            extract_mode="rule",
                        ),
                        repo_root=REPO_ROOT,
                    )

                # Root cause surfaced (NOT MissingGreenlet!)
                assert exc_info.value.status_code == 422
                assert "simulated calibration engine failure" in str(exc_info.value.detail)

                # Atomicity preserved: raw evidence rolled back cleanly
                assert await session.scalar(select(func.count(RawAdmissionEvidence.id))) == before_raw

                # Failed run, processing step, and job.last_* persisted cleanly!
                runs = await service.list_collection_runs(job_id=job.id)
                assert len(runs) == 1
                assert runs[0].status == "failed"
                assert runs[0].error_message and "simulated calibration engine failure" in runs[0].error_message

                detail = await service.collection_run_detail(runs[0].id)
                assert len(detail.steps) == 1
                assert detail.steps[0].step_name == PUBLIC_SEARCH_RADAR_COLLECTION_TYPE
                assert detail.steps[0].status == "failed"
                assert detail.steps[0].error_message and "simulated calibration engine failure" in detail.steps[0].error_message

                refreshed_job = await session.get(CollectionJob, job.id)
                assert refreshed_job is not None
                assert refreshed_job.last_status == "failed"
                assert refreshed_job.last_run_at is not None
                assert refreshed_job.last_message and "simulated calibration engine failure" in refreshed_job.last_message

                # Second consecutive failure opens OperationAlert cleanly without MissingGreenlet
                with pytest.raises(HTTPException) as exc_info_2:
                    await service.run_collection_job(
                        job.id,
                        "data-scheduler",
                        trigger_type="scheduled",
                        radar_config=PublicSearchRadarConfig(
                            provider="bocha",
                            api_key="mock-unused",
                            max_schools_per_run=1,
                            max_results_per_school=3,
                            extract_mode="rule",
                        ),
                        repo_root=REPO_ROOT,
                    )
                assert "simulated calibration engine failure" in str(exc_info_2.value.detail)
                alerts = list(
                    (
                        await session.execute(
                            select(OperationAlert).where(
                                OperationAlert.job_id == job.id,
                                OperationAlert.alert_type == "collection_failed",
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert len(alerts) == 1
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_b2_overlong_and_malformed_urls_or_hits_are_isolated_without_poisoning_batch(tmp_path):
    """B2 + N2 regression: an overlong (>1024 char) URL, whitespace/trailing-dot localhost URL,
    malformed hit payload, or unexpected client exception must be skipped & counted per item/school
    without poisoning other hits or remaining schools in the same batch."""

    async def _run():
        db_file, engine, factory = await _init_isolated_db(tmp_path, "radar_b2_poison_url.db")
        try:
            async with factory() as session:
                await _seed_gap_radar_fixture(session)
                service = DataService(session)
                job = await service.create_collection_job(
                    CollectionJobCreate(
                        name="西安2026毒丸URL隔离测试雷达",
                        target_url="https://nextpath.top/ops/gap-radar",
                        collection_type=PUBLIC_SEARCH_RADAR_COLLECTION_TYPE,
                        region="西安",
                        data_type="admission",
                        is_active=True,
                    )
                )

                # Verify N2 target_url hardening on trailing-dot localhost/loopback & whitespace URLs
                for bad_target in (
                    "https://localhost./ops/gap-radar",
                    "http://127.0.0.1./ops/gap-radar",
                    "https://exa mple.com/ops/gap-radar",
                    "https://example.com/ops/" + "x" * 1050,
                ):
                    with pytest.raises(ValueError):
                        await service.create_collection_job(
                            CollectionJobCreate(
                                name="非法目标地址",
                                target_url=bad_target,
                                collection_type=PUBLIC_SEARCH_RADAR_COLLECTION_TYPE,
                            )
                        )

            overlong_url = "https://example.com/news/2026?" + "a" * 1100
            assert len(overlong_url) > 1024

            class PoisonBatchSearchClient:
                provider_name = "mock_poison"

                async def search(
                    self,
                    query: str,
                    *,
                    max_results: int = 10,
                    timeout_seconds: float = 20.0,
                ):
                    if "西安市远东第一中学" in query:
                        return [
                            # Poison pill #1: >1024 char URL
                            PublicSearchHit(
                                title="超长跟踪参数URL",
                                url=overlong_url,
                                snippet="2026年西安市远东第一中学统招分数线568分。",
                            ),
                            # Poison pill #2-4: trailing-dot localhost, whitespace, newline URLs
                            PublicSearchHit(
                                title="尾点localhost",
                                url="https://localhost./leak",
                                snippet="2026年西安市远东第一中学统招分数线568分。",
                            ),
                            PublicSearchHit(
                                title="含空格URL",
                                url="https://exa mple.com/news/2026",
                                snippet="2026年西安市远东第一中学统招分数线568分。",
                            ),
                            PublicSearchHit(
                                title="含换行URL",
                                url="https://example.com/news\n2026",
                                snippet="2026年西安市远东第一中学统招分数线568分。",
                            ),
                            # Poison pill #5: malformed non-PublicSearchHit object
                            {"url": 12345, "title": object()},
                            # Valid hit for the SAME school must still succeed!
                            PublicSearchHit(
                                title="2026年西安市远东第一中学统招线实录",
                                url="https://mp.weixin.qq.com/s/b2-valid-yd1z-568",
                                snippet="2026年西安中考640分制，西安市远东第一中学统招分数线568分。",
                            ),
                        ]
                    if "西安市庆安高级中学" in query:
                        return [
                            PublicSearchHit(
                                title="2026西安庆安高级中学统招分数线",
                                url="https://zhuanlan.zhihu.com/p/b2-valid-qingan-573",
                                snippet="2026年西安市庆安高级中学统招分数线573分（640分制）。",
                            )
                        ]
                    if "西安市第六中学" in query:
                        raise TypeError("unexpected malformed client payload shape")
                    return []

            async with factory() as session:
                before_raw = await session.scalar(select(func.count(RawAdmissionEvidence.id)))
                service = DataService(session, public_search_client=PoisonBatchSearchClient())

                ingestion = await service.run_collection_job(
                    job.id,
                    "data-scheduler",
                    trigger_type="scheduled",
                    radar_config=PublicSearchRadarConfig(
                        provider="bocha",
                        api_key="mock-unused",
                        max_schools_per_run=3,
                        max_results_per_school=10,
                        extract_mode="rule",
                    ),
                    repo_root=REPO_ROOT,
                )

                assert ingestion.status == "partial_failed"
                summary = json.loads(ingestion.extraction_text or "{}")
                assert summary["scanned_schools_count"] == 3
                assert summary["inserted_valid_count"] == 2
                assert summary["intercepted_breakdown"]["url_too_long"] == 1
                assert summary["intercepted_breakdown"]["missing_or_invalid_url"] == 3
                assert summary["intercepted_breakdown"]["invalid_hit"] == 1
                assert summary["school_errors_count"] == 1
                assert summary["school_errors"][0]["school_name"] == "西安市第六中学"
                assert summary["school_errors"][0]["error_type"] == "TypeError"

                # Both valid hits (same school + next school) persisted; zero poison rows persisted!
                after_raw = await session.scalar(select(func.count(RawAdmissionEvidence.id)))
                assert after_raw == before_raw + 2
                radar_rows = list(
                    (
                        await session.execute(
                            select(RawAdmissionEvidence).where(
                                RawAdmissionEvidence.source_post_id.like("radar-%")
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert {r.source_url for r in radar_rows} == {
                    "https://mp.weixin.qq.com/s/b2-valid-yd1z-568",
                    "https://zhuanlan.zhihu.com/p/b2-valid-qingan-573",
                }
        finally:
            await engine.dispose()

    asyncio.run(_run())

