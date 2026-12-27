"""Preview, atomic commit, auto-recalibration & promotion diff pipeline for social evidence (P2-3).

Strict guarantees:
  1. `preview_social_import` is 100% read-only (zero writes to any table).
  2. `commit_social_import` ONLY reads/writes `raw_admission_evidence` and
     `calibrated_admission_fact` — never touches any of the other 26 business tables.
  3. Single-transaction atomicity: any exception mid-commit or mid-recalibration
     rolls back cleanly with zero partial residue.
  4. Strict idempotency: re-importing identical social posts skips existing
     `raw_admission_evidence` rows (`duplicate_skipped_count`) without duplicating rows
     or churning calibrated fact versions.
  5. Automatically reruns P1-1's 5-step cross-validation engine for affected scopes with
     `supersede_previous=True` (keeping a single active fact per scope) and produces a
     before/after comparison highlighting C/D -> B_high promotions (with
     `can_serve_as_safety_anchor=True` unlock) and red-alert conflict/freeze schools.
"""

from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
import hashlib
from pathlib import Path
from typing import Any, Literal, Sequence

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.evidence_models import CalibratedAdmissionFact, RawAdmissionEvidence
from app.services.evidence_calibration.citywide_loader import (
    build_citywide_2026_calibration_contexts,
    load_citywide_dataset_bundle,
)
from app.services.evidence_calibration.cross_validation_engine import CalibrationConfig
from app.services.evidence_calibration.guardrails import (
    CONFIDENCE_GRADE_LABELS,
    resolve_full_mark_for_year,
)
from app.services.evidence_calibration.llm_extractor import (
    ExtractedCandidateRecord,
    LlmClientFn,
    RejectedCandidateRecord,
    SocialPostInput,
    extract_social_posts,
)
from app.services.evidence_calibration.ops_dashboard import (
    CONFLICT_STATUS_LABELS,
    PLATFORM_LABELS,
)
from app.services.evidence_calibration.pilot_loader import (
    CITY_XIAN,
    default_repo_root,
    find_missing_pilot_evidence_files,
)
from app.services.evidence_calibration.repository import EvidenceCalibrationRepository
from app.services.evidence_calibration.schemas import (
    AdmissionType,
    CalibrationScope,
    ConfidenceGrade,
    ConflictStatus,
    CrossValidationContext,
    EffectiveStatus,
    EvidenceTier,
    HistoricalBaseline,
    MetricType,
    RawEvidenceCreate,
)
from app.services.evidence_calibration.school_resolver import (
    XianSchoolResolver,
    get_xian_school_resolver,
)
from app.services.evidence_calibration.service import EvidenceCalibrationService

ALLOWED_INGESTION_TABLES: tuple[str, str] = (
    RawAdmissionEvidence.__tablename__,
    CalibratedAdmissionFact.__tablename__,
)


# ---------------------------------------------------------------------------
# Preview & Commit Report Schemas
# ---------------------------------------------------------------------------


class PreviewCandidateSummary(BaseModel):
    candidate_id: str
    post_id: str
    status: Literal["valid", "downgraded_l4", "downgraded_marketing"]
    status_reason: str | None = None
    already_exists: bool = False
    school_id: str | None = None
    school_code: str = ""
    school_name: str
    school_name_raw: str
    matched_alias: str | None = None
    campus: str = "本部"
    district: str | None = None
    reference_year: int
    batch: str
    admission_type: str
    metric_type: str
    numeric_min: float | None = None
    numeric_max: float | None = None
    reported_rank: int | None = None
    score_full_mark: float | None = None
    source_platform: str
    source_platform_label: str
    source_url: str | None = None
    author_type: str
    source_tier: str
    has_primary_artifact: bool
    is_ai_summary_without_source: bool
    marketing_risk_score: float
    marketing_signals: list[str] = Field(default_factory=list)
    origin_cluster_key: str | None = None
    content_fingerprint: str | None = None
    validation_flags: list[str] = Field(default_factory=list)
    quote: str | None = None


class AffectedSchoolPreview(BaseModel):
    school_id: str | None = None
    school_code: str = ""
    school_name: str
    campus: str = "本部"
    district: str | None = None
    reference_year: int
    batch: str
    admission_type: str
    metric_type: str
    new_candidate_count: int
    duplicate_candidate_count: int
    effective_new_candidate_count: int
    current_fact_id: str | None = None
    current_confidence_grade: str | None = None
    current_confidence_label: str | None = None
    current_conflict_status: str | None = None
    current_safety_anchor_eligible: bool = False


class ImportStatsSummary(BaseModel):
    input_post_count: int = 0
    extracted_candidate_count: int = 0
    valid_candidate_count: int = 0
    new_candidate_count: int = 0
    duplicate_candidate_count: int = 0
    ai_summary_without_source_l4_count: int = 0
    marketing_downweighted_count: int = 0
    rejected_incomplete_count: int = 0
    rejected_cross_region_count: int = 0
    rejected_ambiguous_count: int = 0
    rejected_hallucination_count: int = 0
    rejected_other_count: int = 0


class SocialImportPreviewReport(BaseModel):
    dry_run: bool = True
    mode_requested: Literal["llm", "rule"]
    mode_used: Literal["llm", "rule"]
    fallback_reason: str | None = None
    stats: ImportStatsSummary
    candidates: list[PreviewCandidateSummary] = Field(default_factory=list)
    rejected_items: list[RejectedCandidateRecord] = Field(default_factory=list)
    affected_schools: list[AffectedSchoolPreview] = Field(default_factory=list)


class SchoolCalibrationDiff(BaseModel):
    fact_id: str
    fact_version: str
    school_id: str | None = None
    school_code: str = ""
    school_name: str
    campus: str = "本部"
    district: str | None = None
    reference_year: int
    batch: str
    admission_type: str
    metric_type: str
    new_evidence_inserted: int = 0
    before_confidence_grade: str | None = None
    before_confidence_label: str | None = None
    after_confidence_grade: str
    after_confidence_label: str
    before_effective_status: str | None = None
    after_effective_status: str
    before_conflict_status: str | None = None
    after_conflict_status: str
    after_conflict_status_label: str
    before_safety_anchor_eligible: bool = False
    after_safety_anchor_eligible: bool = False
    before_n_eff: float | None = None
    after_n_eff: float = 0.0
    before_platform_count: int | None = None
    after_platform_count: int = 0
    before_interval: list[float] | None = None
    after_interval: list[float] | None = None
    after_point_estimate: float | None = None
    outlier_evidence_count: int = 0
    promoted_to_b_high: bool = False
    safety_anchor_unlocked: bool = False
    is_red_alert: bool = False
    conflict_resolution_note: str | None = None


class InterceptionSummary(BaseModel):
    ai_summary_without_source_l4: int = 0
    marketing_downweighted: int = 0
    rejected_incomplete: int = 0
    rejected_cross_region: int = 0
    rejected_ambiguous: int = 0
    rejected_hallucination: int = 0
    rejected_other: int = 0
    outlier_excluded_after_recalc: int = 0


class SocialImportCommitReport(BaseModel):
    dry_run: bool = False
    mode_requested: Literal["llm", "rule"]
    mode_used: Literal["llm", "rule"]
    fallback_reason: str | None = None
    fact_version: str | None = None
    tables_touched: list[str] = Field(default_factory=list)
    input_post_count: int = 0
    extracted_candidate_count: int = 0
    inserted_total_count: int = 0
    inserted_valid_count: int = 0
    duplicate_skipped_count: int = 0
    interception_stats: InterceptionSummary
    school_comparisons: list[SchoolCalibrationDiff] = Field(default_factory=list)
    promoted_to_b_high_schools: list[SchoolCalibrationDiff] = Field(default_factory=list)
    red_alert_schools: list[SchoolCalibrationDiff] = Field(default_factory=list)
    rejected_items: list[RejectedCandidateRecord] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Internal Scope, Context & Snapshot Helpers
# ---------------------------------------------------------------------------


_ScopeKey = tuple[str, str, str, str, int, str, str, str]


def _calibration_scope_for_evidence(ev: RawEvidenceCreate) -> CalibrationScope:
    """Map a raw evidence item to the CalibrationScope that consumes it in P1-1."""
    cal_metric = (
        MetricType.CUTOFF_SCORE
        if ev.metric_type in (MetricType.INDIVIDUAL_ADMITTED, MetricType.INDIVIDUAL_REJECTED)
        else ev.metric_type
    )
    cal_adm = (
        AdmissionType.GENERAL
        if ev.admission_type == AdmissionType.UNKNOWN
        else ev.admission_type
    )
    return CalibrationScope(
        city=ev.city or CITY_XIAN,
        admission_unit=ev.admission_unit,
        district=ev.district,
        plan_district=ev.plan_district,
        school_id=ev.school_id,
        school_name=ev.school_name,
        school_code=(ev.school_code or "").strip(),
        campus=(ev.campus or "").strip(),
        reference_year=int(ev.reference_year or 0),
        batch=ev.batch,
        admission_type=cal_adm,
        metric_type=cal_metric,
    )


def _scope_key(scope: CalibrationScope) -> _ScopeKey:
    return (
        scope.admission_unit,
        scope.school_code,
        scope.school_name,
        scope.campus,
        scope.reference_year,
        scope.batch,
        scope.admission_type.value,
        scope.metric_type.value,
    )


@lru_cache(maxsize=2)
def _cached_citywide_contexts(repo_root_str: str) -> dict[str, CrossValidationContext]:
    """Load citywide 116-school calibration contexts when repository evidence docs exist."""
    root = Path(repo_root_str)
    if find_missing_pilot_evidence_files(root):
        return {}
    bundle = load_citywide_dataset_bundle(root)
    return build_citywide_2026_calibration_contexts(bundle)


async def _build_context_for_scope(
    session: AsyncSession,
    scope: CalibrationScope,
    citywide_contexts: dict[str, CrossValidationContext],
) -> CrossValidationContext:
    """Resolve CrossValidationContext for a scope (docs bundle if present, else DB-only fallback)."""
    if scope.reference_year == 2026 and citywide_contexts:
        ctx = (
            (scope.school_id and citywide_contexts.get(scope.school_id))
            or citywide_contexts.get(scope.school_code)
            or citywide_contexts.get(scope.school_name)
        )
        if ctx is not None:
            return ctx

    # DB-only fallback (strictly reads ONLY raw_admission_evidence) so cloud backend-only works.
    full_mark = resolve_full_mark_for_year(scope.reference_year, scope.city)
    hist_stmt = select(RawAdmissionEvidence).where(
        RawAdmissionEvidence.admission_unit == scope.admission_unit,
        RawAdmissionEvidence.school_name == scope.school_name,
        RawAdmissionEvidence.reference_year < scope.reference_year,
        RawAdmissionEvidence.reference_year >= scope.reference_year - 3,
        RawAdmissionEvidence.metric_type == MetricType.CUTOFF_SCORE.value,
    )
    if scope.school_code:
        hist_stmt = hist_stmt.where(RawAdmissionEvidence.school_code == scope.school_code)
    hist_rows = list((await session.execute(hist_stmt)).scalars().all())
    baselines: list[HistoricalBaseline] = []
    for row in hist_rows:
        if row.numeric_min is not None:
            baselines.append(
                HistoricalBaseline(
                    reference_year=row.reference_year,
                    cutoff_score=row.numeric_min,
                    score_full_mark=row.score_full_mark,
                    cutoff_rank=row.normalized_rank or row.reported_rank,
                    cutoff_percentile=row.normalized_percentile,
                    admission_type=AdmissionType(row.admission_type),
                    is_official=row.source_tier == EvidenceTier.L1.value,
                )
            )
    return CrossValidationContext(
        target_score_full_mark=full_mark,
        historical_baselines=baselines,
    )


async def _find_existing_evidence_ids(
    session: AsyncSession,
    candidates: Sequence[ExtractedCandidateRecord],
) -> set[str]:
    """Read-only lookup of candidate IDs that already exist in `raw_admission_evidence`."""
    if not candidates:
        return set()
    cand_ids = [c.evidence.id for c in candidates]
    existing_ids: set[str] = set()
    chunk_size = 200
    for i in range(0, len(cand_ids), chunk_size):
        chunk = cand_ids[i : i + chunk_size]
        rows = (
            await session.execute(
                select(RawAdmissionEvidence.id).where(RawAdmissionEvidence.id.in_(chunk))
            )
        ).scalars().all()
        existing_ids.update(rows)

    # Secondary check on (source_platform, source_post_id, school_name, reference_year, admission_type, metric_type, numeric_min)
    for cand in candidates:
        if cand.evidence.id in existing_ids or not cand.evidence.source_post_id:
            continue
        ev = cand.evidence
        stmt = select(RawAdmissionEvidence.id).where(
            RawAdmissionEvidence.source_platform == ev.source_platform,
            RawAdmissionEvidence.source_post_id == ev.source_post_id,
            RawAdmissionEvidence.admission_unit == ev.admission_unit,
            RawAdmissionEvidence.school_name == ev.school_name,
            RawAdmissionEvidence.reference_year == (ev.reference_year or 0),
            RawAdmissionEvidence.batch == ev.batch,
            RawAdmissionEvidence.admission_type == ev.admission_type.value,
            RawAdmissionEvidence.metric_type == ev.metric_type.value,
        )
        if ev.school_code is None:
            stmt = stmt.where(RawAdmissionEvidence.school_code.is_(None))
        else:
            stmt = stmt.where(RawAdmissionEvidence.school_code == ev.school_code)
        if ev.campus is None:
            stmt = stmt.where(RawAdmissionEvidence.campus.is_(None))
        else:
            stmt = stmt.where(RawAdmissionEvidence.campus == ev.campus)
        if ev.numeric_min is not None:
            stmt = stmt.where(RawAdmissionEvidence.numeric_min == ev.numeric_min)
        hit = (await session.execute(stmt.limit(1))).scalars().first()
        if hit is not None:
            existing_ids.add(ev.id)

    return existing_ids


def _count_rejections(rejected: Sequence[RejectedCandidateRecord]) -> dict[str, int]:
    counts = {
        "rejected_incomplete": 0,
        "rejected_cross_region": 0,
        "rejected_ambiguous": 0,
        "rejected_hallucination": 0,
        "rejected_other": 0,
    }
    for rej in rejected:
        if rej.reason_code == "rejected_incomplete":
            counts["rejected_incomplete"] += 1
        elif rej.reason_code == "cross_region_school_rejected":
            counts["rejected_cross_region"] += 1
        elif rej.reason_code == "ambiguous_school_rejected":
            counts["rejected_ambiguous"] += 1
        elif rej.reason_code in ("hallucination_ungrounded", "rejected_hallucinated_school"):
            counts["rejected_hallucination"] += 1
        else:
            counts["rejected_other"] += 1
    return counts


def _fact_interval(fact: CalibratedAdmissionFact | None) -> list[float] | None:
    if fact is None or fact.interval_low is None or fact.interval_high is None:
        return None
    return [round(float(fact.interval_low), 2), round(float(fact.interval_high), 2)]


def _snapshot_fact(fact: CalibratedAdmissionFact | None) -> dict[str, Any]:
    if fact is None:
        return {
            "id": None,
            "fact_version": None,
            "confidence_grade": None,
            "confidence_label": None,
            "effective_status": None,
            "conflict_status": None,
            "can_serve_as_safety_anchor": False,
            "n_eff": None,
            "platform_count": None,
            "interval": None,
        }
    return {
        "id": fact.id,
        "fact_version": fact.fact_version,
        "confidence_grade": fact.confidence_grade,
        "confidence_label": CONFIDENCE_GRADE_LABELS.get(fact.confidence_grade, fact.confidence_grade),
        "effective_status": fact.effective_status,
        "conflict_status": fact.conflict_status,
        "can_serve_as_safety_anchor": bool(fact.can_serve_as_safety_anchor),
        "n_eff": round(float(fact.effective_independent_samples), 4),
        "platform_count": int(fact.independent_platform_count),
        "interval": _fact_interval(fact),
    }


def _to_preview_candidate(
    cand: ExtractedCandidateRecord,
    *,
    already_exists: bool,
) -> PreviewCandidateSummary:
    ev = cand.evidence
    return PreviewCandidateSummary(
        candidate_id=ev.id,
        post_id=cand.post_id,
        status=cand.status,
        status_reason=cand.status_reason,
        already_exists=already_exists,
        school_id=ev.school_id,
        school_code=ev.school_code or "",
        school_name=ev.school_name,
        school_name_raw=cand.school_name_raw,
        matched_alias=cand.matched_alias,
        campus=ev.campus or "本部",
        district=ev.district,
        reference_year=int(ev.reference_year or 0),
        batch=ev.batch,
        admission_type=ev.admission_type.value,
        metric_type=ev.metric_type.value,
        numeric_min=ev.numeric_min,
        numeric_max=ev.numeric_max,
        reported_rank=ev.reported_rank,
        score_full_mark=ev.score_full_mark,
        source_platform=ev.source_platform,
        source_platform_label=PLATFORM_LABELS.get(ev.source_platform, ev.source_platform),
        source_url=ev.source_url,
        author_type=ev.author_type.value,
        source_tier=ev.source_tier.value,
        has_primary_artifact=ev.has_primary_artifact,
        is_ai_summary_without_source=ev.is_ai_summary_without_source,
        marketing_risk_score=ev.marketing_risk_score,
        marketing_signals=list(cand.marketing_signals),
        origin_cluster_key=ev.origin_cluster_key,
        content_fingerprint=ev.content_fingerprint,
        validation_flags=list(ev.validation_flags_json),
        quote=cand.quote,
    )


# ---------------------------------------------------------------------------
# Public Pipeline Functions: preview_social_import & commit_social_import
# ---------------------------------------------------------------------------


async def preview_social_import(
    session: AsyncSession,
    items: Sequence[SocialPostInput | dict[str, Any]],
    *,
    mode: Literal["llm", "rule"] = "rule",
    llm_client: LlmClientFn | None = None,
    resolver: XianSchoolResolver | None = None,
    repo_root: Path | None = None,
) -> SocialImportPreviewReport:
    """Strictly read-only preview of social post extraction, rejections & affected schools."""
    extraction = await extract_social_posts(
        items,
        mode=mode,
        llm_client=llm_client,
        resolver=resolver,
        repo_root=repo_root,
    )

    existing_ids = await _find_existing_evidence_ids(session, extraction.candidates)
    repo = EvidenceCalibrationRepository(session)

    # Group candidates by affected calibration scope.
    scope_map: dict[_ScopeKey, CalibrationScope] = {}
    scope_counts: dict[_ScopeKey, dict[str, int]] = {}
    preview_candidates: list[PreviewCandidateSummary] = []

    for cand in extraction.candidates:
        exists = cand.evidence.id in existing_ids
        preview_candidates.append(_to_preview_candidate(cand, already_exists=exists))

        scope = _calibration_scope_for_evidence(cand.evidence)
        skey = _scope_key(scope)
        scope_map[skey] = scope
        bucket = scope_counts.setdefault(
            skey, {"new": 0, "dup": 0, "effective_new": 0}
        )
        if exists:
            bucket["dup"] += 1
        else:
            bucket["new"] += 1
            if not cand.evidence.is_ai_summary_without_source and cand.evidence.source_tier != EvidenceTier.L4:
                bucket["effective_new"] += 1

    affected_schools: list[AffectedSchoolPreview] = []
    for skey, scope in scope_map.items():
        current_fact = await repo.get_calibrated_fact(
            admission_unit=scope.admission_unit,
            school_code=scope.school_code,
            school_name=scope.school_name,
            campus=scope.campus,
            reference_year=scope.reference_year,
            batch=scope.batch,
            admission_type=scope.admission_type.value,
            metric_type=scope.metric_type.value,
        )
        snap = _snapshot_fact(current_fact)
        cnts = scope_counts[skey]
        affected_schools.append(
            AffectedSchoolPreview(
                school_id=scope.school_id,
                school_code=scope.school_code,
                school_name=scope.school_name,
                campus=scope.campus,
                district=scope.district,
                reference_year=scope.reference_year,
                batch=scope.batch,
                admission_type=scope.admission_type.value,
                metric_type=scope.metric_type.value,
                new_candidate_count=cnts["new"],
                duplicate_candidate_count=cnts["dup"],
                effective_new_candidate_count=cnts["effective_new"],
                current_fact_id=snap["id"],
                current_confidence_grade=snap["confidence_grade"],
                current_confidence_label=snap["confidence_label"],
                current_conflict_status=snap["conflict_status"],
                current_safety_anchor_eligible=snap["can_serve_as_safety_anchor"],
            )
        )

    affected_schools.sort(key=lambda s: (s.district or "", s.school_name, s.admission_type))

    rej_counts = _count_rejections(extraction.rejected)
    stats = ImportStatsSummary(
        input_post_count=len(items),
        extracted_candidate_count=len(extraction.candidates),
        valid_candidate_count=sum(1 for c in extraction.candidates if c.status == "valid"),
        new_candidate_count=sum(1 for c in preview_candidates if not c.already_exists),
        duplicate_candidate_count=sum(1 for c in preview_candidates if c.already_exists),
        ai_summary_without_source_l4_count=sum(
            1 for c in extraction.candidates if c.status == "downgraded_l4"
        ),
        marketing_downweighted_count=sum(
            1 for c in extraction.candidates if c.status == "downgraded_marketing"
        ),
        rejected_incomplete_count=rej_counts["rejected_incomplete"],
        rejected_cross_region_count=rej_counts["rejected_cross_region"],
        rejected_ambiguous_count=rej_counts["rejected_ambiguous"],
        rejected_hallucination_count=rej_counts["rejected_hallucination"],
        rejected_other_count=rej_counts["rejected_other"],
    )

    return SocialImportPreviewReport(
        dry_run=True,
        mode_requested=extraction.mode_requested,
        mode_used=extraction.mode_used,
        fallback_reason=extraction.fallback_reason,
        stats=stats,
        candidates=preview_candidates,
        rejected_items=extraction.rejected,
        affected_schools=affected_schools,
    )


async def commit_social_import(
    session: AsyncSession,
    items: Sequence[SocialPostInput | dict[str, Any]],
    *,
    mode: Literal["llm", "rule"] = "rule",
    fact_version: str | None = None,
    llm_client: LlmClientFn | None = None,
    resolver: XianSchoolResolver | None = None,
    repo_root: Path | None = None,
    config: CalibrationConfig | None = None,
    commit: bool = True,
) -> SocialImportCommitReport:
    """Atomically ingest social evidence into `raw_admission_evidence`, rerun P1-1 engine,
    supersede prior active facts, and return the before/after promotion & alert diff.

    Strictly touches ONLY `raw_admission_evidence` and `calibrated_admission_fact`.
    Rolls back the entire transaction on any failure.
    """
    extraction = await extract_social_posts(
        items,
        mode=mode,
        llm_client=llm_client,
        resolver=resolver,
        repo_root=repo_root,
    )

    root = Path(repo_root).expanduser().resolve() if repo_root is not None else default_repo_root()
    citywide_contexts = _cached_citywide_contexts(str(root))
    repo = EvidenceCalibrationRepository(session)
    cal_service = EvidenceCalibrationService(session, config=config)

    existing_ids = await _find_existing_evidence_ids(session, extraction.candidates)

    # Prepare scopes and before-snapshots BEFORE mutating anything.
    scope_map: dict[_ScopeKey, CalibrationScope] = {}
    scope_new_counts: dict[_ScopeKey, int] = {}
    to_insert: list[ExtractedCandidateRecord] = []
    duplicate_skipped = 0

    for cand in extraction.candidates:
        scope = _calibration_scope_for_evidence(cand.evidence)
        skey = _scope_key(scope)
        scope_map[skey] = scope
        scope_new_counts.setdefault(skey, 0)
        if cand.evidence.id in existing_ids:
            duplicate_skipped += 1
        else:
            to_insert.append(cand)
            scope_new_counts[skey] += 1

    before_snapshots: dict[_ScopeKey, dict[str, Any]] = {}
    before_fact_rows: dict[_ScopeKey, CalibratedAdmissionFact | None] = {}
    for skey, scope in scope_map.items():
        prev_fact = await repo.get_calibrated_fact(
            admission_unit=scope.admission_unit,
            school_code=scope.school_code,
            school_name=scope.school_name,
            campus=scope.campus,
            reference_year=scope.reference_year,
            batch=scope.batch,
            admission_type=scope.admission_type.value,
            metric_type=scope.metric_type.value,
        )
        before_fact_rows[skey] = prev_fact
        before_snapshots[skey] = _snapshot_fact(prev_fact)

    # Determine target fact_version for recalibration.
    resolved_fact_version = (fact_version or "").strip() or None
    if resolved_fact_version is None and to_insert:
        batch_sig = hashlib.sha1(
            ",".join(sorted(c.evidence.id for c in to_insert)).encode("utf-8")
        ).hexdigest()[:8]
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        resolved_fact_version = f"social_{stamp}_{batch_sig}"

    inserted_valid_count = 0
    inserted_total_count = 0
    school_diffs: list[SchoolCalibrationDiff] = []
    tables_touched: list[str] = []

    try:
        # 1. Insert ONLY non-duplicate raw evidence rows inside the active transaction.
        for cand in to_insert:
            ev = cand.evidence
            row = RawAdmissionEvidence(
                id=ev.id,
                capture_time=ev.capture_time,
                publish_time=ev.publish_time,
                source_platform=ev.source_platform,
                source_url=ev.source_url,
                source_post_id=ev.source_post_id,
                author_id_hash=ev.author_id_hash,
                author_type=ev.author_type.value,
                source_tier=ev.source_tier.value,
                has_primary_artifact=ev.has_primary_artifact,
                is_ai_summary_without_source=ev.is_ai_summary_without_source,
                source_id=ev.source_id,
                evidence_id=ev.evidence_id,
                city=ev.city,
                admission_unit=ev.admission_unit,
                district=ev.district,
                plan_district=ev.plan_district,
                school_id=ev.school_id,
                school_name=ev.school_name,
                school_code=ev.school_code,
                campus=ev.campus,
                reference_year=ev.reference_year or 0,
                batch=ev.batch,
                admission_type=ev.admission_type.value,
                metric_type=ev.metric_type.value,
                raw_value=ev.raw_value,
                numeric_min=ev.numeric_min,
                numeric_max=ev.numeric_max,
                score_full_mark=ev.score_full_mark,
                score_basis=ev.score_basis.value,
                reported_rank=ev.reported_rank,
                normalized_rank=ev.normalized_rank,
                normalized_percentile=ev.normalized_percentile,
                conditions_json=dict(ev.conditions_json),
                content_fingerprint=ev.content_fingerprint,
                origin_cluster_key=ev.origin_cluster_key,
                marketing_risk_score=ev.marketing_risk_score,
                stale_repost_flag=ev.stale_repost_flag,
                validation_flags_json=list(ev.validation_flags_json),
                raw_payload_json=dict(ev.raw_payload_json),
            )
            session.add(row)
            inserted_total_count += 1
            if not ev.is_ai_summary_without_source and ev.source_tier != EvidenceTier.L4:
                inserted_valid_count += 1

        if inserted_total_count > 0:
            await session.flush()
            tables_touched.append(RawAdmissionEvidence.__tablename__)

        # 2. Recalibrate affected scopes with supersede_previous=True.
        recalibrated_any = False
        for skey, scope in scope_map.items():
            before_snap = before_snapshots[skey]
            prev_fact = before_fact_rows[skey]
            new_for_scope = scope_new_counts.get(skey, 0)

            # Pure idempotent skip when 0 new rows were inserted for this scope AND an active fact
            # already exists AND caller did not explicitly request a new fact_version.
            if new_for_scope == 0 and prev_fact is not None and not fact_version:
                after_fact = prev_fact
            else:
                ctx = await _build_context_for_scope(session, scope, citywide_contexts)
                target_version = resolved_fact_version or (
                    prev_fact.fact_version if prev_fact is not None else "social_v1"
                )
                # Ensure a fresh version name when superseding an older active fact with new evidence
                # so the previous version is preserved as `superseded` for full audit traceability.
                if (
                    prev_fact is not None
                    and new_for_scope > 0
                    and target_version == prev_fact.fact_version
                    and not fact_version
                ):
                    target_version = f"{target_version}_r1"

                after_fact = await cal_service.calibrate_scope(
                    scope,
                    context=ctx,
                    fact_version=target_version,
                    supersede_previous=True,
                    include_individual_brackets=True,
                    backfill_raw_flags=True,
                    commit=False,
                )
                recalibrated_any = True

            after_grade = after_fact.confidence_grade
            after_status = after_fact.effective_status
            after_conflict = after_fact.conflict_status
            after_anchor = bool(after_fact.can_serve_as_safety_anchor)

            before_grade = before_snap["confidence_grade"]
            before_anchor = bool(before_snap["can_serve_as_safety_anchor"])

            promoted_to_b = (
                before_grade in (None, ConfidenceGrade.C_MEDIUM.value, ConfidenceGrade.D_LOW_LEAD.value)
                and after_grade == ConfidenceGrade.B_HIGH.value
            )
            anchor_unlocked = (not before_anchor) and after_anchor
            is_red_alert = (
                after_status == EffectiveStatus.FROZEN_ANOMALY.value
                or after_conflict in (ConflictStatus.FROZEN_ANOMALY.value, ConflictStatus.MAJOR_CONFLICT.value)
            )

            school_diffs.append(
                SchoolCalibrationDiff(
                    fact_id=after_fact.id,
                    fact_version=after_fact.fact_version,
                    school_id=scope.school_id,
                    school_code=scope.school_code,
                    school_name=scope.school_name,
                    campus=scope.campus,
                    district=scope.district,
                    reference_year=scope.reference_year,
                    batch=scope.batch,
                    admission_type=scope.admission_type.value,
                    metric_type=scope.metric_type.value,
                    new_evidence_inserted=new_for_scope,
                    before_confidence_grade=before_grade,
                    before_confidence_label=before_snap["confidence_label"],
                    after_confidence_grade=after_grade,
                    after_confidence_label=CONFIDENCE_GRADE_LABELS.get(after_grade, after_grade),
                    before_effective_status=before_snap["effective_status"],
                    after_effective_status=after_status,
                    before_conflict_status=before_snap["conflict_status"],
                    after_conflict_status=after_conflict,
                    after_conflict_status_label=CONFLICT_STATUS_LABELS.get(after_conflict, after_conflict),
                    before_safety_anchor_eligible=before_anchor,
                    after_safety_anchor_eligible=after_anchor,
                    before_n_eff=before_snap["n_eff"],
                    after_n_eff=round(float(after_fact.effective_independent_samples), 4),
                    before_platform_count=before_snap["platform_count"],
                    after_platform_count=int(after_fact.independent_platform_count),
                    before_interval=before_snap["interval"],
                    after_interval=_fact_interval(after_fact),
                    after_point_estimate=(
                        round(float(after_fact.point_estimate), 2)
                        if after_fact.point_estimate is not None
                        else None
                    ),
                    outlier_evidence_count=len(after_fact.outlier_evidence_ids_json or []),
                    promoted_to_b_high=promoted_to_b,
                    safety_anchor_unlocked=anchor_unlocked,
                    is_red_alert=is_red_alert,
                    conflict_resolution_note=after_fact.conflict_resolution_note,
                )
            )

        if recalibrated_any:
            tables_touched.append(CalibratedAdmissionFact.__tablename__)

        if commit:
            await session.commit()
    except Exception:
        await session.rollback()
        raise

    school_diffs.sort(
        key=lambda d: (
            0 if d.promoted_to_b_high else (1 if d.is_red_alert else 2),
            d.district or "",
            d.school_name,
            d.admission_type,
        )
    )

    promoted_list = [d for d in school_diffs if d.promoted_to_b_high]
    red_alerts = [d for d in school_diffs if d.is_red_alert]
    rej_counts = _count_rejections(extraction.rejected)

    interception = InterceptionSummary(
        ai_summary_without_source_l4=sum(
            1 for c in extraction.candidates if c.status == "downgraded_l4"
        ),
        marketing_downweighted=sum(
            1 for c in extraction.candidates if c.status == "downgraded_marketing"
        ),
        rejected_incomplete=rej_counts["rejected_incomplete"],
        rejected_cross_region=rej_counts["rejected_cross_region"],
        rejected_ambiguous=rej_counts["rejected_ambiguous"],
        rejected_hallucination=rej_counts["rejected_hallucination"],
        rejected_other=rej_counts["rejected_other"],
        outlier_excluded_after_recalc=sum(d.outlier_evidence_count for d in school_diffs),
    )

    return SocialImportCommitReport(
        dry_run=False,
        mode_requested=extraction.mode_requested,
        mode_used=extraction.mode_used,
        fallback_reason=extraction.fallback_reason,
        fact_version=resolved_fact_version,
        tables_touched=tables_touched,
        input_post_count=len(items),
        extracted_candidate_count=len(extraction.candidates),
        inserted_total_count=inserted_total_count,
        inserted_valid_count=inserted_valid_count,
        duplicate_skipped_count=duplicate_skipped,
        interception_stats=interception,
        school_comparisons=school_diffs,
        promoted_to_b_high_schools=promoted_list,
        red_alert_schools=red_alerts,
        rejected_items=extraction.rejected,
    )
