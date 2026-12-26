"""Async orchestration service wiring repository and pure 5-step validation engine."""

from __future__ import annotations

from typing import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.evidence_models import CalibratedAdmissionFact, RawAdmissionEvidence
from app.services.evidence_calibration.cross_validation_engine import (
    CalibrationConfig,
    run_cross_validation_engine,
)
from app.services.evidence_calibration.repository import EvidenceCalibrationRepository
from app.services.evidence_calibration.schemas import (
    AdmissionType,
    AuthorType,
    CalibrationScope,
    CrossValidationContext,
    EvidenceTier,
    MetricType,
    RawEvidenceCreate,
    RawEvidenceInput,
    ScoreBasis,
)


def _orm_to_evidence_input(row: RawAdmissionEvidence) -> RawEvidenceInput:
    return RawEvidenceInput(
        id=row.id,
        capture_time=row.capture_time,
        publish_time=row.publish_time,
        source_platform=row.source_platform,
        source_url=row.source_url,
        source_post_id=row.source_post_id,
        author_id_hash=row.author_id_hash,
        author_type=AuthorType(row.author_type),
        source_tier=EvidenceTier(row.source_tier),
        has_primary_artifact=row.has_primary_artifact,
        is_ai_summary_without_source=row.is_ai_summary_without_source,
        source_id=row.source_id,
        evidence_id=row.evidence_id,
        city=row.city,
        admission_unit=row.admission_unit,
        district=row.district,
        plan_district=row.plan_district,
        school_id=row.school_id,
        school_name=row.school_name,
        school_code=row.school_code,
        campus=row.campus,
        reference_year=row.reference_year if row.reference_year else None,
        batch=row.batch,
        admission_type=AdmissionType(row.admission_type),
        metric_type=MetricType(row.metric_type),
        raw_value=row.raw_value,
        numeric_min=row.numeric_min,
        numeric_max=row.numeric_max,
        score_full_mark=row.score_full_mark,
        score_basis=ScoreBasis(row.score_basis),
        reported_rank=row.reported_rank,
        normalized_rank=row.normalized_rank,
        normalized_percentile=row.normalized_percentile,
        conditions_json=dict(row.conditions_json or {}),
        content_fingerprint=row.content_fingerprint,
        origin_cluster_key=row.origin_cluster_key,
        marketing_risk_score=row.marketing_risk_score,
        stale_repost_flag=row.stale_repost_flag,
        validation_flags_json=list(row.validation_flags_json or []),
        raw_payload_json=dict(row.raw_payload_json or {}),
    )


class EvidenceCalibrationService:
    """High-level orchestration service for ingesting raw evidence and calibrating facts."""

    def __init__(
        self,
        session: AsyncSession,
        config: CalibrationConfig | None = None,
    ) -> None:
        self.session = session
        self.repository = EvidenceCalibrationRepository(session)
        self.config = config or CalibrationConfig()

    async def ingest_raw_evidence(
        self,
        items: Sequence[RawEvidenceCreate],
        *,
        commit: bool = True,
    ) -> list[RawAdmissionEvidence]:
        rows = await self.repository.bulk_upsert_raw_evidence(items)
        if commit:
            await self.session.commit()
        return rows

    async def calibrate_scope(
        self,
        scope: CalibrationScope,
        *,
        context: CrossValidationContext | None = None,
        fact_version: str = "v1",
        supersede_previous: bool = False,
        include_individual_brackets: bool = True,
        backfill_raw_flags: bool = True,
        commit: bool = True,
    ) -> CalibratedAdmissionFact:
        """Load raw evidence for a school/batch scope, run 5-step calibration, and persist."""
        raw_rows = await self.repository.list_raw_evidence(
            admission_unit=scope.admission_unit,
            school_code=scope.school_code or None,
            school_name=scope.school_name,
            campus=scope.campus,
            reference_year=scope.reference_year,
            batch=scope.batch,
            admission_type=scope.admission_type.value,
            metric_type=scope.metric_type.value,
            include_related_individual_metrics=include_individual_brackets,
        )
        evidence_inputs = [_orm_to_evidence_input(row) for row in raw_rows]

        output = run_cross_validation_engine(
            scope,
            evidence_inputs,
            context=context,
            fact_version=fact_version,
            config=self.config,
        )

        if backfill_raw_flags and output.evidence_updates:
            await self.repository.apply_normalization_updates(output.evidence_updates)

        fact_row = await self.repository.upsert_calibrated_fact(
            output,
            supersede_previous_versions=supersede_previous,
        )
        if commit:
            await self.session.commit()
        return fact_row

    async def recalibrate_batch(
        self,
        scopes: Sequence[CalibrationScope],
        *,
        contexts_by_school: dict[str, CrossValidationContext] | None = None,
        fact_version: str = "v1",
        supersede_previous: bool = False,
        commit: bool = True,
    ) -> list[CalibratedAdmissionFact]:
        """Recalibrate multiple school/batch scopes in one transaction."""
        results: list[CalibratedAdmissionFact] = []
        for scope in scopes:
            ctx = None
            if contexts_by_school:
                ctx = contexts_by_school.get(scope.school_code) or contexts_by_school.get(scope.school_name)
            fact = await self.calibrate_scope(
                scope,
                context=ctx,
                fact_version=fact_version,
                supersede_previous=supersede_previous,
                commit=False,
            )
            results.append(fact)
        if commit:
            await self.session.commit()
        return results
