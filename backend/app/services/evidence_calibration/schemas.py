"""Independent contracts and enums for P1-1 two-layer admission evidence calibration.

Strictly decoupled from legacy `DataFact.confidence` and `Forecast.confidence` enums.
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field


class AuthorType(str, Enum):
    OFFICIAL = "official"
    PARENT_STUDENT = "parent_student"
    MEDIA_VERTICAL = "media_vertical"
    AGENCY_SUSPECTED = "agency_suspected"
    UNKNOWN = "unknown"


class EvidenceTier(str, Enum):
    L1 = "L1"
    L2 = "L2"
    L3 = "L3"
    L4 = "L4"


class AdmissionType(str, Enum):
    GENERAL = "统招"
    DIRECTED_TO_GENERAL = "定转统"
    DIRECTED = "定向"
    SUPPLEMENTARY = "补录"
    EXPERIMENTAL = "实验班"
    CONTRACT = "签约"
    MOCK_CONVERSION = "模考换算"
    UNKNOWN = "未知"


class MetricType(str, Enum):
    CUTOFF_SCORE = "cutoff_score"
    CUTOFF_RANK = "cutoff_rank"
    INDIVIDUAL_ADMITTED = "individual_admitted"
    INDIVIDUAL_REJECTED = "individual_rejected"
    MOCK_SCORE_TO_RANK = "mock_score_to_rank"
    CONTRACT_THRESHOLD = "contract_threshold"
    QUOTA = "quota"
    REPUTATION_TAG = "reputation_tag"


class ScoreBasis(str, Enum):
    RAW = "raw"
    WITH_BONUS = "with_bonus"
    WITH_PE = "with_pe"
    UNKNOWN = "unknown"


class ConfidenceGrade(str, Enum):
    A_OFFICIAL = "A_official"
    B_HIGH = "B_high"
    C_MEDIUM = "C_medium"
    D_LOW_LEAD = "D_low_lead"


class EffectiveStatus(str, Enum):
    ACTIVE = "active"
    DOWNGRADED = "downgraded"
    FROZEN_ANOMALY = "frozen_anomaly"
    SUPERSEDED = "superseded"


class ConflictStatus(str, Enum):
    CONSISTENT = "consistent"
    MINOR_SPREAD = "minor_spread"
    BIMODAL_SPLIT = "bimodal_split"
    MAJOR_CONFLICT = "major_conflict"
    INSUFFICIENT = "insufficient"
    FROZEN_ANOMALY = "frozen_anomaly"


class CalibrationScope(BaseModel):
    city: str = "西安"
    admission_unit: str
    district: str | None = None
    plan_district: str | None = None
    school_id: str | None = None
    school_name: str
    school_code: str = ""
    campus: str = ""
    reference_year: int
    batch: str = "第二批次"
    admission_type: AdmissionType = AdmissionType.GENERAL
    metric_type: MetricType = MetricType.CUTOFF_SCORE


class RawEvidenceCreate(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    capture_time: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    publish_time: datetime | None = None
    source_platform: str
    source_url: str | None = None
    source_post_id: str | None = None
    author_id_hash: str | None = None
    author_type: AuthorType = AuthorType.UNKNOWN
    source_tier: EvidenceTier = EvidenceTier.L3
    has_primary_artifact: bool = False
    is_ai_summary_without_source: bool = False
    source_id: str | None = None
    evidence_id: str | None = None

    city: str = "西安"
    admission_unit: str = ""
    district: str | None = None
    plan_district: str | None = None
    school_id: str | None = None
    school_name: str
    school_code: str | None = None
    campus: str | None = None
    reference_year: int | None = None
    batch: str = "第二批次"
    admission_type: AdmissionType = AdmissionType.UNKNOWN
    metric_type: MetricType = MetricType.CUTOFF_SCORE

    raw_value: str | None = None
    numeric_min: float | None = None
    numeric_max: float | None = None
    score_full_mark: float | None = None
    score_basis: ScoreBasis = ScoreBasis.UNKNOWN
    reported_rank: int | None = None
    normalized_rank: int | None = None
    normalized_percentile: float | None = None
    conditions_json: dict[str, Any] = Field(default_factory=dict)

    content_fingerprint: str | None = None
    origin_cluster_key: str | None = None
    marketing_risk_score: float = Field(default=0.0, ge=0.0, le=1.0)
    stale_repost_flag: bool = False
    validation_flags_json: list[str] = Field(default_factory=list)
    raw_payload_json: dict[str, Any] = Field(default_factory=dict)


class RawEvidenceInput(RawEvidenceCreate):
    """Input model accepted directly by the pure cross-validation engine."""


class RawEvidenceRead(RawEvidenceCreate):
    effective_tier: EvidenceTier | None = None
    created_at: datetime | None = None

    model_config = {"from_attributes": True}


class ScoreRankPoint(BaseModel):
    score: float
    cumulative_rank: int = Field(ge=1)
    percentile: float | None = Field(default=None, ge=0.0, le=1.0)


class ScoreRankTable(BaseModel):
    year: int
    score_full_mark: float = Field(gt=0)
    total_candidates: int | None = Field(default=None, ge=1)
    points: list[ScoreRankPoint] = Field(default_factory=list)


class HistoricalBaseline(BaseModel):
    reference_year: int
    cutoff_score: float | None = None
    score_full_mark: float | None = None
    cutoff_rank: int | None = Field(default=None, ge=1)
    cutoff_percentile: float | None = Field(default=None, ge=0.0, le=1.0)
    admission_type: AdmissionType = AdmissionType.GENERAL
    is_official: bool = True


class PeerSchoolConstraint(BaseModel):
    peer_school_name: str
    peer_school_code: str | None = None
    relation: Literal["higher_than_target", "lower_than_target"]
    peer_score: float | None = None
    peer_score_full_mark: float | None = None
    peer_rank: int | None = Field(default=None, ge=1)
    peer_percentile: float | None = Field(default=None, ge=0.0, le=1.0)
    tolerance_score: float = 2.0
    tolerance_rank: int = 300


class QuotaCapacityContext(BaseModel):
    planned_quota: int = Field(ge=1)
    higher_tier_cumulative_quota: int | None = Field(default=None, ge=0)
    expected_rank_floor: int | None = Field(default=None, ge=1)
    expected_rank_ceiling: int | None = Field(default=None, ge=1)
    total_candidates: int | None = Field(default=None, ge=1)
    yield_rate_min: float = 0.35
    yield_rate_max: float = 1.60


class CrossValidationContext(BaseModel):
    target_score_full_mark: float | None = None
    score_rank_tables: list[ScoreRankTable] = Field(default_factory=list)
    historical_baselines: list[HistoricalBaseline] = Field(default_factory=list)
    peer_school_hierarchy: list[PeerSchoolConstraint] = Field(default_factory=list)
    quota_capacity_context: QuotaCapacityContext | None = None


class CrossValidationCheckResult(BaseModel):
    check_name: str
    status: Literal["passed", "warning", "failed", "skipped_no_baseline"]
    detail: str
    metrics: dict[str, Any] = Field(default_factory=dict)


class StepAuditEntry(BaseModel):
    step: int
    name: str
    summary: str
    details: dict[str, Any] = Field(default_factory=dict)


class EvidenceNormalizationUpdate(BaseModel):
    evidence_id: str
    effective_tier: EvidenceTier
    stale_repost_flag: bool
    normalized_rank: int | None = None
    normalized_percentile: float | None = None
    validation_flags: list[str] = Field(default_factory=list)


class CalibratedFactOutput(BaseModel):
    fact_version: str = "v1"
    engine_version: str = "evidence_calibration_v1"
    calibrated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    effective_status: EffectiveStatus

    city: str = "西安"
    admission_unit: str
    district: str | None = None
    plan_district: str | None = None
    school_id: str | None = None
    school_name: str
    school_code: str = ""
    campus: str = ""
    reference_year: int
    batch: str = "第二批次"
    admission_type: AdmissionType
    metric_type: MetricType

    point_estimate: float | None = None
    interval_low: float | None = None
    interval_high: float | None = None
    rank_interval_low: int | None = None
    rank_interval_high: int | None = None
    percentile_low: float | None = None
    percentile_high: float | None = None
    score_full_mark: float | None = None
    applicability_conditions_json: dict[str, Any] = Field(default_factory=dict)

    highest_evidence_tier: EvidenceTier
    raw_post_count: int = 0
    effective_independent_samples: float = 0.0
    independent_platform_count: int = 0
    independent_cluster_count: int = 0
    dispersion_metric: float | None = None
    confidence_grade: ConfidenceGrade
    confidence_score: float = 0.0
    can_enter_prediction_model: bool = False
    can_serve_as_safety_anchor: bool = False

    conflict_status: ConflictStatus
    cross_validation_checks_json: dict[str, dict[str, Any]] = Field(default_factory=dict)
    conflict_resolution_note: str | None = None
    supporting_evidence_ids_json: list[str] = Field(default_factory=list)
    outlier_evidence_ids_json: list[str] = Field(default_factory=list)
    step_audit_log_json: list[dict[str, Any]] = Field(default_factory=list)
    published_fact_id: str | None = None

    # Non-persisted per-evidence normalization updates so the service can backfill raw rows.
    evidence_updates: list[EvidenceNormalizationUpdate] = Field(default_factory=list)


class CalibratedFactRead(BaseModel):
    id: str
    fact_version: str
    engine_version: str
    calibrated_at: datetime
    effective_status: EffectiveStatus

    city: str
    admission_unit: str
    district: str | None = None
    plan_district: str | None = None
    school_id: str | None = None
    school_name: str
    school_code: str = ""
    campus: str = ""
    reference_year: int
    batch: str
    admission_type: AdmissionType
    metric_type: MetricType

    point_estimate: float | None = None
    interval_low: float | None = None
    interval_high: float | None = None
    rank_interval_low: int | None = None
    rank_interval_high: int | None = None
    percentile_low: float | None = None
    percentile_high: float | None = None
    score_full_mark: float | None = None
    applicability_conditions_json: dict[str, Any] = Field(default_factory=dict)

    highest_evidence_tier: EvidenceTier
    raw_post_count: int
    effective_independent_samples: float
    independent_platform_count: int
    independent_cluster_count: int
    dispersion_metric: float | None = None
    confidence_grade: ConfidenceGrade
    confidence_score: float
    can_enter_prediction_model: bool
    can_serve_as_safety_anchor: bool

    conflict_status: ConflictStatus
    cross_validation_checks_json: dict[str, Any] = Field(default_factory=dict)
    conflict_resolution_note: str | None = None
    supporting_evidence_ids_json: list[str] = Field(default_factory=list)
    outlier_evidence_ids_json: list[str] = Field(default_factory=list)
    step_audit_log_json: list[dict[str, Any]] = Field(default_factory=list)
    published_fact_id: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    model_config = {"from_attributes": True}
