"""Isolated storage, repository, service, and Alembic round-trip tests for P1-1."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.domain.models import Base, CalibratedAdmissionFact, DataRelease, RawAdmissionEvidence
from app.services.evidence_calibration import (
    AdmissionType,
    AuthorType,
    CalibrationScope,
    ConfidenceGrade,
    ConflictStatus,
    CrossValidationContext,
    EffectiveStatus,
    EvidenceCalibrationRepository,
    EvidenceCalibrationService,
    EvidenceTier,
    HistoricalBaseline,
    MetricType,
    RawEvidenceCreate,
    ScoreBasis,
    ScoreRankPoint,
    ScoreRankTable,
)


def _alembic_config(db_url: str) -> Config:
    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def _get_db_state(sync_db_path: Path) -> tuple[str | None, set[str], dict[str, set[str]]]:
    engine = sa.create_engine(f"sqlite:///{sync_db_path}")
    try:
        with engine.connect() as conn:
            rev = MigrationContext.configure(conn).get_current_revision()
            inspector = sa.inspect(conn)
            tables = set(inspector.get_table_names())
            indexes = {
                t: {idx["name"] for idx in inspector.get_indexes(t)}
                for t in ("raw_admission_evidence", "calibrated_admission_fact")
                if t in tables
            }
            return rev, tables, indexes
    finally:
        engine.dispose()


def test_models_reexport_and_base_metadata_registration():
    assert "raw_admission_evidence" in Base.metadata.tables
    assert "calibrated_admission_fact" in Base.metadata.tables
    assert RawAdmissionEvidence.__tablename__ == "raw_admission_evidence"
    assert CalibratedAdmissionFact.__tablename__ == "calibrated_admission_fact"


def test_alembic_upgrade_downgrade_upgrade_roundtrip_isolated_sqlite(tmp_path: Path, monkeypatch):
    """Verify Alembic 20261227_16 upgrade head -> downgrade -1 -> upgrade head is lossless."""
    db_file = tmp_path / "alembic_roundtrip.db"
    async_url = f"sqlite+aiosqlite:///{db_file}"
    # alembic/env.py reads settings.database_url; override it strictly inside this isolated test.
    from app.core.config import settings

    monkeypatch.setattr(settings, "database_url", async_url)
    cfg = _alembic_config(async_url)

    # 1. upgrade head (20270101_17 includes P1-1 tables and P5-1 additions)
    command.upgrade(cfg, "head")
    rev1, tables1, indexes1 = _get_db_state(db_file)
    assert rev1 == "20270102_18"
    assert "raw_admission_evidence" in tables1
    assert "calibrated_admission_fact" in tables1
    assert "junior_calibration_feedback" in tables1
    assert "ix_raw_admission_evidence_scope" in indexes1["raw_admission_evidence"]
    assert "ix_calibrated_fact_scope" in indexes1["calibrated_admission_fact"]
    assert "ix_calibrated_fact_status_grade" in indexes1["calibrated_admission_fact"]

    # 2. downgrade back to 20261226_15 -> both P1-1 tables and P5-1 table cleanly dropped
    command.downgrade(cfg, "20261226_15")
    rev2, tables2, _ = _get_db_state(db_file)
    assert rev2 == "20261226_15"
    assert "raw_admission_evidence" not in tables2
    assert "calibrated_admission_fact" not in tables2
    assert "junior_calibration_feedback" not in tables2
    # Existing tables remain intact
    assert "exams" in tables2
    assert "data_facts" in tables2

    # 3. upgrade head again -> lossless recreation
    command.upgrade(cfg, "head")
    rev3, tables3, indexes3 = _get_db_state(db_file)
    assert rev3 == "20270102_18"
    assert "raw_admission_evidence" in tables3
    assert "calibrated_admission_fact" in tables3
    assert "junior_calibration_feedback" in tables3
    assert indexes3 == indexes1


@pytest.mark.asyncio
async def test_repository_idempotent_upsert_and_service_end_to_end(tmp_path: Path, monkeypatch):
    """End-to-end test: Alembic schema -> bulk ingest -> idempotent upsert -> calibrate -> audit trail."""
    db_file = tmp_path / "service_e2e.db"
    async_url = f"sqlite+aiosqlite:///{db_file}"
    from app.core.config import settings

    monkeypatch.setattr(settings, "database_url", async_url)
    await asyncio.to_thread(command.upgrade, _alembic_config(async_url), "head")

    engine = create_async_engine(async_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with session_factory() as session:
            service = EvidenceCalibrationService(session)
            repo = EvidenceCalibrationRepository(session)

            # Ingest 5 independent L2 posts + 1 extreme outlier + 1 stale repost for 西工大附中
            raw_items = [
                RawEvidenceCreate(
                    id=f"nwpu-l2-{i}",
                    publish_time=datetime(2026, 7, 25, 10, i, tzinfo=timezone.utc),
                    source_platform=platform,
                    source_post_id=f"post-nwpu-{i}",
                    author_id_hash=f"author-nwpu-{i}",
                    author_type=AuthorType.PARENT_STUDENT,
                    source_tier=EvidenceTier.L2,
                    has_primary_artifact=True,
                    city="西安",
                    admission_unit="西安城六区",
                    district="碑林区",
                    school_name="西北工业大学附属中学",
                    school_code="010101",
                    campus="",
                    reference_year=2026,
                    batch="第二批次",
                    admission_type=AdmissionType.GENERAL,
                    metric_type=MetricType.CUTOFF_SCORE,
                    raw_value=str(623.0 + i * 0.1),
                    numeric_min=623.0 + i * 0.1,
                    numeric_max=623.0 + i * 0.1,
                    score_full_mark=640.0,
                    score_basis=ScoreBasis.WITH_PE,
                )
                for i, platform in enumerate(["xiaohongshu", "wechat_mp", "douyin", "zhihu", "tieba"])
            ]
            raw_items.append(
                RawEvidenceCreate(
                    id="nwpu-outlier-1",
                    publish_time=datetime(2026, 7, 25, 11, 0, tzinfo=timezone.utc),
                    source_platform="forum",
                    source_post_id="post-nwpu-outlier",
                    author_id_hash="author-outlier",
                    author_type=AuthorType.MEDIA_VERTICAL,
                    source_tier=EvidenceTier.L3,
                    has_primary_artifact=False,
                    city="西安",
                    admission_unit="西安城六区",
                    district="碑林区",
                    school_name="西北工业大学附属中学",
                    school_code="010101",
                    campus="",
                    reference_year=2026,
                    batch="第二批次",
                    admission_type=AdmissionType.GENERAL,
                    metric_type=MetricType.CUTOFF_SCORE,
                    raw_value="604.0",
                    numeric_min=604.0,
                    numeric_max=604.0,
                    score_full_mark=640.0,
                    score_basis=ScoreBasis.WITH_PE,
                )
            )
            raw_items.append(
                RawEvidenceCreate(
                    id="nwpu-stale-1",
                    publish_time=datetime(2026, 7, 25, 11, 30, tzinfo=timezone.utc),
                    source_platform="weibo",
                    source_post_id="post-nwpu-stale",
                    author_id_hash="author-stale",
                    author_type=AuthorType.MEDIA_VERTICAL,
                    source_tier=EvidenceTier.L3,
                    has_primary_artifact=False,
                    city="西安",
                    admission_unit="西安城六区",
                    district="碑林区",
                    school_name="西北工业大学附属中学",
                    school_code="010101",
                    campus="",
                    reference_year=2026,
                    batch="第二批次",
                    admission_type=AdmissionType.GENERAL,
                    metric_type=MetricType.CUTOFF_SCORE,
                    raw_value="740.0",
                    numeric_min=740.0,
                    numeric_max=740.0,
                    score_full_mark=820.0,
                    score_basis=ScoreBasis.WITH_PE,
                )
            )

            inserted = await service.ingest_raw_evidence(raw_items)
            assert len(inserted) == 7

            # Idempotent re-ingestion by (source_platform, source_post_id, scope) does NOT duplicate rows
            duplicate_item = raw_items[0].model_copy(update={"id": "new-uuid-should-match-existing", "raw_value": "623.0-updated"})
            await service.ingest_raw_evidence([duplicate_item])
            listed = await repo.list_raw_evidence(
                admission_unit="西安城六区",
                school_code="010101",
                campus="",
                reference_year=2026,
                batch="第二批次",
                admission_type="统招",
                metric_type="cutoff_score",
            )
            assert len(listed) == 7

            # Calibrate scope v1
            scope = CalibrationScope(
                admission_unit="西安城六区",
                district="碑林区",
                school_name="西北工业大学附属中学",
                school_code="010101",
                campus="",
                reference_year=2026,
                batch="第二批次",
                admission_type=AdmissionType.GENERAL,
                metric_type=MetricType.CUTOFF_SCORE,
            )
            ctx = CrossValidationContext(
                target_score_full_mark=640.0,
                score_rank_tables=[
                    ScoreRankTable(
                        year=2026,
                        score_full_mark=640.0,
                        total_candidates=70000,
                        points=[
                            ScoreRankPoint(score=630.0, cumulative_rank=400),
                            ScoreRankPoint(score=623.0, cumulative_rank=1200),
                            ScoreRankPoint(score=610.0, cumulative_rank=3500),
                        ],
                    )
                ],
                historical_baselines=[
                    HistoricalBaseline(reference_year=2024, cutoff_score=740.0, score_full_mark=820.0, cutoff_rank=1150),
                ],
            )
            fact_v1 = await service.calibrate_scope(scope, context=ctx, fact_version="v1")
            assert fact_v1.confidence_grade == ConfidenceGrade.B_HIGH.value
            assert fact_v1.effective_status == EffectiveStatus.ACTIVE.value
            assert fact_v1.conflict_status == ConflictStatus.CONSISTENT.value
            assert fact_v1.point_estimate == 623.2
            assert fact_v1.can_enter_prediction_model is True
            assert fact_v1.can_serve_as_safety_anchor is True
            assert "nwpu-outlier-1" in fact_v1.outlier_evidence_ids_json
            assert "nwpu-stale-1" not in fact_v1.supporting_evidence_ids_json
            assert len(fact_v1.step_audit_log_json) == 5

            # Verify stale_repost_flag, effective_tier, & validation flags were backfilled onto raw row (N9)
            stale_row = await session.get(RawAdmissionEvidence, "nwpu-stale-1")
            assert stale_row is not None
            assert stale_row.stale_repost_flag is True
            assert stale_row.effective_tier == EvidenceTier.L4.value
            assert "stale_repost_downgraded_l4" in stale_row.validation_flags_json

            # Idempotent recalibration of v1 updates in place (same row id, no duplicate)
            fact_v1_again = await service.calibrate_scope(scope, context=ctx, fact_version="v1")
            assert fact_v1_again.id == fact_v1.id

            # Calibrating v2 with supersede_previous=True marks v1 as superseded
            fact_v2 = await service.calibrate_scope(
                scope, context=ctx, fact_version="v2", supersede_previous=True
            )
            assert fact_v2.id != fact_v1.id
            await session.refresh(fact_v1)
            assert fact_v1.effective_status == EffectiveStatus.SUPERSEDED.value
            assert fact_v2.effective_status == EffectiveStatus.ACTIVE.value

            # N1: Re-calibrating superseded v1 without supersede_previous must NOT resurrect v1 to active
            fact_v1_recal = await service.calibrate_scope(
                scope, context=ctx, fact_version="v1", supersede_previous=False
            )
            assert fact_v1_recal.id == fact_v1.id
            assert fact_v1_recal.effective_status == EffectiveStatus.SUPERSEDED.value

            # N1: Querying without fact_version returns the active v2 fact (never the superseded v1)
            active_default = await repo.get_calibrated_fact(
                admission_unit="西安城六区",
                school_code="010101",
                campus="",
                reference_year=2026,
                batch="第二批次",
                admission_type="统招",
                metric_type="cutoff_score",
            )
            assert active_default is not None
            assert active_default.id == fact_v2.id

            # N1: Supersede also covers different engine_version rows for the same scope
            from app.services.evidence_calibration import run_cross_validation_engine
            from app.services.evidence_calibration.service import _orm_to_evidence_input

            raw_rows = await repo.list_raw_evidence(
                admission_unit="西安城六区",
                school_code="010101",
                campus="",
                reference_year=2026,
                batch="第二批次",
                admission_type="统招",
                metric_type="cutoff_score",
            )
            new_eng_out = run_cross_validation_engine(
                scope, [_orm_to_evidence_input(r) for r in raw_rows], context=ctx, fact_version="v2"
            ).model_copy(update={"engine_version": "evidence_calibration_v2"})
            fact_v2_eng2 = await repo.upsert_calibrated_fact(
                new_eng_out, supersede_previous_versions=True
            )
            await session.commit()
            await session.refresh(fact_v2)
            assert fact_v2.effective_status == EffectiveStatus.SUPERSEDED.value
            assert fact_v2_eng2.effective_status == EffectiveStatus.ACTIVE.value

            # Querying via repository returns expected active fact and never touches DataRelease
            fetched = await repo.get_calibrated_fact(
                admission_unit="西安城六区",
                school_code="010101",
                campus="",
                reference_year=2026,
                batch="第二批次",
                admission_type="统招",
                metric_type="cutoff_score",
                fact_version="v2",
                engine_version="evidence_calibration_v2",
            )
            assert fetched is not None
            assert fetched.id == fact_v2_eng2.id

            releases = (await session.execute(sa.select(DataRelease))).scalars().all()
            assert releases == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_service_batch_calibration_with_individual_brackets_and_queries(tmp_path: Path, monkeypatch):
    """Verify recalibrate_batch, individual admitted/rejected DB lookup, and filtered fact queries."""
    db_file = tmp_path / "service_batch.db"
    async_url = f"sqlite+aiosqlite:///{db_file}"
    from app.core.config import settings

    monkeypatch.setattr(settings, "database_url", async_url)
    await asyncio.to_thread(command.upgrade, _alembic_config(async_url), "head")

    engine = create_async_engine(async_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with session_factory() as session:
            service = EvidenceCalibrationService(session)
            repo = EvidenceCalibrationRepository(session)

            # School 1: 西安市第一中学 (莲湖区) calibrated purely via admitted + rejected individual reports
            # School 2: 西安市含光中学 (碑林区) bimodal split -> downgraded C_medium
            items = [
                RawEvidenceCreate(
                    id="y1-adm-1",
                    publish_time=datetime(2026, 7, 25, tzinfo=timezone.utc),
                    source_platform="xiaohongshu",
                    author_id_hash="a1",
                    source_tier=EvidenceTier.L2,
                    has_primary_artifact=True,
                    admission_unit="西安城六区",
                    district="莲湖区",
                    school_name="西安市第一中学",
                    school_code="010201",
                    campus="",
                    reference_year=2026,
                    batch="第二批次",
                    admission_type=AdmissionType.GENERAL,
                    metric_type=MetricType.INDIVIDUAL_ADMITTED,
                    numeric_min=609.0,
                    numeric_max=609.0,
                    score_full_mark=640.0,
                ),
                RawEvidenceCreate(
                    id="y1-adm-2",
                    publish_time=datetime(2026, 7, 25, tzinfo=timezone.utc),
                    source_platform="wechat_mp",
                    author_id_hash="a2",
                    source_tier=EvidenceTier.L2,
                    has_primary_artifact=True,
                    admission_unit="西安城六区",
                    district="莲湖区",
                    school_name="西安市第一中学",
                    school_code="010201",
                    campus="",
                    reference_year=2026,
                    batch="第二批次",
                    admission_type=AdmissionType.GENERAL,
                    metric_type=MetricType.INDIVIDUAL_ADMITTED,
                    numeric_min=610.5,
                    numeric_max=610.5,
                    score_full_mark=640.0,
                ),
                RawEvidenceCreate(
                    id="y1-rej-1",
                    publish_time=datetime(2026, 7, 25, tzinfo=timezone.utc),
                    source_platform="douyin",
                    author_id_hash="r1",
                    source_tier=EvidenceTier.L2,
                    has_primary_artifact=True,
                    admission_unit="西安城六区",
                    district="莲湖区",
                    school_name="西安市第一中学",
                    school_code="010201",
                    campus="",
                    reference_year=2026,
                    batch="第二批次",
                    admission_type=AdmissionType.GENERAL,
                    metric_type=MetricType.INDIVIDUAL_REJECTED,
                    numeric_min=607.5,
                    numeric_max=607.5,
                    score_full_mark=640.0,
                ),
                RawEvidenceCreate(
                    id="y1-rej-2",
                    publish_time=datetime(2026, 7, 25, tzinfo=timezone.utc),
                    source_platform="zhihu",
                    author_id_hash="r2",
                    source_tier=EvidenceTier.L2,
                    has_primary_artifact=True,
                    admission_unit="西安城六区",
                    district="莲湖区",
                    school_name="西安市第一中学",
                    school_code="010201",
                    campus="",
                    reference_year=2026,
                    batch="第二批次",
                    admission_type=AdmissionType.GENERAL,
                    metric_type=MetricType.INDIVIDUAL_REJECTED,
                    numeric_min=606.0,
                    numeric_max=606.0,
                    score_full_mark=640.0,
                ),
                # Bimodal 含光中学
                *[
                    RawEvidenceCreate(
                        id=f"hg-{idx}",
                        publish_time=datetime(2026, 7, 25, tzinfo=timezone.utc),
                        source_platform=plat,
                        author_id_hash=f"hg-author-{idx}",
                        source_tier=EvidenceTier.L2,
                        has_primary_artifact=True,
                        admission_unit="西安城六区",
                        district="碑林区",
                        school_name="西安市含光中学",
                        school_code="010112",
                        campus="",
                        reference_year=2026,
                        batch="第二批次",
                        admission_type=AdmissionType.GENERAL,
                        metric_type=MetricType.CUTOFF_SCORE,
                        numeric_min=score,
                        numeric_max=score,
                        score_full_mark=640.0,
                    )
                    for idx, (plat, score) in enumerate(
                        [("xiaohongshu", 572.4), ("wechat_mp", 572.6), ("douyin", 583.2), ("zhihu", 583.4)]
                    )
                ],
            ]
            await service.ingest_raw_evidence(items)

            scopes = [
                CalibrationScope(
                    admission_unit="西安城六区",
                    district="莲湖区",
                    school_name="西安市第一中学",
                    school_code="010201",
                    campus="",
                    reference_year=2026,
                ),
                CalibrationScope(
                    admission_unit="西安城六区",
                    district="碑林区",
                    school_name="西安市含光中学",
                    school_code="010112",
                    campus="",
                    reference_year=2026,
                ),
            ]
            facts = await service.recalibrate_batch(scopes, fact_version="v1")
            assert len(facts) == 2

            f_y1 = next(f for f in facts if f.school_code == "010201")
            assert f_y1.interval_low == 607.5
            assert f_y1.interval_high == 609.0

            f_hg = next(f for f in facts if f.school_code == "010112")
            assert f_hg.conflict_status == ConflictStatus.BIMODAL_SPLIT.value
            assert f_hg.confidence_grade == ConfidenceGrade.C_MEDIUM.value
            assert f_hg.point_estimate is None
            assert f_hg.can_serve_as_safety_anchor is False

            beilin_facts = await repo.list_calibrated_facts(
                admission_unit="西安城六区",
                district="碑林区",
                confidence_grade=ConfidenceGrade.C_MEDIUM.value,
            )
            assert [f.school_code for f in beilin_facts] == ["010112"]
    finally:
        await engine.dispose()
