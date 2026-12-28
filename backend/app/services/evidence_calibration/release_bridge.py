"""Safe bridge from calibrated_admission_fact (A_official / B_high only) to DataRelease.

Strictly enforces hard gating:
  - Only `effective_status == 'active'`, `conflict_status != 'frozen_anomaly'`,
    `can_enter_prediction_model is True`, and `confidence_grade in ('A_official', 'B_high')`
    are eligible to enter a production `DataRelease`.
  - `C_medium`, `D_low_lead`, `frozen_anomaly`, `superseded`, `downgraded`, and
    `can_enter_prediction_model == False` records are 100% intercepted.
  - Legacy `DataFact.confidence` enum (`official` / `verified` / `observation`) is
    strictly preserved via one-way mapping:
      `A_official -> 'official'`
      `B_high     -> 'verified'`
  - Preview (`preview_calibrated_release`) is strictly read-only (zero DB writes).
  - Publish (`publish_calibrated_release`) and rollback (`rollback_calibrated_release`)
    are single-transaction atomic and preserve immutable `DataRelease` history as well
    as all untouched schools, rank curves, plans, and policies in the active release.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import math
import re
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.evidence_models import CalibratedAdmissionFact, RawAdmissionEvidence
from app.domain.models import DataEvidence, DataFact, DataRelease
from app.domain.schemas import DataReleaseCreate
from app.repositories.data_repository import DataRepository
from app.services.data_service import DataService
from app.services.evidence_calibration.guardrails import (
    CONFIDENCE_GRADE_LABELS,
    resolve_full_mark_for_year,
)
from app.services.evidence_calibration.schemas import (
    AdmissionType,
    ConfidenceGrade,
    ConflictStatus,
    EffectiveStatus,
    MetricType,
)
from app.services.position_engine import PositionEngine

ELIGIBLE_CONFIDENCE_GRADES: frozenset[str] = frozenset(
    {ConfidenceGrade.A_OFFICIAL.value, ConfidenceGrade.B_HIGH.value}
)

ELIGIBLE_WITH_C_MEDIUM_GRADES: frozenset[str] = frozenset(
    {
        ConfidenceGrade.A_OFFICIAL.value,
        ConfidenceGrade.B_HIGH.value,
        ConfidenceGrade.C_MEDIUM.value,
    }
)

GRADE_TO_DATA_FACT_CONFIDENCE: dict[str, Literal["official", "verified", "observation"]] = {
    ConfidenceGrade.A_OFFICIAL.value: "official",
    ConfidenceGrade.B_HIGH.value: "verified",
    ConfidenceGrade.C_MEDIUM.value: "observation",
}

_DISALLOWED_C_MEDIUM_CONFLICTS: frozenset[str] = frozenset(
    {
        ConflictStatus.FROZEN_ANOMALY.value,
        ConflictStatus.BIMODAL_SPLIT.value,
        ConflictStatus.MAJOR_CONFLICT.value,
        ConflictStatus.INSUFFICIENT.value,
    }
)

INTERCEPT_REASON_LABELS: dict[str, str] = {
    "superseded": "已替代旧版本（superseded）",
    "frozen_anomaly": "异常熔断冻结（frozen_anomaly）",
    "downgraded": "已降级非活跃状态",
    "C_medium": "C级中置信（默认模式未勾选纳入多源参考 C 级，已拦截）",
    "bimodal_or_conflict": "存在双峰分歧或严重冲突（禁止入预测包）",
    "D_low_lead": "D级低置信线索（强制拦截，禁入预测包）",
    "model_entry_blocked": "未通过入模资格校验（can_enter_prediction_model=false）",
    "invalid_score": "缺少有效数值分数估计",
}

_PREVIOUS_RELEASE_MARKER_RE = re.compile(r"previous_release_id=([A-Za-z0-9_-]+)")
_ROLLED_BACK_TO_MARKER_RE = re.compile(r"rolled_back_to_release_id=([A-Za-z0-9_-]+)")
_ALLOWED_UNIFIED_BATCHES: frozenset[str] = frozenset(
    {"第一批次", "第二批次", "正常批", "普通批"}
)


class ReleaseSummary(BaseModel):
    id: str
    name: str
    region: str
    reference_year: int
    environment: str
    data_purpose: str
    usable_for_prediction: bool
    published_at: str
    published_by: str
    fact_count: int
    notes: str | None = None
    previous_release_id: str | None = None
    rolled_back_to_release_id: str | None = None


class GateBlocker(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class InterceptedFactSummary(BaseModel):
    calibrated_fact_id: str
    fact_version: str
    school_name: str
    school_code: str = ""
    campus: str = ""
    district: str = ""
    batch: str = ""
    admission_type: str = ""
    confidence_grade: str
    effective_status: str
    conflict_status: str
    can_enter_prediction_model: bool
    intercept_reason: str
    intercept_reason_label: str


class CalibratedReleaseDiffItem(BaseModel):
    action: Literal["added", "updated", "unchanged"]
    calibrated_fact_id: str
    fact_version: str
    engine_version: str
    school_name: str
    school_code: str
    campus: str
    district: str = ""
    admission_unit: str
    batch: str
    admission_type: str
    confidence_grade: Literal["A_official", "B_high", "C_medium"]
    confidence_label: str
    mapped_data_fact_confidence: Literal["official", "verified", "observation"]
    old_fact_id: str | None = None
    old_score: float | None = None
    old_confidence: str | None = None
    old_source: str | None = None
    new_score: float
    interval_low: float | None = None
    interval_high: float | None = None
    delta_score: float | None = None
    full_mark: float | None = None
    derived_rank: int | None = None
    effective_independent_samples: float
    independent_platform_count: int
    independent_cluster_count: int
    raw_post_count: int
    can_serve_as_safety_anchor: bool


class PreservedFactsSummary(BaseModel):
    total_preserved_facts: int = 0
    preserved_other_school_cutoffs: int = 0
    preserved_curve_facts: int = 0
    preserved_plan_facts: int = 0
    preserved_policy_facts: int = 0
    preserved_other_facts: int = 0


class CalibratedReleasePreviewReport(BaseModel):
    region: str
    reference_year: int
    admission_type: str
    include_active_c_medium: bool = False
    current_release: ReleaseSummary | None = None
    rollback_candidates: list[ReleaseSummary] = Field(default_factory=list)
    scanned_total: int = 0
    eligible_count: int = 0
    eligible_high_confidence_count: int = 0
    eligible_c_medium_count: int = 0
    added_count: int = 0
    updated_count: int = 0
    unchanged_count: int = 0
    changed_count: int = 0
    intercepted_counts: dict[str, int] = Field(default_factory=dict)
    intercepted_items: list[InterceptedFactSummary] = Field(default_factory=list)
    diff_items: list[CalibratedReleaseDiffItem] = Field(default_factory=list)
    preserved_summary: PreservedFactsSummary = Field(default_factory=PreservedFactsSummary)
    can_publish: bool = False
    blocking_reasons: list[GateBlocker] = Field(default_factory=list)
    preview_digest: str


class CalibratedReleasePublishReport(BaseModel):
    release: ReleaseSummary
    previous_release_id: str | None = None
    include_active_c_medium: bool = False
    published_fact_count: int
    eligible_high_confidence_count: int = 0
    eligible_c_medium_count: int = 0
    published_high_confidence_count: int = 0
    published_c_medium_count: int = 0
    added_count: int
    updated_count: int
    unchanged_count: int
    preserved_summary: PreservedFactsSummary
    intercepted_counts: dict[str, int]
    published_calibrated_fact_ids: list[str]
    published_data_fact_ids: list[str]
    actor: str
    release_note: str


class CalibratedReleaseRollbackReport(BaseModel):
    new_release: ReleaseSummary
    rolled_back_from_release_id: str | None = None
    rolled_back_to_release_id: str
    restored_fact_count: int
    synced_calibrated_facts_count: int
    actor: str
    reason: str
    rolled_back_at: str


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _format_iso(value: datetime | None) -> str:
    if value is None:
        return ""
    return _as_utc(value).isoformat()


def _parse_marker(notes: str | None, pattern: re.Pattern[str]) -> str | None:
    if not notes:
        return None
    match = pattern.search(notes)
    return match.group(1) if match else None


def _matches_region_scope(row: CalibratedAdmissionFact, region: str) -> bool:
    norm_region = (region or "").strip()
    if norm_region in ("西安", "西安城六区"):
        return row.admission_unit in ("西安", "西安城六区") or (
            row.city == "西安" and row.admission_unit in ("西安", "西安城六区")
        )
    return row.admission_unit == norm_region or row.city == norm_region


def _normalize_campus(campus: str | None) -> str:
    cleaned = (campus or "").strip()
    return cleaned or "本部"


def _normalize_batch(batch: str | None) -> str:
    cleaned = (batch or "").strip()
    return cleaned or "第二批次"


def _extract_valid_score(row: CalibratedAdmissionFact) -> tuple[float | None, float | None, float | None]:
    low = float(row.interval_low) if row.interval_low is not None and math.isfinite(float(row.interval_low)) else None
    high = float(row.interval_high) if row.interval_high is not None and math.isfinite(float(row.interval_high)) else None
    if low is not None and high is not None and low > high:
        low, high = high, low

    score: float | None = None
    if row.point_estimate is not None and math.isfinite(float(row.point_estimate)) and float(row.point_estimate) > 0:
        score = round(float(row.point_estimate), 2)
    elif low is not None and high is not None and low > 0 and high > 0:
        score = round((low + high) / 2.0, 2)
    return (
        score,
        round(low, 2) if low is not None else None,
        round(high, 2) if high is not None else None,
    )


def _classify_interception(
    row: CalibratedAdmissionFact,
    *,
    include_active_c_medium: bool = False,
) -> str | None:
    """Return interception reason code if row is NOT eligible, else None."""
    eff = (row.effective_status or "").strip()
    conflict = (row.conflict_status or "").strip()
    grade = (row.confidence_grade or "").strip()

    if eff == EffectiveStatus.SUPERSEDED.value:
        return "superseded"
    if eff == EffectiveStatus.FROZEN_ANOMALY.value or conflict == ConflictStatus.FROZEN_ANOMALY.value:
        return "frozen_anomaly"
    if eff != EffectiveStatus.ACTIVE.value:
        return "downgraded"
    if grade == ConfidenceGrade.D_LOW_LEAD.value:
        return "D_low_lead"
    if grade == ConfidenceGrade.C_MEDIUM.value:
        if not include_active_c_medium:
            return "C_medium"
        if conflict in _DISALLOWED_C_MEDIUM_CONFLICTS:
            return "bimodal_or_conflict"
    elif grade not in ELIGIBLE_CONFIDENCE_GRADES:
        return "D_low_lead"
    if not bool(row.can_enter_prediction_model):
        return "model_entry_blocked"
    score, _, _ = _extract_valid_score(row)
    if score is None:
        return "invalid_score"
    return None


def _derive_curve_rank(
    *,
    score: float,
    full_mark: float | None,
    admission_unit: str,
    curve_fact: DataFact | None,
) -> tuple[int | None, float | None, str | None]:
    """Compute curve-derived rank compatible with DataService.publish_release if curve matches."""
    if curve_fact is None:
        return None, full_mark, None
    curve_unit = (curve_fact.scope or {}).get("admission_unit")
    if curve_unit != admission_unit:
        return None, full_mark, None
    curve_value = curve_fact.value or {}
    raw_points = curve_value.get("points") or []
    curve_max_score = curve_value.get("max_score")
    if not isinstance(curve_max_score, (int, float)) or isinstance(curve_max_score, bool):
        return None, full_mark, None
    if full_mark is not None and abs(float(full_mark) - float(curve_max_score)) > 1e-6:
        # Never derive rank from an incompatible full-mark scale (e.g. 820 vs 640).
        return None, full_mark, None

    parsed_points: list[tuple[float, int]] = []
    for pt in raw_points:
        if isinstance(pt, (list, tuple)) and len(pt) == 2:
            parsed_points.append((float(pt[0]), int(pt[1])))
    if len(parsed_points) < 2:
        return None, full_mark, None

    est = PositionEngine(tuple(parsed_points)).estimate(score)
    candidate_count = curve_value.get("candidate_count")
    if (
        isinstance(est.rank, int)
        and est.rank > 0
        and (not isinstance(candidate_count, int) or est.rank <= candidate_count)
    ):
        # Return exact curve max_score object so DataService.publish_release equality matches.
        return est.rank, curve_max_score, curve_fact.id
    return None, full_mark, None


def _build_release_summary(release: DataRelease, fact_count: int) -> ReleaseSummary:
    return ReleaseSummary(
        id=release.id,
        name=release.name,
        region=release.region,
        reference_year=release.reference_year,
        environment=release.environment,
        data_purpose=release.data_purpose,
        usable_for_prediction=bool(release.usable_for_prediction),
        published_at=_format_iso(release.published_at),
        published_by=release.published_by,
        fact_count=fact_count,
        notes=release.notes,
        previous_release_id=_parse_marker(release.notes, _PREVIOUS_RELEASE_MARKER_RE),
        rolled_back_to_release_id=_parse_marker(release.notes, _ROLLED_BACK_TO_MARKER_RE),
    )


def _match_existing_cutoff(
    *,
    existing_cutoffs: list[DataFact],
    admission_unit: str,
    school_code: str,
    school_name: str,
    campus: str,
    batch: str,
    admission_type: str,
) -> list[DataFact]:
    """Find existing cutoff DataFact(s) in current release representing the same school/route."""
    exact_canonical: list[DataFact] = []
    code_campus_route: list[DataFact] = []
    name_campus_route: list[DataFact] = []

    for fact in existing_cutoffs:
        sc = fact.scope or {}
        f_unit = (sc.get("admission_unit") or "").strip()
        f_code = (sc.get("school_code") or "").strip()
        f_campus = _normalize_campus(sc.get("campus"))
        f_batch = (sc.get("batch") or "").strip()
        f_type = (sc.get("admission_type") or "").strip()

        if (
            f_unit == admission_unit
            and f_code == school_code
            and f_campus == campus
            and f_batch == batch
            and f_type == admission_type
        ):
            exact_canonical.append(fact)
            continue

        if (
            school_code
            and f_code == school_code
            and f_campus == campus
            and (f_type == admission_type or not f_type)
            and (not f_batch or f_batch == batch)
        ):
            code_campus_route.append(fact)
            continue

        if (
            not f_code
            and fact.entity_name.strip() == school_name.strip()
            and f_campus == campus
            and (f_type == admission_type or not f_type)
        ):
            name_campus_route.append(fact)

    if exact_canonical:
        return exact_canonical + [f for f in code_campus_route if f.id not in {x.id for x in exact_canonical}]
    if code_campus_route:
        return code_campus_route
    return name_campus_route


async def _load_production_forecast_releases(
    session: AsyncSession,
    *,
    region: str,
    reference_year: int,
    limit: int = 20,
) -> list[DataRelease]:
    stmt = (
        select(DataRelease)
        .where(
            DataRelease.region == region,
            DataRelease.reference_year == reference_year,
            DataRelease.environment == "production",
            DataRelease.data_purpose == "forecast",
            DataRelease.usable_for_prediction.is_(True),
        )
        .order_by(desc(DataRelease.published_at), desc(DataRelease.id))
        .limit(limit)
    )
    return list((await session.scalars(stmt)).all())


async def _analyze_release_bridge(
    session: AsyncSession,
    *,
    region: str = "西安",
    reference_year: int = 2026,
    admission_type: str = AdmissionType.GENERAL.value,
    include_active_c_medium: bool = False,
) -> tuple[
    CalibratedReleasePreviewReport,
    DataRelease | None,
    list[tuple[CalibratedAdmissionFact, CalibratedReleaseDiffItem, list[str]]],
    DataFact | None,
]:
    """Read-only inspection shared by preview & publish (zero DB writes)."""
    repo = DataRepository(session)
    current_release = await repo.latest_release(region, reference_year)
    current_facts: list[DataFact] = (
        await repo.all_facts_in_release(current_release.id) if current_release else []
    )

    all_recent_releases = await _load_production_forecast_releases(
        session, region=region, reference_year=reference_year, limit=20
    )
    current_summary = (
        _build_release_summary(current_release, len(current_facts))
        if current_release is not None
        else None
    )
    rollback_candidates: list[ReleaseSummary] = []
    for rel in all_recent_releases:
        if current_release is not None and rel.id == current_release.id:
            continue
        rollback_candidates.append(
            _build_release_summary(rel, await repo.release_fact_count(rel.id))
        )

    # Identify active curve fact (if present) for curve-derived rank calculation
    curve_facts = [
        f
        for f in current_facts
        if f.fact_type == "admission" and f.field == "一分一段参考点"
    ]
    active_curve: DataFact | None = curve_facts[0] if len(curve_facts) == 1 else None

    existing_cutoffs = [
        f
        for f in current_facts
        if f.fact_type == "admission" and f.field == "录取参考线"
    ]

    # Scan all calibrated facts for this year + admission_type + cutoff_score
    stmt = (
        select(CalibratedAdmissionFact)
        .where(
            CalibratedAdmissionFact.reference_year == reference_year,
            CalibratedAdmissionFact.admission_type == admission_type,
            CalibratedAdmissionFact.metric_type == MetricType.CUTOFF_SCORE.value,
        )
        .order_by(
            CalibratedAdmissionFact.school_code.asc(),
            CalibratedAdmissionFact.school_name.asc(),
            CalibratedAdmissionFact.calibrated_at.desc(),
            CalibratedAdmissionFact.id.asc(),
        )
    )
    scanned_rows = [
        row
        for row in (await session.scalars(stmt)).all()
        if _matches_region_scope(row, region)
    ]

    intercepted_counts: dict[str, int] = {
        "C_medium": 0,
        "bimodal_or_conflict": 0,
        "D_low_lead": 0,
        "frozen_anomaly": 0,
        "superseded": 0,
        "downgraded": 0,
        "model_entry_blocked": 0,
        "invalid_score": 0,
        "total_intercepted": 0,
    }
    intercepted_items: list[InterceptedFactSummary] = []
    eligible_rows: list[CalibratedAdmissionFact] = []

    for row in scanned_rows:
        reason = _classify_interception(row, include_active_c_medium=include_active_c_medium)
        if reason is not None:
            intercepted_counts[reason] = intercepted_counts.get(reason, 0) + 1
            intercepted_counts["total_intercepted"] += 1
            intercepted_items.append(
                InterceptedFactSummary(
                    calibrated_fact_id=row.id,
                    fact_version=row.fact_version,
                    school_name=row.school_name,
                    school_code=row.school_code or "",
                    campus=row.campus or "",
                    district=row.district or "",
                    batch=row.batch or "",
                    admission_type=row.admission_type or "",
                    confidence_grade=row.confidence_grade,
                    effective_status=row.effective_status,
                    conflict_status=row.conflict_status,
                    can_enter_prediction_model=bool(row.can_enter_prediction_model),
                    intercept_reason=reason,
                    intercept_reason_label=INTERCEPT_REASON_LABELS.get(reason, reason),
                )
            )
            continue
        eligible_rows.append(row)

    blockers: list[GateBlocker] = []
    if len(curve_facts) > 1:
        blockers.append(
            GateBlocker(
                code="multiple_curves_in_base_release",
                message="当前线上发布包包含多份一分一段参考点，无法安全增量发布，请先在基础数据中治理",
                details={"curve_fact_ids": [f.id for f in curve_facts]},
            )
        )

    canonical_key_seen: dict[tuple[str, str, str, str, str], CalibratedAdmissionFact] = {}
    diff_items: list[CalibratedReleaseDiffItem] = []
    actionable_entries: list[tuple[CalibratedAdmissionFact, CalibratedReleaseDiffItem, list[str]]] = []
    replaced_old_fact_ids: set[str] = set()

    for row in eligible_rows:
        admission_unit = (row.admission_unit or "").strip() or (
            "西安城六区" if region in ("西安", "西安城六区") else region
        )
        school_code = (row.school_code or "").strip()
        campus = _normalize_campus(row.campus)
        batch = _normalize_batch(row.batch)
        adm_type = (row.admission_type or "").strip()

        if not all((admission_unit, school_code, campus, batch, adm_type)):
            blockers.append(
                GateBlocker(
                    code="missing_canonical_identity",
                    message=f"学校「{row.school_name}」缺少完整招生唯一键（admission_unit/school_code/campus/batch/admission_type）",
                    details={
                        "calibrated_fact_id": row.id,
                        "school_name": row.school_name,
                        "school_code": school_code,
                        "campus": campus,
                        "batch": batch,
                        "admission_type": adm_type,
                    },
                )
            )
            continue

        if adm_type == AdmissionType.GENERAL.value and batch not in _ALLOWED_UNIFIED_BATCHES:
            blockers.append(
                GateBlocker(
                    code="unsupported_batch_for_unified",
                    message=f"学校「{row.school_name}」批次「{batch}」不在统招预测允许批次内",
                    details={"calibrated_fact_id": row.id, "batch": batch},
                )
            )
            continue

        canonical_key = (admission_unit, school_code, campus, batch, adm_type)
        if canonical_key in canonical_key_seen:
            first_row = canonical_key_seen[canonical_key]
            blockers.append(
                GateBlocker(
                    code="duplicate_canonical_key",
                    message=(
                        f"存在同口径重复活跃校准事实：{row.school_name}（{school_code}/{campus}/{batch}/{adm_type}）"
                    ),
                    details={
                        "canonical_key": list(canonical_key),
                        "first_calibrated_fact_id": first_row.id,
                        "duplicate_calibrated_fact_id": row.id,
                    },
                )
            )
            continue
        canonical_key_seen[canonical_key] = row

        score_value, interval_low, interval_high = _extract_valid_score(row)
        assert score_value is not None  # Already guaranteed by _classify_interception

        mapped_confidence = GRADE_TO_DATA_FACT_CONFIDENCE[row.confidence_grade]
        resolved_full_mark = resolve_full_mark_for_year(
            reference_year,
            admission_unit,
            explicit_full_mark=row.score_full_mark,
        )
        derived_rank, effective_full_mark, _ = _derive_curve_rank(
            score=score_value,
            full_mark=resolved_full_mark,
            admission_unit=admission_unit,
            curve_fact=active_curve,
        )

        matched_existing = _match_existing_cutoff(
            existing_cutoffs=existing_cutoffs,
            admission_unit=admission_unit,
            school_code=school_code,
            school_name=row.school_name,
            campus=campus,
            batch=batch,
            admission_type=adm_type,
        )

        primary_old = matched_existing[0] if matched_existing else None
        old_score: float | None = None
        if primary_old is not None and isinstance((primary_old.value or {}).get("score"), (int, float)):
            old_score = round(float(primary_old.value["score"]), 2)

        delta_score: float | None = (
            round(score_value - old_score, 2) if old_score is not None else None
        )

        is_unchanged = False
        if primary_old is not None and len(matched_existing) == 1:
            old_scope = primary_old.scope or {}
            old_value = primary_old.value or {}
            same_rank = old_value.get("rank") == derived_rank
            if (
                old_scope.get("canonical_admission") is True
                and old_scope.get("calibrated_fact_id") == row.id
                and old_scope.get("fact_version") == row.fact_version
                and primary_old.confidence == mapped_confidence
                and primary_old.id == row.published_fact_id
                and old_score is not None
                and abs(old_score - score_value) < 1e-6
                and old_value.get("interval_low") == interval_low
                and old_value.get("interval_high") == interval_high
                and same_rank
            ):
                is_unchanged = True

        if primary_old is None:
            action: Literal["added", "updated", "unchanged"] = "added"
        elif is_unchanged:
            action = "unchanged"
        else:
            action = "updated"

        diff_item = CalibratedReleaseDiffItem(
            action=action,
            calibrated_fact_id=row.id,
            fact_version=row.fact_version,
            engine_version=row.engine_version,
            school_name=row.school_name,
            school_code=school_code,
            campus=campus,
            district=row.district or "",
            admission_unit=admission_unit,
            batch=batch,
            admission_type=adm_type,
            confidence_grade=row.confidence_grade,  # type: ignore[arg-type]
            confidence_label=CONFIDENCE_GRADE_LABELS.get(row.confidence_grade, row.confidence_grade),
            mapped_data_fact_confidence=mapped_confidence,
            old_fact_id=primary_old.id if primary_old else None,
            old_score=old_score,
            old_confidence=primary_old.confidence if primary_old else None,
            old_source=(primary_old.value or {}).get("source") if primary_old else None,
            new_score=score_value,
            interval_low=interval_low,
            interval_high=interval_high,
            delta_score=delta_score,
            full_mark=float(effective_full_mark) if effective_full_mark is not None else None,
            derived_rank=derived_rank,
            effective_independent_samples=round(float(row.effective_independent_samples or 0.0), 2),
            independent_platform_count=int(row.independent_platform_count or 0),
            independent_cluster_count=int(row.independent_cluster_count or 0),
            raw_post_count=int(row.raw_post_count or 0),
            can_serve_as_safety_anchor=(
                bool(row.can_serve_as_safety_anchor)
                and row.confidence_grade in ELIGIBLE_CONFIDENCE_GRADES
            ),
        )
        diff_items.append(diff_item)

        if action in ("added", "updated"):
            old_ids = [f.id for f in matched_existing]
            replaced_old_fact_ids.update(old_ids)
            actionable_entries.append((row, diff_item, old_ids))

    # Summarize untouched facts preserved from current active release
    preserved_facts = [f for f in current_facts if f.id not in replaced_old_fact_ids]
    preserved_summary = PreservedFactsSummary(
        total_preserved_facts=len(preserved_facts),
        preserved_other_school_cutoffs=sum(
            1 for f in preserved_facts if f.fact_type == "admission" and f.field == "录取参考线"
        ),
        preserved_curve_facts=sum(
            1 for f in preserved_facts if f.fact_type == "admission" and f.field == "一分一段参考点"
        ),
        preserved_plan_facts=sum(
            1 for f in preserved_facts if f.fact_type == "admission" and f.field == "招生计划"
        ),
        preserved_policy_facts=sum(1 for f in preserved_facts if f.fact_type == "policy"),
        preserved_other_facts=sum(
            1
            for f in preserved_facts
            if not (
                (f.fact_type == "admission" and f.field in ("录取参考线", "一分一段参考点", "招生计划"))
                or f.fact_type == "policy"
            )
        ),
    )

    added_count = sum(1 for item in diff_items if item.action == "added")
    updated_count = sum(1 for item in diff_items if item.action == "updated")
    unchanged_count = sum(1 for item in diff_items if item.action == "unchanged")
    changed_count = added_count + updated_count
    eligible_high_confidence_count = sum(
        1 for item in diff_items if item.confidence_grade in ELIGIBLE_CONFIDENCE_GRADES
    )
    eligible_c_medium_count = sum(
        1 for item in diff_items if item.confidence_grade == ConfidenceGrade.C_MEDIUM.value
    )

    if len(eligible_rows) == 0:
        scope_label = "A/B 级或有效 C 级" if include_active_c_medium else "A/B 级"
        blockers.append(
            GateBlocker(
                code="no_eligible_candidates",
                message=(
                    f"当前没有合格的 {scope_label}（有效、未熔断、可入模）校准事实可发布"
                    f"（已拦截 {intercepted_counts['total_intercepted']} 条不合格记录）"
                ),
                details={"intercepted_counts": intercepted_counts},
            )
        )
    elif changed_count == 0 and not blockers:
        blockers.append(
            GateBlocker(
                code="no_changes_to_publish",
                message="所有合格校准事实均已与当前线上生效预测包一致，无新增或变更，无需重复发布",
                details={"unchanged_count": unchanged_count},
            )
        )

    can_publish = len(blockers) == 0 and changed_count > 0

    digest_source = {
        "region": region,
        "reference_year": reference_year,
        "admission_type": admission_type,
        "include_active_c_medium": include_active_c_medium,
        "current_release_id": current_release.id if current_release else None,
        "diff_items": [item.model_dump(mode="json") for item in diff_items],
    }
    preview_digest = hashlib.sha256(
        json.dumps(digest_source, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()

    report = CalibratedReleasePreviewReport(
        region=region,
        reference_year=reference_year,
        admission_type=admission_type,
        include_active_c_medium=include_active_c_medium,
        current_release=current_summary,
        rollback_candidates=rollback_candidates,
        scanned_total=len(scanned_rows),
        eligible_count=len(eligible_rows),
        eligible_high_confidence_count=eligible_high_confidence_count,
        eligible_c_medium_count=eligible_c_medium_count,
        added_count=added_count,
        updated_count=updated_count,
        unchanged_count=unchanged_count,
        changed_count=changed_count,
        intercepted_counts=intercepted_counts,
        intercepted_items=intercepted_items,
        diff_items=diff_items,
        preserved_summary=preserved_summary,
        can_publish=can_publish,
        blocking_reasons=blockers,
        preview_digest=preview_digest,
    )
    return report, current_release, actionable_entries, active_curve


async def preview_calibrated_release(
    session: AsyncSession,
    *,
    region: str = "西安",
    reference_year: int = 2026,
    admission_type: str = AdmissionType.GENERAL.value,
    include_active_c_medium: bool = False,
) -> CalibratedReleasePreviewReport:
    """Strictly read-only preview of calibrated facts vs active production DataRelease."""
    report, _, _, _ = await _analyze_release_bridge(
        session,
        region=region,
        reference_year=reference_year,
        admission_type=admission_type,
        include_active_c_medium=include_active_c_medium,
    )
    return report


async def _resolve_supporting_data_evidence_ids(
    session: AsyncSession,
    calibrated_row: CalibratedAdmissionFact,
) -> list[str]:
    raw_ids = list(calibrated_row.supporting_evidence_ids_json or [])
    if not raw_ids:
        return []
    candidate_ev_ids = [
        ev_id
        for ev_id in (
            await session.scalars(
                select(RawAdmissionEvidence.evidence_id).where(
                    RawAdmissionEvidence.id.in_(raw_ids),
                    RawAdmissionEvidence.evidence_id.is_not(None),
                )
            )
        ).all()
        if ev_id
    ]
    if not candidate_ev_ids:
        return []
    existing_ids = list(
        (
            await session.scalars(
                select(DataEvidence.id).where(DataEvidence.id.in_(list(dict.fromkeys(candidate_ev_ids))))
            )
        ).all()
    )
    return list(dict.fromkeys(existing_ids))


async def _ensure_strictly_later_timestamp(previous_release: DataRelease | None) -> None:
    if previous_release is None or previous_release.published_at is None:
        return
    prev_ts = _as_utc(previous_release.published_at)
    if datetime.now(timezone.utc) <= prev_ts:
        await asyncio.sleep(0.005)


async def publish_calibrated_release(
    session: AsyncSession,
    *,
    region: str = "西安",
    reference_year: int = 2026,
    admission_type: str = AdmissionType.GENERAL.value,
    include_active_c_medium: bool = False,
    actor: str = "data-admin",
    release_note: str = "",
    release_name: str | None = None,
    expected_preview_digest: str | None = None,
) -> CalibratedReleasePublishReport:
    """Atomically project eligible calibrated facts into DataFact and publish a new immutable DataRelease."""
    preview, current_release, actionable_entries, active_curve = await _analyze_release_bridge(
        session,
        region=region,
        reference_year=reference_year,
        admission_type=admission_type,
        include_active_c_medium=include_active_c_medium,
    )

    if expected_preview_digest and preview.preview_digest != expected_preview_digest:
        raise HTTPException(
            status_code=409,
            detail="数据或当前线上版本在预演后已发生变化，请重新运行发布预演后再发布",
        )

    if not preview.can_publish:
        blocker_codes = {b.code for b in preview.blocking_reasons}
        message = "；".join(b.message for b in preview.blocking_reasons) or "不满足发布门禁条件"
        status_code = 409 if blocker_codes == {"no_changes_to_publish"} else 422
        raise HTTPException(status_code=status_code, detail=message)

    now = datetime.now(timezone.utc)
    previous_release_id = current_release.id if current_release is not None else None
    clean_note = (release_note or "").strip()
    audit_marker = (
        f"[calibrated_bridge previous_release_id={previous_release_id or 'none'} "
        f"include_c={str(include_active_c_medium).lower()} "
        f"ab={preview.eligible_high_confidence_count} c={preview.eligible_c_medium_count} "
        f"added={preview.added_count} updated={preview.updated_count} "
        f"intercepted={preview.intercepted_counts.get('total_intercepted', 0)}]"
    )
    combined_notes = f"{clean_note}\n{audit_marker}".strip() if clean_note else audit_marker
    final_name = (
        (release_name or "").strip()
        or f"{reference_year} {region} 校准预测发布（{now.strftime('%Y%m%d-%H%M%S')}）"
    )[:160]

    new_data_fact_ids: list[str] = []
    published_calibrated_fact_ids: list[str] = []
    remove_fact_ids: list[str] = []

    published_high_confidence_count = 0
    published_c_medium_count = 0

    try:
        for cal_row, diff_item, old_ids in actionable_entries:
            # Defense-in-depth re-check right before projection (never trust upstream alone).
            if _classify_interception(cal_row, include_active_c_medium=include_active_c_medium) is not None:
                raise HTTPException(
                    status_code=422,
                    detail=f"校准事实 {cal_row.id} 未通过发布硬门禁拦截",
                )

            evidence_ids = await _resolve_supporting_data_evidence_ids(session, cal_row)
            derived_rank, effective_full_mark, rank_curve_fact_id = _derive_curve_rank(
                score=diff_item.new_score,
                full_mark=diff_item.full_mark,
                admission_unit=diff_item.admission_unit,
                curve_fact=active_curve,
            )

            if diff_item.confidence_grade == ConfidenceGrade.A_OFFICIAL.value:
                source_label = "官方发布校准事实"
            elif diff_item.confidence_grade == ConfidenceGrade.B_HIGH.value:
                source_label = "多源交叉验证校准事实"
            else:
                source_label = "多源区间参考校准事实"

            projected_scope: dict[str, Any] = {
                "admission_unit": diff_item.admission_unit,
                "school_code": diff_item.school_code,
                "campus": diff_item.campus,
                "batch": diff_item.batch,
                "admission_type": diff_item.admission_type,
                "canonical_admission": True,
                "calibrated_release_bridge": True,
                "confidence_grade": diff_item.confidence_grade,
                "safety_anchor_eligible": diff_item.can_serve_as_safety_anchor,
                "calibrated_fact_id": cal_row.id,
                "fact_version": cal_row.fact_version,
                "engine_version": cal_row.engine_version,
                "effective_independent_samples": diff_item.effective_independent_samples,
                "interval_low": diff_item.interval_low,
                "interval_high": diff_item.interval_high,
            }

            projected_value: dict[str, Any] = {
                "score": diff_item.new_score,
                "full_mark": effective_full_mark,
                "source": source_label,
                "confidence_grade": diff_item.confidence_grade,
                "safety_anchor_eligible": diff_item.can_serve_as_safety_anchor,
                "calibrated_fact_id": cal_row.id,
                "fact_version": cal_row.fact_version,
                "effective_independent_samples": diff_item.effective_independent_samples,
                "independent_platform_count": diff_item.independent_platform_count,
                "independent_cluster_count": diff_item.independent_cluster_count,
                "raw_post_count": diff_item.raw_post_count,
                "interval_low": diff_item.interval_low,
                "interval_high": diff_item.interval_high,
                "canonical_admission": True,
            }
            if diff_item.confidence_grade == ConfidenceGrade.C_MEDIUM.value:
                projected_value["interval_only_reference"] = True
            if diff_item.interval_low is not None and diff_item.interval_high is not None:
                projected_value["score_range"] = [diff_item.interval_low, diff_item.interval_high]
            if derived_rank is not None and rank_curve_fact_id is not None:
                projected_value["rank"] = derived_rank
                projected_value["rank_kind"] = "curve_derived"
                projected_value["rank_curve_fact_id"] = rank_curve_fact_id

            projected_fact = DataFact(
                fact_type="admission",
                entity_name=cal_row.school_name.strip(),
                field="录取参考线",
                region=region,
                reference_year=reference_year,
                scope=projected_scope,
                value=projected_value,
                evidence_ids=evidence_ids,
                confidence=diff_item.mapped_data_fact_confidence,
                status="approved",
                review_note=(
                    f"P4-1校准桥接自动投影：{diff_item.confidence_grade} / {cal_row.fact_version} / "
                    f"N_eff={diff_item.effective_independent_samples:.2f}"
                ),
                created_by=actor,
                reviewed_by=actor,
                reviewed_at=now,
            )
            session.add(projected_fact)
            await session.flush()

            cal_row.published_fact_id = projected_fact.id
            cal_row.updated_at = now
            new_data_fact_ids.append(projected_fact.id)
            published_calibrated_fact_ids.append(cal_row.id)
            remove_fact_ids.extend(old_ids)
            if diff_item.confidence_grade in ELIGIBLE_CONFIDENCE_GRADES:
                published_high_confidence_count += 1
            elif diff_item.confidence_grade == ConfidenceGrade.C_MEDIUM.value:
                published_c_medium_count += 1

        await session.flush()
        await _ensure_strictly_later_timestamp(current_release)

        release_payload = DataReleaseCreate(
            name=final_name,
            region=region,
            reference_year=reference_year,
            fact_ids=new_data_fact_ids,
            base_release_id=previous_release_id,
            remove_fact_ids=list(dict.fromkeys(remove_fact_ids)),
            environment="production",
            data_purpose="forecast",
            usable_for_prediction=True,
            notes=combined_notes[:2000],
        )
        # Reuses DataService.publish_release canonical checks, base-release preservation,
        # reference refresh queueing, and single commit at the end of the transaction.
        release_read = await DataService(session).publish_release(release_payload, actor)
    except Exception:
        await session.rollback()
        raise

    release_summary = ReleaseSummary(
        id=release_read.id,
        name=release_read.name,
        region=release_read.region,
        reference_year=release_read.reference_year,
        environment=release_read.environment,
        data_purpose=release_read.data_purpose,
        usable_for_prediction=bool(release_read.usable_for_prediction),
        published_at=_format_iso(release_read.published_at),
        published_by=actor,
        fact_count=release_read.fact_count,
        notes=release_read.notes,
        previous_release_id=previous_release_id,
        rolled_back_to_release_id=None,
    )
    return CalibratedReleasePublishReport(
        release=release_summary,
        previous_release_id=previous_release_id,
        include_active_c_medium=include_active_c_medium,
        published_fact_count=release_read.fact_count,
        eligible_high_confidence_count=preview.eligible_high_confidence_count,
        eligible_c_medium_count=preview.eligible_c_medium_count,
        published_high_confidence_count=published_high_confidence_count,
        published_c_medium_count=published_c_medium_count,
        added_count=preview.added_count,
        updated_count=preview.updated_count,
        unchanged_count=preview.unchanged_count,
        preserved_summary=preview.preserved_summary,
        intercepted_counts=preview.intercepted_counts,
        published_calibrated_fact_ids=published_calibrated_fact_ids,
        published_data_fact_ids=new_data_fact_ids,
        actor=actor,
        release_note=clean_note,
    )


async def rollback_calibrated_release(
    session: AsyncSession,
    *,
    target_release_id: str | None = None,
    region: str = "西安",
    reference_year: int = 2026,
    actor: str = "data-admin",
    reason: str = "",
) -> CalibratedReleaseRollbackReport:
    """Atomically roll back active production forecast DataRelease to a prior immutable release."""
    repo = DataRepository(session)
    current_release = await repo.latest_release(region, reference_year)
    if current_release is None:
        raise HTTPException(status_code=404, detail="当前没有已生效的线上预测发布版本可供回滚")

    target_release: DataRelease | None = None
    if target_release_id:
        target_release = await session.get(DataRelease, target_release_id)
        if target_release is None:
            raise HTTPException(status_code=404, detail="目标回滚发布版本不存在")
        if (
            target_release.region != region
            or target_release.reference_year != reference_year
            or target_release.environment != "production"
            or target_release.data_purpose != "forecast"
            or not target_release.usable_for_prediction
        ):
            raise HTTPException(
                status_code=422,
                detail="目标回滚版本与当前地区、年度或生产预测用途不一致",
            )
        if target_release.id == current_release.id:
            raise HTTPException(status_code=409, detail="目标版本已是当前线上生效版本，无需回滚")
    else:
        recorded_prev_id = _parse_marker(current_release.notes, _PREVIOUS_RELEASE_MARKER_RE)
        if recorded_prev_id and recorded_prev_id != "none":
            candidate = await session.get(DataRelease, recorded_prev_id)
            if (
                candidate is not None
                and candidate.id != current_release.id
                and candidate.region == region
                and candidate.reference_year == reference_year
                and candidate.environment == "production"
                and candidate.data_purpose == "forecast"
                and candidate.usable_for_prediction
            ):
                target_release = candidate
        if target_release is None:
            recent = await _load_production_forecast_releases(
                session, region=region, reference_year=reference_year, limit=20
            )
            target_release = next((r for r in recent if r.id != current_release.id), None)
        if target_release is None:
            raise HTTPException(status_code=422, detail="没有找到可回滚的上一稳定线上预测版本")

    target_facts = await repo.all_facts_in_release(target_release.id)
    if not target_facts:
        raise HTTPException(status_code=422, detail="目标回滚版本不包含任何有效数据事实")

    clean_reason = (reason or "").strip()
    rollback_marker = (
        f"[calibrated_bridge_rollback rolled_back_to_release_id={target_release.id} "
        f"previous_release_id={current_release.id}]"
    )
    combined_notes = f"{clean_reason}\n{rollback_marker}".strip() if clean_reason else rollback_marker
    rollback_name = f"{target_release.name}（回滚恢复）"[:160]

    target_fact_ids = {f.id for f in target_facts}
    target_calibrated_map = {
        str((f.scope or {}).get("calibrated_fact_id")): f.id
        for f in target_facts
        if (f.scope or {}).get("calibrated_fact_id")
    }

    now = datetime.now(timezone.utc)
    synced_count = 0

    try:
        cal_rows = [
            row
            for row in (
                await session.scalars(
                    select(CalibratedAdmissionFact).where(
                        CalibratedAdmissionFact.reference_year == reference_year,
                    )
                )
            ).all()
            if _matches_region_scope(row, region)
        ]
        for cal_row in cal_rows:
            desired_fact_id = target_calibrated_map.get(cal_row.id)
            if desired_fact_id is not None:
                if cal_row.published_fact_id != desired_fact_id:
                    cal_row.published_fact_id = desired_fact_id
                    cal_row.updated_at = now
                    synced_count += 1
            elif cal_row.published_fact_id is not None and cal_row.published_fact_id not in target_fact_ids:
                cal_row.published_fact_id = None
                cal_row.updated_at = now
                synced_count += 1

        await session.flush()
        await _ensure_strictly_later_timestamp(current_release)

        release_read = await DataService(session).publish_release(
            DataReleaseCreate(
                name=rollback_name,
                region=target_release.region,
                reference_year=target_release.reference_year,
                fact_ids=[f.id for f in target_facts],
                environment=target_release.environment,
                data_purpose=target_release.data_purpose,
                usable_for_prediction=target_release.usable_for_prediction,
                notes=combined_notes[:2000],
            ),
            actor,
        )
    except Exception:
        await session.rollback()
        raise

    new_summary = ReleaseSummary(
        id=release_read.id,
        name=release_read.name,
        region=release_read.region,
        reference_year=release_read.reference_year,
        environment=release_read.environment,
        data_purpose=release_read.data_purpose,
        usable_for_prediction=bool(release_read.usable_for_prediction),
        published_at=_format_iso(release_read.published_at),
        published_by=actor,
        fact_count=release_read.fact_count,
        notes=release_read.notes,
        previous_release_id=current_release.id,
        rolled_back_to_release_id=target_release.id,
    )
    return CalibratedReleaseRollbackReport(
        new_release=new_summary,
        rolled_back_from_release_id=current_release.id,
        rolled_back_to_release_id=target_release.id,
        restored_fact_count=len(target_facts),
        synced_calibrated_facts_count=synced_count,
        actor=actor,
        reason=clean_reason,
        rolled_back_at=_format_iso(release_read.published_at),
    )
