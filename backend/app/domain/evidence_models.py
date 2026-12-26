"""Two-layer admission evidence ORM models (raw evidence + calibrated facts).

Kept strictly decoupled from legacy prediction tables and legacy confidence enums
(`DataFact.confidence` / `Forecast.confidence`). Uses independent `confidence_grade`
values (`A_official` / `B_high` / `C_medium` / `D_low_lead`).
"""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.base import Base


class RawAdmissionEvidence(Base):
    """Layer 1: Raw admission evidence captured from official or social/media sources."""

    __tablename__ = "raw_admission_evidence"
    __table_args__ = (
        Index(
            "ix_raw_admission_evidence_scope",
            "admission_unit",
            "school_code",
            "campus",
            "reference_year",
            "batch",
            "admission_type",
            "metric_type",
        ),
        Index(
            "ix_raw_admission_evidence_platform_post",
            "source_platform",
            "source_post_id",
        ),
    )

    # Provenance & identity
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    capture_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    publish_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    source_platform: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    source_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    source_post_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    author_id_hash: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    author_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unknown", server_default="unknown", index=True
    )
    source_tier: Mapped[str] = mapped_column(
        String(8), nullable=False, default="L3", server_default="L3", index=True
    )
    effective_tier: Mapped[str | None] = mapped_column(String(8), nullable=True, index=True)
    has_primary_artifact: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    is_ai_summary_without_source: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0", index=True
    )
    source_id: Mapped[str | None] = mapped_column(ForeignKey("data_sources.id"), nullable=True, index=True)
    evidence_id: Mapped[str | None] = mapped_column(ForeignKey("data_evidence.id"), nullable=True, index=True)

    # Core business scope
    city: Mapped[str] = mapped_column(String(64), nullable=False, default="西安", server_default="西安", index=True)
    admission_unit: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    district: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    plan_district: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    school_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    school_name: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    school_code: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    campus: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    reference_year: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    batch: Mapped[str] = mapped_column(
        String(64), nullable=False, default="第二批次", server_default="第二批次", index=True
    )
    admission_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="未知", server_default="未知", index=True
    )
    metric_type: Mapped[str] = mapped_column(String(40), nullable=False, index=True)

    # Values & conditions
    raw_value: Mapped[str | None] = mapped_column(String(256), nullable=True)
    numeric_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    numeric_max: Mapped[float | None] = mapped_column(Float, nullable=True)
    score_full_mark: Mapped[float | None] = mapped_column(Float, nullable=True)
    score_basis: Mapped[str] = mapped_column(
        String(24), nullable=False, default="unknown", server_default="unknown"
    )
    reported_rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    normalized_rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    normalized_percentile: Mapped[float | None] = mapped_column(Float, nullable=True)
    conditions_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)

    # Risk control & clustering
    content_fingerprint: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    origin_cluster_key: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    marketing_risk_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0")
    stale_repost_flag: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0", index=True
    )
    validation_flags_json: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    raw_payload_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )


class CalibratedAdmissionFact(Base):
    """Layer 2: Calibrated admission facts produced by the 5-step cross-validation engine."""

    __tablename__ = "calibrated_admission_fact"
    __table_args__ = (
        UniqueConstraint(
            "admission_unit",
            "school_code",
            "school_name",
            "campus",
            "reference_year",
            "batch",
            "admission_type",
            "metric_type",
            "fact_version",
            "engine_version",
            name="uq_calibrated_fact_scope_version",
        ),
        Index(
            "ix_calibrated_fact_scope",
            "admission_unit",
            "school_code",
            "campus",
            "reference_year",
            "batch",
            "admission_type",
            "metric_type",
        ),
        Index(
            "ix_calibrated_fact_status_grade",
            "effective_status",
            "confidence_grade",
        ),
    )

    # Versioning & status
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    fact_version: Mapped[str] = mapped_column(String(48), nullable=False, default="v1", server_default="v1", index=True)
    engine_version: Mapped[str] = mapped_column(
        String(48),
        nullable=False,
        default="evidence_calibration_v1",
        server_default="evidence_calibration_v1",
        index=True,
    )
    calibrated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    effective_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="active", server_default="active", index=True
    )

    # Core business scope
    city: Mapped[str] = mapped_column(String(64), nullable=False, default="西安", server_default="西安", index=True)
    admission_unit: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    district: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    plan_district: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    school_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    school_name: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    school_code: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="", index=True)
    campus: Mapped[str] = mapped_column(String(80), nullable=False, default="", server_default="", index=True)
    reference_year: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    batch: Mapped[str] = mapped_column(
        String(64), nullable=False, default="第二批次", server_default="第二批次", index=True
    )
    admission_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="统招", server_default="统招", index=True
    )
    metric_type: Mapped[str] = mapped_column(String(40), nullable=False, index=True)

    # Calibrated estimates (interval-first)
    point_estimate: Mapped[float | None] = mapped_column(Float, nullable=True)
    interval_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    interval_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    rank_interval_low: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rank_interval_high: Mapped[int | None] = mapped_column(Integer, nullable=True)
    percentile_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    percentile_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    score_full_mark: Mapped[float | None] = mapped_column(Float, nullable=True)
    applicability_conditions_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)

    # Sufficiency & confidence
    highest_evidence_tier: Mapped[str] = mapped_column(String(8), nullable=False, default="L4", server_default="L4")
    raw_post_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    effective_independent_samples: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0")
    independent_platform_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    independent_cluster_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    dispersion_metric: Mapped[float | None] = mapped_column(Float, nullable=True)
    confidence_grade: Mapped[str] = mapped_column(
        String(24), nullable=False, default="D_low_lead", server_default="D_low_lead", index=True
    )
    confidence_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0")
    can_enter_prediction_model: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0", index=True
    )
    can_serve_as_safety_anchor: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0", index=True
    )

    # Audit & traceability
    conflict_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="insufficient", server_default="insufficient", index=True
    )
    cross_validation_checks_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    conflict_resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    supporting_evidence_ids_json: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    outlier_evidence_ids_json: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    step_audit_log_json: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    published_fact_id: Mapped[str | None] = mapped_column(ForeignKey("data_facts.id"), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
