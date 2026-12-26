"""Async repository for two-layer admission evidence & calibrated facts."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Sequence

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.evidence_models import CalibratedAdmissionFact, RawAdmissionEvidence
from app.services.evidence_calibration.schemas import (
    CalibratedFactOutput,
    EffectiveStatus,
    EvidenceNormalizationUpdate,
    MetricType,
    RawEvidenceCreate,
)


def _norm_str(value: str | None) -> str:
    return (value or "").strip()


class EvidenceCalibrationRepository:
    """Async CRUD, idempotent upsert, and scoped query operations."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def upsert_raw_evidence(self, item: RawEvidenceCreate) -> RawAdmissionEvidence:
        """Idempotently insert or update a raw admission evidence record."""
        existing: RawAdmissionEvidence | None = None
        if item.id:
            existing = await self.session.get(RawAdmissionEvidence, item.id)

        if existing is None and item.source_post_id:
            stmt = select(RawAdmissionEvidence).where(
                RawAdmissionEvidence.source_platform == item.source_platform,
                RawAdmissionEvidence.source_post_id == item.source_post_id,
                RawAdmissionEvidence.admission_unit == item.admission_unit,
                RawAdmissionEvidence.school_name == item.school_name,
                RawAdmissionEvidence.reference_year == (item.reference_year or 0),
                RawAdmissionEvidence.batch == item.batch,
                RawAdmissionEvidence.admission_type == item.admission_type.value,
                RawAdmissionEvidence.metric_type == item.metric_type.value,
            )
            if item.school_code is None:
                stmt = stmt.where(RawAdmissionEvidence.school_code.is_(None))
            else:
                stmt = stmt.where(RawAdmissionEvidence.school_code == item.school_code)
            if item.campus is None:
                stmt = stmt.where(RawAdmissionEvidence.campus.is_(None))
            else:
                stmt = stmt.where(RawAdmissionEvidence.campus == item.campus)
            existing = (await self.session.execute(stmt)).scalars().first()

        payload = {
            "capture_time": item.capture_time,
            "publish_time": item.publish_time,
            "source_platform": item.source_platform,
            "source_url": item.source_url,
            "source_post_id": item.source_post_id,
            "author_id_hash": item.author_id_hash,
            "author_type": item.author_type.value,
            "source_tier": item.source_tier.value,
            "has_primary_artifact": item.has_primary_artifact,
            "is_ai_summary_without_source": item.is_ai_summary_without_source,
            "source_id": item.source_id,
            "evidence_id": item.evidence_id,
            "city": item.city,
            "admission_unit": item.admission_unit,
            "district": item.district,
            "plan_district": item.plan_district,
            "school_id": item.school_id,
            "school_name": item.school_name,
            "school_code": item.school_code,
            "campus": item.campus,
            "reference_year": item.reference_year or 0,
            "batch": item.batch,
            "admission_type": item.admission_type.value,
            "metric_type": item.metric_type.value,
            "raw_value": item.raw_value,
            "numeric_min": item.numeric_min,
            "numeric_max": item.numeric_max,
            "score_full_mark": item.score_full_mark,
            "score_basis": item.score_basis.value,
            "reported_rank": item.reported_rank,
            "normalized_rank": item.normalized_rank,
            "normalized_percentile": item.normalized_percentile,
            "conditions_json": dict(item.conditions_json),
            "content_fingerprint": item.content_fingerprint,
            "origin_cluster_key": item.origin_cluster_key,
            "marketing_risk_score": item.marketing_risk_score,
            "stale_repost_flag": item.stale_repost_flag,
            "validation_flags_json": list(item.validation_flags_json),
            "raw_payload_json": dict(item.raw_payload_json),
        }

        if existing is not None:
            for key, val in payload.items():
                setattr(existing, key, val)
            await self.session.flush()
            return existing

        try:
            async with self.session.begin_nested():
                row = RawAdmissionEvidence(id=item.id, **payload)
                self.session.add(row)
                await self.session.flush()
                return row
        except IntegrityError:
            # Concurrency fallback: re-fetch the row inserted by a racing transaction and update it.
            existing = await self.session.get(RawAdmissionEvidence, item.id)
            if existing is None:
                raise
            for key, val in payload.items():
                setattr(existing, key, val)
            await self.session.flush()
            return existing

    async def bulk_upsert_raw_evidence(
        self, items: Sequence[RawEvidenceCreate]
    ) -> list[RawAdmissionEvidence]:
        rows: list[RawAdmissionEvidence] = []
        for item in items:
            rows.append(await self.upsert_raw_evidence(item))
        return rows

    async def apply_normalization_updates(
        self, updates: Sequence[EvidenceNormalizationUpdate]
    ) -> int:
        updated = 0
        for upd in updates:
            row = await self.session.get(RawAdmissionEvidence, upd.evidence_id)
            if row is None:
                continue
            row.effective_tier = upd.effective_tier.value
            row.stale_repost_flag = upd.stale_repost_flag
            if upd.normalized_rank is not None:
                row.normalized_rank = upd.normalized_rank
            if upd.normalized_percentile is not None:
                row.normalized_percentile = upd.normalized_percentile
            row.validation_flags_json = list(upd.validation_flags)
            updated += 1
        if updated:
            await self.session.flush()
        return updated

    async def list_raw_evidence(
        self,
        *,
        admission_unit: str,
        school_code: str | None = None,
        school_name: str | None = None,
        campus: str | None = None,
        reference_year: int | None = None,
        batch: str | None = None,
        admission_type: str | None = None,
        metric_type: str | None = None,
        include_related_individual_metrics: bool = False,
    ) -> list[RawAdmissionEvidence]:
        stmt = select(RawAdmissionEvidence).where(
            RawAdmissionEvidence.admission_unit == admission_unit
        )
        if school_code:
            stmt = stmt.where(RawAdmissionEvidence.school_code == school_code)
        if school_name:
            stmt = stmt.where(RawAdmissionEvidence.school_name == school_name)
        if campus is not None:
            if campus == "":
                stmt = stmt.where(
                    (RawAdmissionEvidence.campus.is_(None)) | (RawAdmissionEvidence.campus == "")
                )
            else:
                stmt = stmt.where(RawAdmissionEvidence.campus == campus)
        if reference_year is not None:
            stmt = stmt.where(RawAdmissionEvidence.reference_year == reference_year)
        if batch:
            stmt = stmt.where(RawAdmissionEvidence.batch == batch)
        if admission_type:
            stmt = stmt.where(RawAdmissionEvidence.admission_type == admission_type)
        if metric_type:
            if include_related_individual_metrics and metric_type == MetricType.CUTOFF_SCORE.value:
                stmt = stmt.where(
                    RawAdmissionEvidence.metric_type.in_(
                        [
                            MetricType.CUTOFF_SCORE.value,
                            MetricType.INDIVIDUAL_ADMITTED.value,
                            MetricType.INDIVIDUAL_REJECTED.value,
                        ]
                    )
                )
            else:
                stmt = stmt.where(RawAdmissionEvidence.metric_type == metric_type)

        stmt = stmt.order_by(RawAdmissionEvidence.capture_time.asc(), RawAdmissionEvidence.id.asc())
        return list((await self.session.execute(stmt)).scalars().all())

    async def upsert_calibrated_fact(
        self,
        output: CalibratedFactOutput,
        *,
        supersede_previous_versions: bool = False,
    ) -> CalibratedAdmissionFact:
        """Idempotently upsert a calibrated fact keyed by scope + fact_version + engine_version."""
        norm_code = _norm_str(output.school_code)
        norm_campus = _norm_str(output.campus)

        stmt = select(CalibratedAdmissionFact).where(
            CalibratedAdmissionFact.admission_unit == output.admission_unit,
            CalibratedAdmissionFact.school_code == norm_code,
            CalibratedAdmissionFact.school_name == output.school_name,
            CalibratedAdmissionFact.campus == norm_campus,
            CalibratedAdmissionFact.reference_year == output.reference_year,
            CalibratedAdmissionFact.batch == output.batch,
            CalibratedAdmissionFact.admission_type == output.admission_type.value,
            CalibratedAdmissionFact.metric_type == output.metric_type.value,
            CalibratedAdmissionFact.fact_version == output.fact_version,
            CalibratedAdmissionFact.engine_version == output.engine_version,
        )
        existing = (await self.session.execute(stmt)).scalars().first()

        other_versions_stmt = select(CalibratedAdmissionFact).where(
            CalibratedAdmissionFact.admission_unit == output.admission_unit,
            CalibratedAdmissionFact.school_code == norm_code,
            CalibratedAdmissionFact.school_name == output.school_name,
            CalibratedAdmissionFact.campus == norm_campus,
            CalibratedAdmissionFact.reference_year == output.reference_year,
            CalibratedAdmissionFact.batch == output.batch,
            CalibratedAdmissionFact.admission_type == output.admission_type.value,
            CalibratedAdmissionFact.metric_type == output.metric_type.value,
            or_(
                CalibratedAdmissionFact.fact_version != output.fact_version,
                CalibratedAdmissionFact.engine_version != output.engine_version,
            ),
            CalibratedAdmissionFact.effective_status != EffectiveStatus.SUPERSEDED.value,
        )
        other_non_superseded = list((await self.session.execute(other_versions_stmt)).scalars().all())

        effective_status_to_write = output.effective_status.value
        if supersede_previous_versions:
            for prev_row in other_non_superseded:
                prev_row.effective_status = EffectiveStatus.SUPERSEDED.value
                prev_row.updated_at = datetime.now(timezone.utc)
        elif (
            existing is not None
            and existing.effective_status == EffectiveStatus.SUPERSEDED.value
            and any(r.effective_status == EffectiveStatus.ACTIVE.value for r in other_non_superseded)
        ):
            # Prevent silently resurrecting a superseded historical version when another active version exists.
            effective_status_to_write = EffectiveStatus.SUPERSEDED.value

        payload = {
            "fact_version": output.fact_version,
            "engine_version": output.engine_version,
            "calibrated_at": output.calibrated_at,
            "effective_status": effective_status_to_write,
            "city": output.city,
            "admission_unit": output.admission_unit,
            "district": output.district,
            "plan_district": output.plan_district,
            "school_id": output.school_id,
            "school_name": output.school_name,
            "school_code": norm_code,
            "campus": norm_campus,
            "reference_year": output.reference_year,
            "batch": output.batch,
            "admission_type": output.admission_type.value,
            "metric_type": output.metric_type.value,
            "point_estimate": output.point_estimate,
            "interval_low": output.interval_low,
            "interval_high": output.interval_high,
            "rank_interval_low": output.rank_interval_low,
            "rank_interval_high": output.rank_interval_high,
            "percentile_low": output.percentile_low,
            "percentile_high": output.percentile_high,
            "score_full_mark": output.score_full_mark,
            "applicability_conditions_json": dict(output.applicability_conditions_json),
            "highest_evidence_tier": output.highest_evidence_tier.value,
            "raw_post_count": output.raw_post_count,
            "effective_independent_samples": output.effective_independent_samples,
            "independent_platform_count": output.independent_platform_count,
            "independent_cluster_count": output.independent_cluster_count,
            "dispersion_metric": output.dispersion_metric,
            "confidence_grade": output.confidence_grade.value,
            "confidence_score": output.confidence_score,
            "can_enter_prediction_model": output.can_enter_prediction_model,
            "can_serve_as_safety_anchor": output.can_serve_as_safety_anchor,
            "conflict_status": output.conflict_status.value,
            "cross_validation_checks_json": dict(output.cross_validation_checks_json),
            "conflict_resolution_note": output.conflict_resolution_note,
            "supporting_evidence_ids_json": list(output.supporting_evidence_ids_json),
            "outlier_evidence_ids_json": list(output.outlier_evidence_ids_json),
            "step_audit_log_json": list(output.step_audit_log_json),
            "published_fact_id": output.published_fact_id,
            "updated_at": datetime.now(timezone.utc),
        }

        if existing is not None:
            for key, val in payload.items():
                setattr(existing, key, val)
            await self.session.flush()
            return existing

        try:
            async with self.session.begin_nested():
                row = CalibratedAdmissionFact(**payload)
                self.session.add(row)
                await self.session.flush()
                return row
        except IntegrityError:
            existing = (await self.session.execute(stmt)).scalars().first()
            if existing is None:
                raise
            for key, val in payload.items():
                setattr(existing, key, val)
            await self.session.flush()
            return existing

    async def get_calibrated_fact(
        self,
        *,
        admission_unit: str,
        school_code: str = "",
        school_name: str | None = None,
        campus: str = "",
        reference_year: int,
        batch: str,
        admission_type: str,
        metric_type: str,
        fact_version: str | None = None,
        engine_version: str | None = None,
    ) -> CalibratedAdmissionFact | None:
        stmt = select(CalibratedAdmissionFact).where(
            CalibratedAdmissionFact.admission_unit == admission_unit,
            CalibratedAdmissionFact.school_code == _norm_str(school_code),
            CalibratedAdmissionFact.campus == _norm_str(campus),
            CalibratedAdmissionFact.reference_year == reference_year,
            CalibratedAdmissionFact.batch == batch,
            CalibratedAdmissionFact.admission_type == admission_type,
            CalibratedAdmissionFact.metric_type == metric_type,
        )
        if school_name:
            stmt = stmt.where(CalibratedAdmissionFact.school_name == school_name)
        if fact_version:
            stmt = stmt.where(CalibratedAdmissionFact.fact_version == fact_version)
        if engine_version:
            stmt = stmt.where(CalibratedAdmissionFact.engine_version == engine_version)
        if not fact_version:
            active_first = (
                await self.session.execute(
                    stmt.where(
                        CalibratedAdmissionFact.effective_status != EffectiveStatus.SUPERSEDED.value
                    ).order_by(CalibratedAdmissionFact.calibrated_at.desc())
                )
            ).scalars().first()
            if active_first is not None:
                return active_first
        stmt = stmt.order_by(CalibratedAdmissionFact.calibrated_at.desc())
        return (await self.session.execute(stmt)).scalars().first()

    async def list_calibrated_facts(
        self,
        *,
        admission_unit: str | None = None,
        district: str | None = None,
        school_code: str | None = None,
        school_name: str | None = None,
        reference_year: int | None = None,
        effective_status: str | None = None,
        confidence_grade: str | None = None,
    ) -> list[CalibratedAdmissionFact]:
        stmt = select(CalibratedAdmissionFact)
        if admission_unit:
            stmt = stmt.where(CalibratedAdmissionFact.admission_unit == admission_unit)
        if district:
            stmt = stmt.where(CalibratedAdmissionFact.district == district)
        if school_code is not None:
            stmt = stmt.where(CalibratedAdmissionFact.school_code == _norm_str(school_code))
        if school_name:
            stmt = stmt.where(CalibratedAdmissionFact.school_name == school_name)
        if reference_year is not None:
            stmt = stmt.where(CalibratedAdmissionFact.reference_year == reference_year)
        if effective_status:
            stmt = stmt.where(CalibratedAdmissionFact.effective_status == effective_status)
        if confidence_grade:
            stmt = stmt.where(CalibratedAdmissionFact.confidence_grade == confidence_grade)
        stmt = stmt.order_by(
            CalibratedAdmissionFact.reference_year.desc(),
            CalibratedAdmissionFact.school_name.asc(),
            CalibratedAdmissionFact.calibrated_at.desc(),
        )
        return list((await self.session.execute(stmt)).scalars().all())
