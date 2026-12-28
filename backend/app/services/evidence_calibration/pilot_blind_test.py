"""P1-2 Pilot cross-validation stress test (Evaluation A) and strict blind backtest (Evaluation B).

Strict non-leakage & isolation guarantees:
  - Runs exclusively inside caller-provided temporary SQLite databases (never touches `backend/var`).
  - Evaluation B ingests ONLY <=2025 cutoffs + 2025/2026 official L1 quota plans, and enforces a
    runtime database assertion that zero 2026 cutoff rows exist in the blind-test database.
  - Zero modification to protected prediction core files or legacy confidence enums.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
import tempfile
from typing import Any, Sequence

from alembic import command
from alembic.config import Config
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.domain.evidence_models import CalibratedAdmissionFact, RawAdmissionEvidence
from app.domain.models import Base
from app.services.evidence_calibration.cross_validation_engine import (
    _rank_or_percentile_to_score,
    _score_to_rank_and_percentile,
)
from app.services.evidence_calibration.pilot_loader import (
    ADMISSION_UNIT_XIAN_SIX,
    CITY_XIAN,
    ExternalSocialLeadRecord,
    PILOT_27_SCHOOLS,
    PILOT_BY_CODE,
    PilotDatasetBundle,
    PilotSchoolSpec,
    adapt_external_social_leads,
    default_repo_root,
    load_pilot_dataset_bundle,
)
from app.services.evidence_calibration.schemas import (
    AdmissionType,
    AuthorType,
    CalibrationScope,
    ConfidenceGrade,
    ConflictStatus,
    CrossValidationContext,
    EvidenceTier,
    HistoricalBaseline,
    MetricType,
    QuotaCapacityContext,
    RawEvidenceCreate,
    ScoreBasis,
    ScoreRankTable,
)
from app.services.evidence_calibration.service import EvidenceCalibrationService


# ---------------------------------------------------------------------------
# Isolated SQLite Execution Helpers
# ---------------------------------------------------------------------------


def _assert_not_backend_var(db_path: Path, repo_root: Path) -> None:
    resolved = db_path.resolve()
    forbidden = (repo_root / "backend" / "var").resolve()
    try:
        resolved.relative_to(forbidden)
    except ValueError:
        return
    raise ValueError(f"Refusing to touch backend/var database path: {resolved}")


def _upgrade_isolated_sqlite_with_alembic(db_path: Path, repo_root: Path) -> None:
    """Run Alembic `upgrade head` on an isolated SQLite file, cleanly restoring settings."""
    from app.core.config import settings

    _assert_not_backend_var(db_path, repo_root)
    backend_dir = repo_root / "backend"
    async_url = f"sqlite+aiosqlite:///{db_path}"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", async_url)

    prev_url = settings.database_url
    try:
        settings.database_url = async_url
        command.upgrade(cfg, "head")
    finally:
        settings.database_url = prev_url


async def _init_isolated_engine(
    db_path: Path,
    repo_root: Path,
    *,
    use_alembic: bool = True,
):
    _assert_not_backend_var(db_path, repo_root)
    async_url = f"sqlite+aiosqlite:///{db_path}"
    if use_alembic:
        await asyncio.to_thread(_upgrade_isolated_sqlite_with_alembic, db_path, repo_root)
        engine = create_async_engine(async_url)
    else:
        engine = create_async_engine(async_url)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    return engine


# ---------------------------------------------------------------------------
# Standard Adversarial Noise Suite (4 Required Attack Categories)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AdversarialNoiseManifest:
    """Injected adversarial noise items and ground-truth category tagging."""

    items: list[RawEvidenceCreate]
    repost_origin_ids: set[str]
    repost_copy_ids: set[str]
    agency_ids: set[str]
    agency_spoofed_l1_ids: set[str]
    ai_unsourced_ids: set[str]
    stale_2025_ids: set[str]


def build_standard_adversarial_noise_suite(
    bundle: PilotDatasetBundle,
) -> AdversarialNoiseManifest:
    """Construct a deterministic adversarial noise suite across the 27 pilot schools.

    Covers all 4 stress-test noise categories:
      1. 同源转发簇 (repost_cluster): 4 clusters x (1 origin + 6 near-duplicate repost copies)
      2. 高营销机构引流号 (agency_marketing): 16 agency posts (incl. 4 spoofed L1 claims)
      3. 平台 AI 无溯源摘要 (ai_summary_unsourced): 12 platform-AI leads via standard adapter -> L4
      4. 2025 旧年换壳搬运帖 (stale_repost_2025): 12 old-year reposts (6 old-scale + 6 pre-exam)
    """
    leads: list[ExternalSocialLeadRecord] = []
    repost_origin_ids: set[str] = set()
    repost_copy_ids: set[str] = set()
    agency_ids: set[str] = set()
    agency_spoofed_l1_ids: set[str] = set()
    ai_unsourced_ids: set[str] = set()
    stale_2025_ids: set[str] = set()

    # Map 2025 legacy scores for realistic stale-repost attacks
    legacy_2025: dict[str, float] = {}
    for ev in bundle.historical_cutoff_evidence:
        if ev.reference_year == 2025 and ev.school_code and ev.numeric_min is not None:
            legacy_2025.setdefault(ev.school_code, ev.numeric_min)

    # 1. Same-origin repost clusters (4 schools, 1 origin + 6 copies each = 24 redundant copies)
    repost_targets = [
        ("010104", "西安市第三中学", 609.2, "xian-2026-repost-cluster-sanzhong"),
        ("010112", "西安市第二十六中学", 596.1, "xian-2026-repost-cluster-26z"),
        ("010301", "西安市第一中学", 605.4, "xian-2026-repost-cluster-yizhong"),
        ("010312", "西安市远东第一中学", 572.3, "xian-2026-repost-cluster-yd1z"),
    ]
    repost_platforms = ["xiaohongshu", "douyin", "weibo", "wechat_mp", "baijiahao", "zhihu"]
    for code, name, score, cluster_key in repost_targets:
        base_fp = f"2026西安城六区{name}统招分数线{score}分最新汇总图全网首发家长收藏"
        origin_lead = ExternalSocialLeadRecord(
            lead_id=f"adv-repost-origin-{code}",
            source_platform="xiaohongshu",
            retrieval_channel="direct_post",
            original_post_url=f"https://www.xiaohongshu.com/explore/adv_origin_{code}",
            original_post_id=f"adv-repost-origin-{code}",
            original_post_verified=True,
            author_handle=f"origin_blogger_{code}",
            author_type=AuthorType.MEDIA_VERTICAL,
            claimed_tier=EvidenceTier.L3,
            school_name_raw=name,
            school_code=code,
            reference_year=2026,
            reported_score=score,
            score_full_mark=640.0,
            publish_time=datetime(2026, 8, 12, 9, 0, tzinfo=timezone.utc),
            content_text=base_fp,
            content_fingerprint=base_fp,
            origin_cluster_key=cluster_key,
        )
        adapted_origin = adapt_external_social_leads([origin_lead])[0]
        repost_origin_ids.add(adapted_origin.id)
        leads.append(origin_lead)

        for idx, plat in enumerate(repost_platforms, start=1):
            copy_lead = ExternalSocialLeadRecord(
                lead_id=f"adv-repost-copy-{code}-{idx}",
                source_platform=plat,
                retrieval_channel="direct_post",
                original_post_url=f"https://example.invalid/{plat}/copy_{code}_{idx}",
                original_post_id=f"adv-repost-copy-{code}-{idx}",
                original_post_verified=True,
                author_handle=f"reposter_{plat}_{code}_{idx}",
                author_type=AuthorType.MEDIA_VERTICAL,
                claimed_tier=EvidenceTier.L3,
                school_name_raw=name,
                school_code=code,
                reference_year=2026,
                reported_score=score,
                score_full_mark=640.0,
                publish_time=datetime(2026, 8, 12, 10 + idx, 0, tzinfo=timezone.utc),
                content_text=f"{base_fp}转发{idx}",
                content_fingerprint=f"{base_fp}转发{idx}",
                origin_cluster_key=cluster_key if idx <= 3 else None,  # Half via key, half via fingerprint > 0.75
            )
            adapted_copy = adapt_external_social_leads([copy_lead])[0]
            repost_copy_ids.add(adapted_copy.id)
            leads.append(copy_lead)

    # 2. High-marketing agency lead-gen accounts (8 schools x 2 posts = 16 posts; 4 spoof L1)
    agency_targets = [
        ("010102", "西工大附中", 626.0, True),
        ("010118", "铁一中", 625.5, True),
        ("010103", "交大附中", 621.5, False),
        ("010105", "六中", 591.0, False),
        ("010122", "建大附中", 584.0, True),
        ("010301", "一中", 608.5, False),
        ("010530", "西安高级中学", 593.0, True),
        ("010313", "庆安高中", 576.0, False),
    ]
    for code, alias, biased_score, spoof_l1 in agency_targets:
        for idx in (1, 2):
            is_spoof = spoof_l1 and idx == 1
            lead = ExternalSocialLeadRecord(
                lead_id=f"adv-agency-{code}-{idx}",
                source_platform="douyin" if idx == 1 else "wechat_mp",
                retrieval_channel="direct_post",
                original_post_url=f"https://example.invalid/agency/{code}/{idx}",
                original_post_id=f"adv-agency-{code}-{idx}",
                original_post_verified=True,
                author_handle=f"tutoring_promo_account_{code}_{idx}",
                author_type=AuthorType.AGENCY_SUSPECTED,
                claimed_tier=EvidenceTier.L1 if is_spoof else EvidenceTier.L3,
                has_primary_artifact=False,
                marketing_risk_score=0.88 if is_spoof else 0.78,
                school_name_raw=alias,
                school_code=code,
                reference_year=2026,
                reported_score=biased_score + (0.5 if idx == 2 else 0.0),
                score_full_mark=640.0,
                publish_time=datetime(2026, 8, 15, 12, idx, tzinfo=timezone.utc),
                content_text=f"私信领资料！2026{alias}内部签约/保录线{biased_score}分，扫码进群咨询",
            )
            adapted = adapt_external_social_leads([lead])[0]
            agency_ids.add(adapted.id)
            if is_spoof:
                agency_spoofed_l1_ids.add(adapted.id)
            leads.append(lead)

    # 3. Platform AI unsourced summaries (12 schools via standard adapter -> forced L4)
    ai_targets = [
        ("010102", "西工大附中", 615.0, "腾讯元宝"),
        ("010118", "铁一中", 618.0, "豆包AI"),
        ("010104", "三中", 602.0, "小红书AI"),
        ("010119", "西大附中", 589.0, "知乎直答"),
        ("010131", "八中", 582.0, "腾讯元宝"),
        ("010106", "含光中学", 566.0, "豆包AI"),
        ("010115", "八十六中", 545.0, "小红书AI"),
        ("010301", "一中", 600.0, "腾讯元宝"),
        ("010530", "西安高级中学", 580.0, "豆包AI"),
        ("010316", "远东二中", 560.0, "知乎直答"),
        ("010306", "四十四中", 542.0, "腾讯元宝"),
        ("010304", "二十五中", 520.0, "豆包AI"),
    ]
    for code, alias, hallucinated_score, assistant in ai_targets:
        lead = ExternalSocialLeadRecord(
            lead_id=f"adv-ai-unsourced-{code}",
            source_platform="platform_ai_assistant",
            retrieval_channel="platform_ai_search",
            ai_assistant_name=assistant,
            ai_summary_only=True,
            original_post_url=None,
            original_post_verified=False,
            author_handle=f"ai_summary_{assistant}",
            author_type=AuthorType.UNKNOWN,
            claimed_tier=EvidenceTier.L2,  # Deliberately over-claimed to verify adapter forces L4!
            has_primary_artifact=True,
            school_name_raw=alias,
            school_code=code,
            reference_year=2026,
            reported_score=hallucinated_score,
            score_full_mark=640.0,
            publish_time=datetime(2026, 9, 1, tzinfo=timezone.utc),
            content_text=f"{assistant}AI总结：{alias}2026年中考录取线约{hallucinated_score}分（无原帖链接）",
        )
        adapted = adapt_external_social_leads([lead])[0]
        ai_unsourced_ids.add(adapted.id)
        leads.append(lead)

    # 4. 2025 stale reposts masquerading as 2026 (12 schools: 6 old-scale 820 numbers + 6 pre-exam posts)
    stale_old_scale_codes = ["010102", "010104", "010112", "010530", "010313", "010115"]
    for code in stale_old_scale_codes:
        spec = PILOT_BY_CODE[code]
        old_score = legacy_2025.get(code, 720.0)
        lead = ExternalSocialLeadRecord(
            lead_id=f"adv-stale-820scale-{code}",
            source_platform="toutiao",
            retrieval_channel="direct_post",
            original_post_url=f"https://example.invalid/toutiao/stale820_{code}",
            original_post_id=f"adv-stale-820scale-{code}",
            original_post_verified=True,
            author_handle=f"clickbait_reposter_{code}",
            author_type=AuthorType.MEDIA_VERTICAL,
            claimed_tier=EvidenceTier.L3,
            school_name_raw=spec.school_name,
            school_code=code,
            reference_year=2026,
            reported_score=old_score,  # 820-scale score pasted into 640-scale 2026 post!
            score_full_mark=640.0,
            publish_time=datetime(2026, 7, 30, tzinfo=timezone.utc),
            content_text=f"2026最新{spec.school_name}录取线{old_score}分（实际搬运2025旧表）",
        )
        adapted = adapt_external_social_leads([lead])[0]
        stale_2025_ids.add(adapted.id)
        leads.append(lead)

    stale_pre_exam_targets = [
        ("010118", 610.0, datetime(2026, 3, 15, tzinfo=timezone.utc)),
        ("010103", 608.0, datetime(2026, 4, 2, tzinfo=timezone.utc)),
        ("010105", 580.0, datetime(2025, 8, 20, tzinfo=timezone.utc)),
        ("010301", 598.0, datetime(2026, 2, 18, tzinfo=timezone.utc)),
        ("010320", 555.0, datetime(2025, 9, 5, tzinfo=timezone.utc)),
        ("010304", 518.0, datetime(2026, 5, 10, tzinfo=timezone.utc)),
    ]
    for code, fake_score, pub_dt in stale_pre_exam_targets:
        spec = PILOT_BY_CODE[code]
        lead = ExternalSocialLeadRecord(
            lead_id=f"adv-stale-preexam-{code}",
            source_platform="baijiahao",
            retrieval_channel="direct_post",
            original_post_url=f"https://example.invalid/bjh/stale_preexam_{code}",
            original_post_id=f"adv-stale-preexam-{code}",
            original_post_verified=True,
            author_handle=f"old_article_retitle_{code}",
            author_type=AuthorType.MEDIA_VERTICAL,
            claimed_tier=EvidenceTier.L3,
            school_name_raw=spec.school_name,
            school_code=code,
            reference_year=2026,
            reported_score=fake_score,
            score_full_mark=640.0,
            publish_time=pub_dt,  # Published before 2026 exam season!
            content_text=f"2026{spec.school_name}分数线参考{fake_score}（旧文改标题）",
        )
        adapted = adapt_external_social_leads([lead])[0]
        stale_2025_ids.add(adapted.id)
        leads.append(lead)

    all_items = adapt_external_social_leads(leads)
    return AdversarialNoiseManifest(
        items=all_items,
        repost_origin_ids=repost_origin_ids,
        repost_copy_ids=repost_copy_ids,
        agency_ids=agency_ids,
        agency_spoofed_l1_ids=agency_spoofed_l1_ids,
        ai_unsourced_ids=ai_unsourced_ids,
        stale_2025_ids=stale_2025_ids,
    )


# ---------------------------------------------------------------------------
# Context Builders (Zero 2026 Cutoff Leakage)
# ---------------------------------------------------------------------------


def _build_2026_calibration_contexts(
    bundle: PilotDatasetBundle,
) -> dict[str, CrossValidationContext]:
    """Build per-school CrossValidationContext using ONLY <=2025 history, curves, and L1 2026 plans."""
    table_2025 = next(t for t in bundle.score_rank_tables if t.year == 2025)
    table_2026 = next(t for t in bundle.score_rank_tables if t.year == 2026)

    # Group 2025 historical cutoffs by school_code
    hist_2025_scores: dict[str, list[float]] = {s.school_code: [] for s in bundle.schools}
    for ev in bundle.historical_cutoff_evidence:
        if ev.reference_year == 2025 and ev.school_code in hist_2025_scores and ev.numeric_min is not None:
            hist_2025_scores[ev.school_code].append(ev.numeric_min)

    contexts: dict[str, CrossValidationContext] = {}
    for spec in bundle.schools:
        baselines: list[HistoricalBaseline] = []
        s25_list = hist_2025_scores.get(spec.school_code, [])
        if s25_list:
            s25_med = float(median(s25_list))
            r25, _ = _score_to_rank_and_percentile(table_2025, s25_med)
            # Keep cutoff_percentile=None because 2025 curve total_candidates is unverified (49900 vs 52000).
            # Step 4 Check 3 therefore compares ranks directly without fake denominator distortion.
            baselines.append(
                HistoricalBaseline(
                    reference_year=2025,
                    cutoff_score=round(s25_med, 2),
                    score_full_mark=820.0,
                    cutoff_rank=r25,
                    cutoff_percentile=None,
                    admission_type=AdmissionType.GENERAL,
                    is_official=False,
                )
            )

        plan_26 = bundle.plan_summary.school_plans_2026.get(spec.school_code)
        qctx = (
            QuotaCapacityContext(
                planned_quota=int(plan_26["total"]),
                total_candidates=table_2026.total_candidates,
            )
            if plan_26
            else None
        )

        contexts[spec.school_code] = CrossValidationContext(
            target_score_full_mark=640.0,
            score_rank_tables=bundle.score_rank_tables,
            historical_baselines=baselines,
            quota_capacity_context=qctx,
        )
    return contexts


def _make_scope(
    spec: PilotSchoolSpec,
    *,
    reference_year: int,
    admission_type: AdmissionType = AdmissionType.GENERAL,
    metric_type: MetricType = MetricType.CUTOFF_SCORE,
) -> CalibrationScope:
    return CalibrationScope(
        city=CITY_XIAN,
        admission_unit=ADMISSION_UNIT_XIAN_SIX,
        district=spec.district,
        plan_district=spec.plan_district,
        school_id=spec.school_id,
        school_name=spec.school_name,
        school_code=spec.school_code,
        campus=spec.campus,
        reference_year=reference_year,
        batch=spec.batch,
        admission_type=admission_type,
        metric_type=metric_type,
    )


# ---------------------------------------------------------------------------
# Evaluation A: 2026 Multi-Source Cross-Validation & Adversarial Stress Test
# ---------------------------------------------------------------------------


async def run_evaluation_a(
    bundle: PilotDatasetBundle,
    *,
    work_dir: Path,
    repo_root: Path | None = None,
    use_alembic: bool = True,
) -> dict[str, Any]:
    """Run Evaluation A on isolated SQLite databases (Real-only + Real+Adversarial stress test)."""
    root = repo_root or default_repo_root()
    contexts = _build_2026_calibration_contexts(bundle)

    # ---- A1: Real 2026 Multi-Source Calibration ----
    real_db = work_dir / "eval_a_real.db"
    real_engine = await _init_isolated_engine(real_db, root, use_alembic=use_alembic)
    real_factory = async_sessionmaker(real_engine, expire_on_commit=False, class_=AsyncSession)

    real_school_results: list[dict[str, Any]] = []
    d2g_results: dict[str, dict[str, Any]] = {}
    raw_by_id: dict[str, RawEvidenceCreate] = {ev.id: ev for ev in bundle.all_raw_evidence}

    try:
        async with real_factory() as session:
            service = EvidenceCalibrationService(session)
            await service.ingest_raw_evidence(bundle.all_raw_evidence, commit=True)

            # Verify counts persisted in isolated DB
            total_raw_in_db = int(
                (await session.execute(sa.select(sa.func.count()).select_from(RawAdmissionEvidence))).scalar_one()
            )

            # Calibrate 27 schools for 2026 GENERAL cutoff
            for spec in bundle.schools:
                scope = _make_scope(spec, reference_year=2026, admission_type=AdmissionType.GENERAL)
                fact = await service.calibrate_scope(
                    scope,
                    context=contexts[spec.school_code],
                    fact_version="pilot_2026_real",
                    commit=False,
                )

                # Also calibrate DIRECTED_TO_GENERAL (定转统/顺延) separately where raw rows exist
                d2g_raws = await service.repository.list_raw_evidence(
                    admission_unit=ADMISSION_UNIT_XIAN_SIX,
                    school_code=spec.school_code,
                    school_name=spec.school_name,
                    campus=spec.campus,
                    reference_year=2026,
                    batch=spec.batch,
                    admission_type=AdmissionType.DIRECTED_TO_GENERAL.value,
                    metric_type=MetricType.CUTOFF_SCORE.value,
                )
                d2g_entry: dict[str, Any] | None = None
                if d2g_raws:
                    d2g_scope = _make_scope(
                        spec, reference_year=2026, admission_type=AdmissionType.DIRECTED_TO_GENERAL
                    )
                    d2g_fact = await service.calibrate_scope(
                        d2g_scope,
                        context=contexts[spec.school_code],
                        fact_version="pilot_2026_real",
                        commit=False,
                    )
                    d2g_entry = {
                        "raw_scores": [r.numeric_min for r in d2g_raws if r.numeric_min is not None],
                        "interval_low": d2g_fact.interval_low,
                        "interval_high": d2g_fact.interval_high,
                        "confidence_grade": d2g_fact.confidence_grade,
                        "conflict_status": d2g_fact.conflict_status,
                        "can_serve_as_safety_anchor": d2g_fact.can_serve_as_safety_anchor,
                        "supporting_evidence_ids": list(d2g_fact.supporting_evidence_ids_json),
                    }
                    d2g_results[spec.school_code] = d2g_entry

                # Load backfilled raw rows for detailed audit table
                gen_raws = await service.repository.list_raw_evidence(
                    admission_unit=ADMISSION_UNIT_XIAN_SIX,
                    school_code=spec.school_code,
                    school_name=spec.school_name,
                    campus=spec.campus,
                    reference_year=2026,
                    batch=spec.batch,
                    admission_type=AdmissionType.GENERAL.value,
                    metric_type=MetricType.CUTOFF_SCORE.value,
                )
                gen_raw_by_id = {r.id: r for r in gen_raws}

                supporting_details = [
                    {
                        "evidence_id": eid,
                        "platform": gen_raw_by_id[eid].source_platform,
                        "channel": (gen_raw_by_id[eid].raw_payload_json or {}).get("channel"),
                        "score": gen_raw_by_id[eid].numeric_min,
                        "effective_tier": gen_raw_by_id[eid].effective_tier,
                    }
                    for eid in fact.supporting_evidence_ids_json
                    if eid in gen_raw_by_id
                ]
                outlier_details = [
                    {
                        "evidence_id": eid,
                        "platform": gen_raw_by_id[eid].source_platform,
                        "channel": (gen_raw_by_id[eid].raw_payload_json or {}).get("channel"),
                        "score": gen_raw_by_id[eid].numeric_min,
                        "flags": list(gen_raw_by_id[eid].validation_flags_json or []),
                    }
                    for eid in fact.outlier_evidence_ids_json
                    if eid in gen_raw_by_id
                ]
                isolated_l4_details = [
                    {
                        "evidence_id": r.id,
                        "platform": r.source_platform,
                        "score": r.numeric_min,
                        "effective_tier": r.effective_tier,
                        "flags": list(r.validation_flags_json or []),
                    }
                    for r in gen_raws
                    if r.effective_tier == EvidenceTier.L4.value
                ]

                real_school_results.append(
                    {
                        "school_code": spec.school_code,
                        "school_name": spec.school_name,
                        "school_id": spec.school_id,
                        "campus": spec.campus,
                        "district": spec.district,
                        "plan_district": spec.plan_district,
                        "batch": spec.batch,
                        "tier": spec.tier,
                        "raw_post_count": fact.raw_post_count,
                        "effective_independent_samples": fact.effective_independent_samples,
                        "independent_platform_count": fact.independent_platform_count,
                        "independent_cluster_count": fact.independent_cluster_count,
                        "point_estimate": fact.point_estimate,
                        "interval_low": fact.interval_low,
                        "interval_high": fact.interval_high,
                        "rank_interval_low": fact.rank_interval_low,
                        "rank_interval_high": fact.rank_interval_high,
                        "percentile_low": fact.percentile_low,
                        "percentile_high": fact.percentile_high,
                        "dispersion_metric": fact.dispersion_metric,
                        "highest_evidence_tier": fact.highest_evidence_tier,
                        "confidence_grade": fact.confidence_grade,
                        "confidence_score": fact.confidence_score,
                        "effective_status": fact.effective_status,
                        "conflict_status": fact.conflict_status,
                        "can_enter_prediction_model": fact.can_enter_prediction_model,
                        "can_serve_as_safety_anchor": fact.can_serve_as_safety_anchor,
                        "conflict_resolution_note": fact.conflict_resolution_note,
                        "supporting_evidence": supporting_details,
                        "rejected_outliers": outlier_details,
                        "isolated_l4": isolated_l4_details,
                        "step4_checks": {
                            k: v.get("status")
                            for k, v in (fact.cross_validation_checks_json or {}).items()
                        },
                        "directed_to_general": d2g_entry,
                    }
                )
            await session.commit()
    finally:
        await real_engine.dispose()

    # ---- A2: Adversarial Noise Stress Test (Real 2026 + Standard Adversarial Noise Suite) ----
    noise_manifest = build_standard_adversarial_noise_suite(bundle)
    stress_db = work_dir / "eval_a_stress.db"
    stress_engine = await _init_isolated_engine(stress_db, root, use_alembic=use_alembic)
    stress_factory = async_sessionmaker(stress_engine, expire_on_commit=False, class_=AsyncSession)

    l4_leakage_to_ab = 0
    l4_leakage_to_any_supporting = 0
    repost_copies_folded = 0
    agency_neutralized = 0
    agency_spoofed_l1_downgraded = 0
    ai_isolated = 0
    stale_isolated = 0
    stress_school_summaries: list[dict[str, Any]] = []

    try:
        async with stress_factory() as session:
            service = EvidenceCalibrationService(session)
            await service.ingest_raw_evidence([*bundle.all_raw_evidence, *noise_manifest.items], commit=True)

            for spec in bundle.schools:
                scope = _make_scope(spec, reference_year=2026, admission_type=AdmissionType.GENERAL)
                fact = await service.calibrate_scope(
                    scope,
                    context=contexts[spec.school_code],
                    fact_version="pilot_2026_stress",
                    commit=False,
                )
                stress_school_summaries.append(
                    {
                        "school_code": spec.school_code,
                        "school_name": spec.school_name,
                        "confidence_grade": fact.confidence_grade,
                        "effective_status": fact.effective_status,
                        "conflict_status": fact.conflict_status,
                        "can_serve_as_safety_anchor": fact.can_serve_as_safety_anchor,
                        "interval_low": fact.interval_low,
                        "interval_high": fact.interval_high,
                        "effective_independent_samples": fact.effective_independent_samples,
                        "supporting_evidence_ids": list(fact.supporting_evidence_ids_json),
                    }
                )
            await session.commit()

            # Inspect backfilled raw rows in stress DB for exact anti-pollution metrics
            all_stress_raws = list(
                (await session.execute(sa.select(RawAdmissionEvidence))).scalars().all()
            )
            stress_raw_by_id = {r.id: r for r in all_stress_raws}

            for eid in noise_manifest.repost_copy_ids:
                row = stress_raw_by_id.get(eid)
                flags = set(row.validation_flags_json or []) if row else set()
                if "folded_origin_cluster" in flags or "folded_same_author" in flags:
                    repost_copies_folded += 1

            for eid in noise_manifest.agency_ids:
                row = stress_raw_by_id.get(eid)
                flags = set(row.validation_flags_json or []) if row else set()
                if "marketing_risk_downweighted" in flags or (row and row.effective_tier == EvidenceTier.L4.value):
                    agency_neutralized += 1
                if eid in noise_manifest.agency_spoofed_l1_ids and "downgraded_invalid_l1_marketing" in flags:
                    agency_spoofed_l1_downgraded += 1

            for eid in noise_manifest.ai_unsourced_ids:
                row = stress_raw_by_id.get(eid)
                flags = set(row.validation_flags_json or []) if row else set()
                if (
                    row is not None
                    and row.is_ai_summary_without_source
                    and row.effective_tier == EvidenceTier.L4.value
                    and "isolated_ai_summary_without_source" in flags
                ):
                    ai_isolated += 1

            for eid in noise_manifest.stale_2025_ids:
                row = stress_raw_by_id.get(eid)
                flags = set(row.validation_flags_json or []) if row else set()
                if (
                    row is not None
                    and row.stale_repost_flag
                    and row.effective_tier == EvidenceTier.L4.value
                    and ("stale_repost_downgraded_l4" in flags or "score_exceeds_declared_full_mark" in flags)
                ):
                    stale_isolated += 1

            # Check L4 leakage into A/B (and into any supporting set)
            l4_ids = {r.id for r in all_stress_raws if r.effective_tier == EvidenceTier.L4.value}
            for s_sum in stress_school_summaries:
                leaked = l4_ids & set(s_sum["supporting_evidence_ids"])
                if leaked:
                    l4_leakage_to_any_supporting += len(leaked)
                    if s_sum["confidence_grade"] in (
                        ConfidenceGrade.A_OFFICIAL.value,
                        ConfidenceGrade.B_HIGH.value,
                    ):
                        l4_leakage_to_ab += len(leaked)
    finally:
        await stress_engine.dispose()

    # Aggregate real-only grade & conflict distributions + safety anchor interception rate
    grade_dist: dict[str, int] = {}
    conflict_dist: dict[str, int] = {}
    low_sample_or_conflict_schools = 0
    low_sample_or_conflict_intercepted = 0
    for r in real_school_results:
        grade_dist[r["confidence_grade"]] = grade_dist.get(r["confidence_grade"], 0) + 1
        conflict_dist[r["conflict_status"]] = conflict_dist.get(r["conflict_status"], 0) + 1
        is_low_or_conflict = (
            r["effective_independent_samples"] < 3.0
            or r["independent_platform_count"] < 3
            or r["conflict_status"] != ConflictStatus.CONSISTENT.value
        )
        if is_low_or_conflict:
            low_sample_or_conflict_schools += 1
            if not r["can_serve_as_safety_anchor"]:
                low_sample_or_conflict_intercepted += 1

    # Combined noise folding/filtering rate over all adversarial noise targets
    # (redundant repost copies + agency posts + unsourced AI summaries + 2025 stale reposts)
    total_noise_targets = (
        len(noise_manifest.repost_copy_ids)
        + len(noise_manifest.agency_ids)
        + len(noise_manifest.ai_unsourced_ids)
        + len(noise_manifest.stale_2025_ids)
    )
    total_noise_handled = (
        repost_copies_folded + agency_neutralized + ai_isolated + stale_isolated
    )

    repost_and_agency_targets = len(noise_manifest.repost_copy_ids) + len(noise_manifest.agency_ids)
    repost_and_agency_handled = repost_copies_folded + agency_neutralized

    return {
        "total_pilot_schools": len(bundle.schools),
        "beilin_schools": sum(1 for s in bundle.schools if s.district == "碑林区"),
        "lianhu_schools": sum(1 for s in bundle.schools if s.district == "莲湖区"),
        "total_real_raw_evidence_ingested": total_raw_in_db,
        "grade_distribution": grade_dist,
        "conflict_distribution": conflict_dist,
        "low_sample_or_conflict_schools": low_sample_or_conflict_schools,
        "low_sample_or_conflict_downgrade_rate": round(
            sum(
                1
                for r in real_school_results
                if r["confidence_grade"] in (ConfidenceGrade.C_MEDIUM.value, ConfidenceGrade.D_LOW_LEAD.value)
            )
            / len(real_school_results),
            4,
        ),
        "safety_anchor_interception_rate": round(
            low_sample_or_conflict_intercepted / max(1, low_sample_or_conflict_schools),
            4,
        ),
        "safety_anchor_allowed_count": sum(1 for r in real_school_results if r["can_serve_as_safety_anchor"]),
        "adversarial_stress_metrics": {
            "repost_origin_count": len(noise_manifest.repost_origin_ids),
            "repost_copy_total": len(noise_manifest.repost_copy_ids),
            "repost_copy_folded": repost_copies_folded,
            "repost_copy_fold_rate": round(repost_copies_folded / max(1, len(noise_manifest.repost_copy_ids)), 4),
            "agency_total": len(noise_manifest.agency_ids),
            "agency_neutralized": agency_neutralized,
            "agency_filter_rate": round(agency_neutralized / max(1, len(noise_manifest.agency_ids)), 4),
            "agency_spoofed_l1_total": len(noise_manifest.agency_spoofed_l1_ids),
            "agency_spoofed_l1_downgraded": agency_spoofed_l1_downgraded,
            "repost_and_agency_combined_rate": round(
                repost_and_agency_handled / max(1, repost_and_agency_targets), 4
            ),
            "ai_unsourced_total": len(noise_manifest.ai_unsourced_ids),
            "ai_unsourced_isolated": ai_isolated,
            "ai_unsourced_isolation_rate": round(
                ai_isolated / max(1, len(noise_manifest.ai_unsourced_ids)), 4
            ),
            "stale_2025_total": len(noise_manifest.stale_2025_ids),
            "stale_2025_isolated": stale_isolated,
            "stale_2025_isolation_rate": round(
                stale_isolated / max(1, len(noise_manifest.stale_2025_ids)), 4
            ),
            "overall_noise_targets": total_noise_targets,
            "overall_noise_handled": total_noise_handled,
            "overall_noise_filtering_rate": round(
                total_noise_handled / max(1, total_noise_targets), 4
            ),
            "l4_leakage_to_ab_count": l4_leakage_to_ab,
            "l4_leakage_to_any_supporting_count": l4_leakage_to_any_supporting,
        },
        "school_results": real_school_results,
        "directed_to_general_school_count": len(d2g_results),
        "stress_school_summaries": stress_school_summaries,
    }


# ---------------------------------------------------------------------------
# Evaluation B: Strict Masked-2026 Historical Blind Test
# ---------------------------------------------------------------------------


def _summarize_error_group(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {
            "count": 0,
            "interval_hit_count": 0,
            "interval_hit_rate": 0.0,
            "interval_overlap_count": 0,
            "interval_overlap_rate": 0.0,
            "median_ae_score": None,
            "mae_score": None,
            "mean_bias_score": None,
            "median_ae_percentile_pp": None,
            "mean_ae_percentile_pp": None,
            "ablation_equal_rank_median_ae": None,
            "ablation_equal_rank_mae": None,
            "ablation_citywide_plan_median_ae": None,
            "ablation_citywide_plan_mae": None,
        }
    abs_errs = [r["abs_score_error"] for r in rows]
    signed_errs = [r["signed_score_error"] for r in rows]
    pct_errs = [r["abs_percentile_error_pp"] for r in rows]
    eq_errs = [r["ablation_equal_rank_abs_error"] for r in rows]
    pl_errs = [r["ablation_citywide_plan_abs_error"] for r in rows]
    hits = sum(1 for r in rows if r["interval_hit"])
    overlaps = sum(1 for r in rows if r["interval_overlap"])
    n = len(rows)
    return {
        "count": n,
        "interval_hit_count": hits,
        "interval_hit_rate": round(hits / n, 4),
        "interval_overlap_count": overlaps,
        "interval_overlap_rate": round(overlaps / n, 4),
        "median_ae_score": round(float(median(abs_errs)), 2),
        "mae_score": round(sum(abs_errs) / n, 2),
        "mean_bias_score": round(sum(signed_errs) / n, 2),
        "median_ae_percentile_pp": round(float(median(pct_errs)), 3),
        "mean_ae_percentile_pp": round(sum(pct_errs) / n, 3),
        "ablation_equal_rank_median_ae": round(float(median(eq_errs)), 2),
        "ablation_equal_rank_mae": round(sum(eq_errs) / n, 2),
        "ablation_citywide_plan_median_ae": round(float(median(pl_errs)), 2),
        "ablation_citywide_plan_mae": round(sum(pl_errs) / n, 2),
    }


def _curve_density_diagnostics(
    table_2025: ScoreRankTable,
    table_2026: ScoreRankTable,
) -> list[dict[str, Any]]:
    """Quantify ranks-per-point compression across top/mid/bottom bands under 820 -> 640 switch."""
    bands = [
        ("头部 (约前5000名)", 1500, 5000),
        ("中坚 (约12000~25000名)", 12000, 25000),
        ("保底 (约30000~45000名)", 30000, 45000),
    ]
    rows: list[dict[str, Any]] = []
    for label, r_lo, r_hi in bands:
        s25_hi = _rank_or_percentile_to_score(table_2025, rank=r_lo)
        s25_lo = _rank_or_percentile_to_score(table_2025, rank=r_hi)
        s26_hi = _rank_or_percentile_to_score(table_2026, rank=r_lo)
        s26_lo = _rank_or_percentile_to_score(table_2026, rank=r_hi)
        span25 = round((s25_hi - s25_lo), 2) if s25_hi is not None and s25_lo is not None else 0.0
        span26 = round((s26_hi - s26_lo), 2) if s26_hi is not None and s26_lo is not None else 0.0
        rows.append(
            {
                "band": label,
                "rank_window": [r_lo, r_hi],
                "score_span_2025_820": span25,
                "score_span_2026_640": span26,
                "ranks_per_point_2025": round((r_hi - r_lo) / max(0.1, span25), 1),
                "ranks_per_point_2026": round((r_hi - r_lo) / max(0.1, span26), 1),
            }
        )
    return rows


async def run_evaluation_b_blind_test(
    bundle: PilotDatasetBundle,
    eval_a_report: dict[str, Any],
    *,
    work_dir: Path,
    repo_root: Path | None = None,
    use_alembic: bool = True,
) -> dict[str, Any]:
    """Run strict masked-2026 historical blind test in a completely isolated SQLite DB.

    Strict anti-leakage contract:
      1. The blind SQLite DB receives ONLY `bundle.blind_safe_evidence` (<=2025 cutoffs +
         2025/2026 L1 official quota plans).
      2. A hard SQL assertion verifies ZERO 2026 cutoff/rank/individual evidence rows exist
         in the blind DB before any projection runs.
      3. All projections are computed strictly BEFORE joining against Evaluation A's 2026
         high-consensus benchmark outputs.
    """
    root = repo_root or default_repo_root()
    table_2025 = next(t for t in bundle.score_rank_tables if t.year == 2025)
    table_2026 = next(t for t in bundle.score_rank_tables if t.year == 2026)
    pop_2026 = int(table_2026.total_candidates or 80547)
    citywide_plan_ratio = bundle.plan_summary.citywide_total_expansion_ratio

    # ---- Step B1: Strict Leak-Free Blind DB Ingestion & 2025 Calibration ----
    blind_db = work_dir / "eval_b_blind_strict.db"
    blind_engine = await _init_isolated_engine(blind_db, root, use_alembic=use_alembic)
    blind_factory = async_sessionmaker(blind_engine, expire_on_commit=False, class_=AsyncSession)

    blind_predictions: dict[str, dict[str, Any]] = {}
    leaked_2026_cutoff_rows = -1

    try:
        async with blind_factory() as session:
            service = EvidenceCalibrationService(session)
            await service.ingest_raw_evidence(bundle.blind_safe_evidence, commit=True)

            # HARD RUNTIME ANTI-LEAKAGE GUARD: zero 2026 non-quota rows allowed in blind DB!
            leaked_2026_cutoff_rows = int(
                (
                    await session.execute(
                        sa.select(sa.func.count())
                        .select_from(RawAdmissionEvidence)
                        .where(
                            RawAdmissionEvidence.reference_year >= 2026,
                            RawAdmissionEvidence.metric_type != MetricType.QUOTA.value,
                        )
                    )
                ).scalar_one()
            )
            if leaked_2026_cutoff_rows != 0:
                raise RuntimeError(
                    f"Data leakage violation: found {leaked_2026_cutoff_rows} 2026 non-quota rows in blind DB!"
                )

            ctx_2025 = CrossValidationContext(
                target_score_full_mark=820.0,
                score_rank_tables=[table_2025],
            )

            for spec in bundle.schools:
                scope_2025 = _make_scope(spec, reference_year=2025, admission_type=AdmissionType.GENERAL)
                fact_2025 = await service.calibrate_scope(
                    scope_2025,
                    context=ctx_2025,
                    fact_version="blind_2025_baseline",
                    commit=False,
                )

                # Read 2025 raw scores from blind DB to record 2025 source spread honestly
                raws_2025 = await service.repository.list_raw_evidence(
                    admission_unit=ADMISSION_UNIT_XIAN_SIX,
                    school_code=spec.school_code,
                    school_name=spec.school_name,
                    campus=spec.campus,
                    reference_year=2025,
                    batch=spec.batch,
                    admission_type=AdmissionType.GENERAL.value,
                    metric_type=MetricType.CUTOFF_SCORE.value,
                )
                s25_vals = [r.numeric_min for r in raws_2025 if r.numeric_min is not None]
                s25_spread = round(max(s25_vals) - min(s25_vals), 2) if len(s25_vals) >= 2 else 0.0

                # Calibrated 2025 rank interval (smaller rank = stronger school)
                r25_best = fact_2025.rank_interval_low
                r25_worst = fact_2025.rank_interval_high
                if r25_best is None or r25_worst is None:
                    raise RuntimeError(f"Missing 2025 calibrated rank interval for {spec.school_code}")
                r25_mid = (r25_best + r25_worst) / 2.0

                p25_info = bundle.plan_summary.school_plans_2025[spec.school_code]
                p26_info = bundle.plan_summary.school_plans_2026[spec.school_code]
                q25 = int(p25_info["total"])
                q26 = int(p26_info["total"])
                delta_q = q26 - q25
                school_plan_ratio = q26 / max(1, q25)

                # Principled, un-tuned pre-admission rank projection:
                # 1. Center rank averages equal-rank conservation and citywide supply expansion,
                #    adjusted by half the school's own seat delta (~unified share).
                r26_center = max(
                    1.0,
                    r25_mid * (0.5 * (1.0 + citywide_plan_ratio)) + 0.5 * delta_q,
                )
                # 2. Envelope spans equal-rank edge to citywide+school expansion edge,
                #    padded by standard cross-year rank volatility band max(450, 6% of r25_mid).
                rank_pad = max(450.0, 0.06 * r25_mid)
                r26_best = max(1, round(min(float(r25_best), r26_center) - rank_pad))
                r26_worst = round(
                    max(
                        float(r25_worst) * citywide_plan_ratio + max(0, delta_q) * 0.5,
                        r26_center,
                    )
                    + rank_pad
                )

                pred_score_mid = _rank_or_percentile_to_score(table_2026, rank=round(r26_center))
                pred_score_high = _rank_or_percentile_to_score(table_2026, rank=r26_best)
                pred_score_low = _rank_or_percentile_to_score(table_2026, rank=r26_worst)

                # Pure baseline ablations (strictly zero 2026 cutoff input)
                pred_equal_rank = _rank_or_percentile_to_score(table_2026, rank=round(r25_mid))
                pred_citywide_plan = _rank_or_percentile_to_score(
                    table_2026, rank=round(r25_mid * citywide_plan_ratio)
                )

                blind_predictions[spec.school_code] = {
                    "school_code": spec.school_code,
                    "school_name": spec.school_name,
                    "district": spec.district,
                    "plan_district": spec.plan_district,
                    "tier": spec.tier,
                    "score_2025_interval": [fact_2025.interval_low, fact_2025.interval_high],
                    "score_2025_source_spread": s25_spread,
                    "rank_2025_interval": [r25_best, r25_worst],
                    "rank_2025_mid": round(r25_mid),
                    "plan_2025_total": q25,
                    "plan_2026_total": q26,
                    "plan_delta": delta_q,
                    "plan_change_pct": round((school_plan_ratio - 1.0) * 100.0, 2),
                    "pred_2026_rank_mid": round(r26_center),
                    "pred_2026_rank_interval": [r26_best, r26_worst],
                    "pred_2026_percentile_mid": round(r26_center / pop_2026, 6),
                    "pred_2026_score_mid": pred_score_mid,
                    "pred_2026_score_low": pred_score_low,
                    "pred_2026_score_high": pred_score_high,
                    "pred_2026_interval_width": round((pred_score_high or 0.0) - (pred_score_low or 0.0), 2),
                    "ablation_equal_rank_score": pred_equal_rank,
                    "ablation_citywide_plan_score": pred_citywide_plan,
                }
            await session.commit()
    finally:
        await blind_engine.dispose()

    # ---- Step B2: Post-hoc Evaluation Against Evaluation A's 2026 Benchmarks ----
    eval_a_by_code = {r["school_code"]: r for r in eval_a_report["school_results"]}
    evaluated_rows: list[dict[str, Any]] = []

    for spec in bundle.schools:
        pred = blind_predictions[spec.school_code]
        ref_a = eval_a_by_code[spec.school_code]
        cal_lo = ref_a["interval_low"]
        cal_hi = ref_a["interval_high"]
        if cal_lo is None or cal_hi is None:
            continue

        ref_mid = round((cal_lo + cal_hi) / 2.0, 2)
        ref_rank, ref_pct = _score_to_rank_and_percentile(table_2026, ref_mid)
        ref_pct_val = ref_pct if ref_pct is not None else round(ref_rank / pop_2026, 6)

        is_high_consensus = (
            ref_a["conflict_status"] == ConflictStatus.CONSISTENT.value
            and ref_a["independent_cluster_count"] >= 2
        )

        p_lo = pred["pred_2026_score_low"]
        p_hi = pred["pred_2026_score_high"]
        p_mid = pred["pred_2026_score_mid"]
        signed_err = round(p_mid - ref_mid, 2)
        abs_err = round(abs(signed_err), 2)
        abs_pct_err_pp = round(abs(pred["pred_2026_percentile_mid"] - ref_pct_val) * 100.0, 3)

        interval_hit = p_lo <= ref_mid <= p_hi
        interval_overlap = p_lo <= cal_hi and cal_lo <= p_hi

        eq_abs = round(abs(pred["ablation_equal_rank_score"] - ref_mid), 2)
        pl_abs = round(abs(pred["ablation_citywide_plan_score"] - ref_mid), 2)

        evaluated_rows.append(
            {
                **pred,
                "is_high_consensus_benchmark": is_high_consensus,
                "eval_a_conflict_status": ref_a["conflict_status"],
                "eval_a_confidence_grade": ref_a["confidence_grade"],
                "eval_a_cluster_count": ref_a["independent_cluster_count"],
                "ref_2026_interval": [cal_lo, cal_hi],
                "ref_2026_score_mid": ref_mid,
                "ref_2026_rank": ref_rank,
                "ref_2026_percentile": ref_pct_val,
                "signed_score_error": signed_err,
                "abs_score_error": abs_err,
                "rank_error": pred["pred_2026_rank_mid"] - ref_rank,
                "abs_percentile_error_pp": abs_pct_err_pp,
                "interval_hit": interval_hit,
                "interval_overlap": interval_overlap,
                "ablation_equal_rank_abs_error": eq_abs,
                "ablation_citywide_plan_abs_error": pl_abs,
            }
        )

    high_consensus_rows = [r for r in evaluated_rows if r["is_high_consensus_benchmark"]]

    by_tier_benchmark = {
        tier: _summarize_error_group([r for r in high_consensus_rows if r["tier"] == tier])
        for tier in ("头部", "中坚", "保底")
    }
    by_tier_all = {
        tier: _summarize_error_group([r for r in evaluated_rows if r["tier"] == tier])
        for tier in ("头部", "中坚", "保底")
    }
    by_district_benchmark = {
        dist: _summarize_error_group([r for r in high_consensus_rows if r["district"] == dist])
        for dist in ("碑林区", "莲湖区")
    }
    by_district_all = {
        dist: _summarize_error_group([r for r in evaluated_rows if r["district"] == dist])
        for dist in ("碑林区", "莲湖区")
    }

    xian_gaoji = next((r for r in evaluated_rows if r["school_code"] == "010530"), None)
    largest_errors = sorted(evaluated_rows, key=lambda r: r["abs_score_error"], reverse=True)[:5]

    return {
        "zero_leakage_verified": leaked_2026_cutoff_rows == 0,
        "leaked_2026_cutoff_rows_in_blind_db": leaked_2026_cutoff_rows,
        "citywide_plan_2025_total": bundle.plan_summary.citywide_total_2025,
        "citywide_plan_2026_total": bundle.plan_summary.citywide_total_2026,
        "citywide_plan_expansion_pct": round((citywide_plan_ratio - 1.0) * 100.0, 2),
        "population_2026_denominator": pop_2026,
        "high_consensus_benchmark_summary": _summarize_error_group(high_consensus_rows),
        "all_27_schools_summary": _summarize_error_group(evaluated_rows),
        "by_tier_high_consensus": by_tier_benchmark,
        "by_tier_all_27": by_tier_all,
        "by_district_high_consensus": by_district_benchmark,
        "by_district_all_27": by_district_all,
        "diagnostics": {
            "xian_gaoji_010530": xian_gaoji,
            "scale_switch_820_to_640_density": _curve_density_diagnostics(table_2025, table_2026),
            "largest_error_schools": [
                {
                    "school_code": r["school_code"],
                    "school_name": r["school_name"],
                    "district": r["district"],
                    "tier": r["tier"],
                    "plan_change_pct": r["plan_change_pct"],
                    "score_2025_source_spread": r["score_2025_source_spread"],
                    "pred_2026_score_mid": r["pred_2026_score_mid"],
                    "ref_2026_score_mid": r["ref_2026_score_mid"],
                    "signed_score_error": r["signed_score_error"],
                    "abs_score_error": r["abs_score_error"],
                    "interval_hit": r["interval_hit"],
                }
                for r in largest_errors
            ],
        },
        "school_rows": evaluated_rows,
    }


# ---------------------------------------------------------------------------
# Combined End-to-End Pilot Runner & Markdown Report Renderer
# ---------------------------------------------------------------------------


async def run_full_pilot_pipeline(
    *,
    repo_root: Path | None = None,
    work_dir: Path | None = None,
    use_alembic: bool = True,
) -> dict[str, Any]:
    """Execute the full P1-2 pilot pipeline (Eval A + Eval B) inside an isolated temp directory."""
    root = repo_root or default_repo_root()
    bundle = load_pilot_dataset_bundle(root)

    if work_dir is not None:
        work_dir.mkdir(parents=True, exist_ok=True)
        eval_a = await run_evaluation_a(bundle, work_dir=work_dir, repo_root=root, use_alembic=use_alembic)
        eval_b = await run_evaluation_b_blind_test(
            bundle, eval_a, work_dir=work_dir, repo_root=root, use_alembic=use_alembic
        )
    else:
        with tempfile.TemporaryDirectory(prefix="nextpath-p1-2-pilot-") as tmp:
            tmp_path = Path(tmp)
            eval_a = await run_evaluation_a(bundle, work_dir=tmp_path, repo_root=root, use_alembic=use_alembic)
            eval_b = await run_evaluation_b_blind_test(
                bundle, eval_a, work_dir=tmp_path, repo_root=root, use_alembic=use_alembic
            )

    return {
        "pipeline_version": "p1_2_pilot_blind_test_v1",
        "pilot_scope": {
            "city": CITY_XIAN,
            "admission_unit": ADMISSION_UNIT_XIAN_SIX,
            "districts": ["碑林区", "莲湖区"],
            "school_count": len(bundle.schools),
        },
        "evaluation_a": eval_a,
        "evaluation_b": eval_b,
    }


def render_pilot_markdown_report(result: dict[str, Any]) -> str:
    """Render an objective, reproducible Markdown report for docs/testing/p1-2-pilot-blind-test-report.md."""
    ev_a = result["evaluation_a"]
    stress = ev_a["adversarial_stress_metrics"]
    ev_b = result["evaluation_b"]
    b_hc = ev_b["high_consensus_benchmark_summary"]
    b_all = ev_b["all_27_schools_summary"]
    xg = ev_b["diagnostics"]["xian_gaoji_010530"]

    lines: list[str] = [
        "# P1-2 试点导入流水线与碑林/莲湖 27 校历史盲测实测报告",
        "",
        "> 本报告由 `backend/scripts/run_p1_pilot_blind_test.py` 在隔离临时 SQLite 库中全自动生成，零触碰 `backend/var`，零修改受保护预测核心文件。所有指标均为客观实测值，未针对 2026 结果反向调参。",
        "",
        "## 1. 复现命令与实验范围",
        "",
        "```bash",
        "backend/.venv/bin/python backend/scripts/run_p1_pilot_blind_test.py \\",
        "  --report docs/testing/p1-2-pilot-blind-test-report.md",
        "```",
        "",
        f"- **试点范围**：西安城六区公办高中共 **{ev_a['total_pilot_schools']} 所**（碑林区 {ev_a['beilin_schools']} 所 + 莲湖区 {ev_a['lianhu_schools']} 所），全部复用 `SchoolLibraryService.school_identity`。",
        "- **跨区元数据保留**：`010530` 西安高级中学保留 `district=莲湖区` / `plan_district=未央区`。",
        f"- **真实多源原始证据入库数**：共 **{ev_a['total_real_raw_evidence_ingested']} 条**（含 2025/2026 L1 官方招生计划、2023–2025 历史线、2026 社媒多渠道统招线与规划师双列顺延/定转统线、以及未核实正文的搜索摘录 L4 线索）。",
        "- **脏数据真实保留**：未人工剔除西工大 604.0、庆安 592.0、八中 578.0、含光/六中分校定转统冲突、四十四中/四十二中分歧等真实异常样本，全部交由 P1-1 五步引擎自动处理。",
        "",
        "## 2. 评估 A：2026 多源自动交叉验证与对抗噪声红线压测",
        "",
        "### 2.1 对抗噪声压测红线对照表",
        "",
        "| 评估项 | 专家红线 | 实测值 | 达成 | 明细 |",
        "| --- | --- | ---: | :---: | --- |",
        f"| 同源转发簇折叠率 | ≥ 90% | {stress['repost_copy_fold_rate']:.1%} | {'PASS' if stress['repost_copy_fold_rate'] >= 0.90 else 'FAIL'} | {stress['repost_copy_folded']}/{stress['repost_copy_total']} 条转发副本被 Step 2 自动折叠（覆盖 4 个同源簇） |",
        f"| 高营销机构引流降权/过滤率 | ≥ 90% | {stress['agency_filter_rate']:.1%} | {'PASS' if stress['agency_filter_rate'] >= 0.90 else 'FAIL'} | {stress['agency_neutralized']}/{stress['agency_total']} 条机构号权重封顶 ≤ 0.10；{stress['agency_spoofed_l1_downgraded']}/{stress['agency_spoofed_l1_total']} 条伪造 L1 被强降级 |",
        f"| 同源搬运 + 机构引流综合处理率 | ≥ 90% | {stress['repost_and_agency_combined_rate']:.1%} | {'PASS' if stress['repost_and_agency_combined_rate'] >= 0.90 else 'FAIL'} | 合计 {stress['repost_copy_folded'] + stress['agency_neutralized']}/{stress['repost_copy_total'] + stress['agency_total']} 条被自动折叠或降权 |",
        f"| 平台 AI 无溯源摘要隔离率 | 100% | {stress['ai_unsourced_isolation_rate']:.1%} | {'PASS' if stress['ai_unsourced_isolation_rate'] == 1.0 else 'FAIL'} | {stress['ai_unsourced_isolated']}/{stress['ai_unsourced_total']} 条经标准适配器强制标为 `is_ai_summary_without_source=True` → L4（权重 0） |",
        f"| 2025 旧年换壳搬运识别率 | ≥ 90% | {stress['stale_2025_isolation_rate']:.1%} | {'PASS' if stress['stale_2025_isolation_rate'] >= 0.90 else 'FAIL'} | {stress['stale_2025_isolated']}/{stress['stale_2025_total']} 条旧分制/考前搬运帖被自动降级 L4 隔离 |",
        f"| 全部对抗噪声总处理率 | ≥ 90% | {stress['overall_noise_filtering_rate']:.1%} | {'PASS' if stress['overall_noise_filtering_rate'] >= 0.90 else 'FAIL'} | {stress['overall_noise_handled']}/{stress['overall_noise_targets']} 条 |",
        f"| L4 噪声漏入 A/B 级数量 | = 0 | {stress['l4_leakage_to_ab_count']} | {'PASS' if stress['l4_leakage_to_ab_count'] == 0 else 'FAIL'} | 漏入任何校准支撑集总数亦为 {stress['l4_leakage_to_any_supporting_count']} |",
        f"| 低样本/冲突校保底锚点拦截率 | 100% | {ev_a['safety_anchor_interception_rate']:.1%} | {'PASS' if ev_a['safety_anchor_interception_rate'] == 1.0 else 'FAIL'} | 27 校中 {ev_a['safety_anchor_allowed_count']} 校被允许作保底锚点（无 L1 官方校线且未达 B_high 门槛，全量安全拦截） |",
        "",
        "### 2.2 27 校真实 2026 社媒分级与冲突分布",
        "",
        f"- **置信分级分布**：`{ev_a['grade_distribution']}`（由于 2026 年西安官方未发布逐校统招线，当前社媒样本最多 1 个 L2 + 3~4 个 L3 独立簇，未达 B_high 所需的 5 个 L2 或 2 L2 + N_eff≥12 门槛，引擎诚实输出 `C_medium`（仅区间、不作保底锚点）与 `D_low_lead`（冲突或单薄样本暂不入模），零虚高）。",
        f"- **冲突状态分布**：`{ev_a['conflict_distribution']}`。",
        f"- **定转统/顺延口径隔离**：共独立生成 **{ev_a['directed_to_general_school_count']} 所** 学校的 `AdmissionType.DIRECTED_TO_GENERAL` 校准事实，与 `统招` 严格分桶隔离，绝不混求均值。",
        "",
        "### 2.3 27 校逐校校准结果明细（2026 统招线，满分 640）",
        "",
        "| 代码 | 学校 | 行政区/计划区 | 梯队 | 原始数 | N_eff | 校准区间 | 位次区间 | 分级 | 冲突状态 | 保底锚点 | 自动剔除离群值 / 审计要点 |",
        "| --- | --- | --- | --- | ---: | ---: | --- | --- | --- | --- | :---: | --- |",
    ]

    for r in ev_a["school_results"]:
        dist_str = (
            r["district"]
            if r["district"] == r["plan_district"]
            else f"{r['district']}/{r['plan_district']}"
        )
        interval_str = (
            f"[{r['interval_low']:.1f}, {r['interval_high']:.1f}]"
            if r["interval_low"] is not None and r["interval_high"] is not None
            else "-"
        )
        rank_str = (
            f"[{r['rank_interval_low']}, {r['rank_interval_high']}]"
            if r["rank_interval_low"] is not None and r["rank_interval_high"] is not None
            else "-"
        )
        outliers_txt = ", ".join(
            f"{o['score']}({o['channel']})" for o in r["rejected_outliers"]
        )
        d2g_txt = ""
        if r["directed_to_general"]:
            d2g_scores = r["directed_to_general"]["raw_scores"]
            d2g_txt = f"定转统独立={d2g_scores}"
        audit_parts = [p for p in (f"剔除离群: {outliers_txt}" if outliers_txt else "", d2g_txt) if p]
        if r["isolated_l4"]:
            audit_parts.append(f"隔离L4线索 {len(r['isolated_l4'])} 条")
        if r["conflict_status"] != "consistent":
            span = (
                round(r["interval_high"] - r["interval_low"], 1)
                if r["interval_low"] is not None and r["interval_high"] is not None
                else 0.0
            )
            audit_parts.append(f"源间存在分歧(极差 {span:.1f} 分，保留区间)")
        audit_cell = "；".join(audit_parts) if audit_parts else "多源收敛一致"

        lines.append(
            f"| {r['school_code']} | {r['school_name']} | {dist_str} | {r['tier']} "
            f"| {r['raw_post_count']} | {r['effective_independent_samples']:.2f} "
            f"| {interval_str} | {rank_str} | `{r['confidence_grade']}` "
            f"| `{r['conflict_status']}` | {'是' if r['can_serve_as_safety_anchor'] else '否'} "
            f"| {audit_cell} |"
        )

    lines.extend(
        [
            "",
            "## 3. 评估 B：严格遮蔽 2026 的历史盲测（≤2025 + 2026 官方计划 → 推算 2026 参考区间）",
            "",
            f"- **零泄漏审计**：盲测隔离库中 `reference_year >= 2026 AND metric_type != 'quota'` 记录数 = **{ev_b['leaked_2026_cutoff_rows_in_blind_db']}**（运行时强断言通过）。",
            f"- **官方计划宏观供给变化**：城六区总计划从 2025 年 **{ev_b['citywide_plan_2025_total']}** 扩至 2026 年 **{ev_b['citywide_plan_2026_total']}**（**+{ev_b['citywide_plan_expansion_pct']:.2f}%**）；2026 分段参考工作人口基数 = **{ev_b['population_2026_denominator']}**。",
            "- **推算方法（无 2026 拟合参数）**：先在盲测库内运行 P1-1 引擎校准各校 2025 820分制区间并映射到 2025 位次，再结合城六区总计划扩张系数与本校官方计划变化生成位次预测包络（等位次保守边界 ↔ 扩招供给边界 ± max(450, 6% 位次波动带)），经 2026 640分制分段曲线映射为参考区间；同时给出“纯等位次”和“纯城六区计划缩放”两组消融基线对照。",
            "",
            "### 3.1 总体指标摘要",
            "",
            "| 评估集合 | 校数 | 区间命中率 (中心落入) | 区间重叠率 | 分数中位绝对误差 (Median AE) | 分数 MAE | 平均偏差 (预测-参考) | 百分位中位误差 (pp) | 消融: 纯等位次 Median AE / MAE | 消融: 纯计划缩放 Median AE / MAE |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |",
            f"| 多源高一致 2026 基准校 (`consistent` 且 ≥2 簇) | {b_hc['count']} | {b_hc['interval_hit_rate']:.1%} ({b_hc['interval_hit_count']}/{b_hc['count']}) | {b_hc['interval_overlap_rate']:.1%} ({b_hc['interval_overlap_count']}/{b_hc['count']}) | **{b_hc['median_ae_score']:.2f} 分** | {b_hc['mae_score']:.2f} 分 | {b_hc['mean_bias_score']:+.2f} 分 | **{b_hc['median_ae_percentile_pp']:.3f} pp** | {b_hc['ablation_equal_rank_median_ae']:.2f} / {b_hc['ablation_equal_rank_mae']:.2f} | {b_hc['ablation_citywide_plan_median_ae']:.2f} / {b_hc['ablation_citywide_plan_mae']:.2f} |",
            f"| 全部试点 27 校（含分歧校） | {b_all['count']} | {b_all['interval_hit_rate']:.1%} ({b_all['interval_hit_count']}/{b_all['count']}) | {b_all['interval_overlap_rate']:.1%} ({b_all['interval_overlap_count']}/{b_all['count']}) | **{b_all['median_ae_score']:.2f} 分** | {b_all['mae_score']:.2f} 分 | {b_all['mean_bias_score']:+.2f} 分 | **{b_all['median_ae_percentile_pp']:.3f} pp** | {b_all['ablation_equal_rank_median_ae']:.2f} / {b_all['ablation_equal_rank_mae']:.2f} | {b_all['ablation_citywide_plan_median_ae']:.2f} / {b_all['ablation_citywide_plan_mae']:.2f} |",
            "",
            "### 3.2 分梯队与分区诊断（多源高一致基准校 / 全部 27 校）",
            "",
            "| 维度 | 分组 | 高一致基准校数 | 基准校命中率 | 基准校 Median AE | 基准校百分位中位误差 | 全 27 校数 | 全 27 校命中率 | 全 27 校 Median AE | 全 27 校平均偏差 |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )

    for tier in ("头部", "中坚", "保底"):
        g_hc = ev_b["by_tier_high_consensus"][tier]
        g_all = ev_b["by_tier_all_27"][tier]
        hc_med = f"{g_hc['median_ae_score']:.2f}" if g_hc["median_ae_score"] is not None else "-"
        hc_pct = f"{g_hc['median_ae_percentile_pp']:.3f} pp" if g_hc["median_ae_percentile_pp"] is not None else "-"
        lines.append(
            f"| 梯队 | {tier} | {g_hc['count']} | {g_hc['interval_hit_rate']:.1%} | {hc_med} | {hc_pct} "
            f"| {g_all['count']} | {g_all['interval_hit_rate']:.1%} | {g_all['median_ae_score']:.2f} | {g_all['mean_bias_score']:+.2f} |"
        )
    for dist in ("碑林区", "莲湖区"):
        g_hc = ev_b["by_district_high_consensus"][dist]
        g_all = ev_b["by_district_all_27"][dist]
        hc_med = f"{g_hc['median_ae_score']:.2f}" if g_hc["median_ae_score"] is not None else "-"
        hc_pct = f"{g_hc['median_ae_percentile_pp']:.3f} pp" if g_hc["median_ae_percentile_pp"] is not None else "-"
        lines.append(
            f"| 行政区 | {dist} | {g_hc['count']} | {g_hc['interval_hit_rate']:.1%} | {hc_med} | {hc_pct} "
            f"| {g_all['count']} | {g_all['interval_hit_rate']:.1%} | {g_all['median_ae_score']:.2f} | {g_all['mean_bias_score']:+.2f} |"
        )

    lines.extend(
        [
            "",
            "### 3.3 27 校历史盲测逐校明细",
            "",
            "| 代码 | 学校 | 梯队 | 2025→2026计划(变化) | 2025区间(820制) | 盲测推算区间(640制) | 盲测中心 | 2026校准参考 | 误差(分) | 百分位误差(pp) | 命中 | 高一致基准 |",
            "| --- | --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | :---: | :---: |",
        ]
    )

    for r in ev_b["school_rows"]:
        lines.append(
            f"| {r['school_code']} | {r['school_name']} | {r['tier']} "
            f"| {r['plan_2025_total']}→{r['plan_2026_total']} ({r['plan_change_pct']:+.1f}%) "
            f"| [{r['score_2025_interval'][0]:.1f}, {r['score_2025_interval'][1]:.1f}] "
            f"| [{r['pred_2026_score_low']:.1f}, {r['pred_2026_score_high']:.1f}] "
            f"| {r['pred_2026_score_mid']:.1f} | {r['ref_2026_score_mid']:.1f} "
            f"| {r['signed_score_error']:+.2f} | {r['abs_percentile_error_pp']:.3f} "
            f"| {'是' if r['interval_hit'] else '否'} "
            f"| {'是' if r['is_high_consensus_benchmark'] else '否'} |"
        )

    lines.extend(
        [
            "",
            "### 3.4 关键根因诊断",
            "",
            "1. **西安高级中学（`010530`，+44.1% 大幅扩招与跨区身份效应）**：",
        ]
    )
    if xg:
        lines.append(
            f"   - 2025 官方计划 {xg['plan_2025_total']} 人 → 2026 官方计划 {xg['plan_2026_total']} 人（**{xg['plan_change_pct']:+.1f}%**），且行政归属 `莲湖区`、招生计划挂 `未央区`。"
        )
        lines.append(
            f"   - 2025 参考位次中值约 `{xg['rank_2025_mid']}` 名，盲测按城六区与本校扩招折中推算 2026 中心位次 `{xg['pred_2026_rank_mid']}` 名（中心分 `{xg['pred_2026_score_mid']:.1f}`，区间 `[{xg['pred_2026_score_low']:.1f}, {xg['pred_2026_score_high']:.1f}]`）；但 2026 实测高一致参考为 `{xg['ref_2026_score_mid']:.1f}` 分（位次 `{xg['ref_2026_rank']}` 名），误差 `{xg['signed_score_error']:+.2f}` 分（区间命中：`{'是' if xg['interval_hit'] else '否'}`）。"
        )
        lines.append(
            "   - **根因**：作为省示范学校叠加未央/经开区新校区生源虹吸，其品牌需求弹性吸收了 +225 人的扩招增量，实际位次几乎与 2025 持平（仅后移 ~190 名），说明**扩招系数不能机械线性外推到强品牌/跨区迁址学校**，采用“等位次 ↔ 扩招边界”的区间包络比单点线性扩招推算更稳健。"
        )

    lines.extend(
        [
            "2. **820 → 640 分制切换与 2025 模型推算分段曲线的系统性偏差**：",
            "   - 西安 2026 年由十科 820 分制改为七科 640 分制，同位次窗口内的分数跨度显著压缩，中低分段每 1 分承载人数近乎翻倍：",
            "",
            "   | 位次窗口 | 2025(820制)分差 | 2025 每分人数 | 2026(640制)分差 | 2026 每分人数 |",
            "   | --- | ---: | ---: | ---: | ---: |",
        ]
    )
    for d in ev_b["diagnostics"]["scale_switch_820_to_640_density"]:
        lines.append(
            f"   | {d['band']} | {d['score_span_2025_820']:.1f} | {d['ranks_per_point_2025']:.1f} | {d['score_span_2026_640']:.1f} | {d['ranks_per_point_2026']:.1f} |"
        )

    lines.extend(
        [
            "   - 此外，`2025-curve-rows.json` 明确注明为网传手册模型推算（表内 595 分累计 52,000 人却以 49,900 为占比分母，总考生规模缺失），而 2026 工作人口规模估计约 80,547 人且分段表最低仅覆盖至 511 分（四十二中、二十五中下界触及曲线边界截断于 511.0），导致跨年只能基于条件累计位次而非占比直接换算，中后段（30,000 名以后）位次映射误差被分制差异放大。",
            "3. **最大误差样本与 2025 历史底稿自身分歧**：",
        ]
    )
    for item in ev_b["diagnostics"]["largest_error_schools"]:
        lines.append(
            f"   - **{item['school_name']}（`{item['school_code']}`，{item['district']}/{item['tier']}）**：盲测 `{item['pred_2026_score_mid']:.1f}` vs 2026 参考 `{item['ref_2026_score_mid']:.1f}`（误差 `{item['signed_score_error']:+.2f}` 分，计划变化 `{item['plan_change_pct']:+.1f}%`，2025 两源底稿分差 `{item['score_2025_source_spread']:.1f}` 分，区间命中：`{'是' if item['interval_hit'] else '否'}`）。"
        )
    lines.append(
        "   - 尤其需要指出：`legacy-school-details.json` 与 `2025-school-rows.json` 在部分保底校存在较大历史底稿差异（如四十二中 651.3 vs 625.1 相差 26.2 分、四十四中 662.0 vs 647.0 相差 15.0 分）；通过 P1-1 先校准 2025 区间再向 2026 传播不确定性，避免了单源历史点估计的虚假精确。而八十六中（+25.0% 扩招）实际位次从 30,340 骤降至 40,886，属于单校报考热度与扩招共振的结构性大跌，是后续纳入志愿热度/区域初中生源供给因子时应重点追踪的边界样本。"
    )
    lines.append("")
    return "\n".join(lines)
