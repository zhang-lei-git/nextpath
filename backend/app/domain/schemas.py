from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class ExamCreate(BaseModel):
    submission_key: str | None = Field(default=None, max_length=80)
    name: str = Field(min_length=1, max_length=80)
    exam_date: date
    total_score: float = Field(ge=0, le=1000, allow_inf_nan=False)
    total_full_mark: float | None = Field(default=None, gt=0, le=1000, allow_inf_nan=False)
    physical_score: float | None = Field(default=60, ge=0, le=60,allow_inf_nan=False)
    score_includes_pe: bool = True
    class_rank: int | None = Field(default=None, ge=1)
    grade_rank: int | None = Field(default=None, ge=1)
    grade_size: int | None = Field(default=None, ge=1)
    district_rank: int | None = Field(default=None, ge=1)
    exam_scope: str | None = Field(default=None, max_length=120)
    participant_scope: str | None = Field(default=None, max_length=32)
    participant_count: int | None = Field(default=None, ge=1)
    paper_version: str | None = Field(default=None, max_length=80)
    comparison_mode: Literal["standard", "special"] = "standard"
    scores: dict[str, float] = Field(default_factory=dict)

    @model_validator(mode="after")
    def grade_rank_is_within_grade_size(self) -> "ExamCreate":
        from math import isfinite
        if any(not isfinite(value) for value in self.scores.values()):
            raise ValueError('各科成绩必须是有效数值')
        if self.physical_score is None:
            self.physical_score = 60
        academic_scores = {
            key: value for key, value in self.scores.items()
            if key != "pe" and isinstance(value, (int, float))
        }
        if academic_scores:
            physical_score = self.scores.get("pe", self.physical_score)
            if not isinstance(physical_score, (int, float)) or not 0 <= physical_score <= 60:
                raise ValueError("体育成绩应在 0 到 60 分之间")
            self.physical_score = float(physical_score)
            self.scores = {**academic_scores, "pe": self.physical_score}
        if any(value < 0 for value in self.scores.values()):
            raise ValueError("各科成绩不能为负数")
        inclusive = self.total_score + (0 if self.score_includes_pe else self.physical_score)
        if self.total_full_mark and inclusive > self.total_full_mark:
            raise ValueError("含体育总分不能超过本次计分满分")
        if self.grade_rank and self.grade_size and self.grade_rank > self.grade_size:
            raise ValueError("年级排名不能大于年级人数")
        if self.participant_count and self.grade_size and self.participant_scope == "年级" and self.participant_count != self.grade_size:
            raise ValueError("参与范围为年级时，参考人数应与年级人数一致")
        return self


class ExamRead(ExamCreate):
    id: str
    inclusive_total_score: float | None = None
    analysis_status: str = "pending"
    analysis_error: str | None = None
    analysis_attempts: int = 0
    analysis_started_at: datetime | None = None
    analysis_finished_at: datetime | None = None
    analysis_duration_ms: int | None = None
    revision: int = 1

    model_config = {"from_attributes": True}

    @model_validator(mode="after")
    def populate_inclusive_total_score(self) -> "ExamRead":
        if self.inclusive_total_score is None:
            if not self.score_includes_pe:
                physical_score = self.physical_score if self.physical_score is not None else 60
                self.inclusive_total_score = round(self.total_score + physical_score, 2)
            else:
                self.inclusive_total_score = self.total_score
        return self


class ExamListItem(ExamRead):
    inclusive_total_score: float
    analysis_full_mark: float | None = None


class ExamUpdate(ExamCreate):
    pass


class ActionItem(BaseModel):
    title: str
    detail: str
    priority: Literal["high", "medium", "low"]


class HomeFirstScreen(BaseModel):
    """Compact parent-facing summary for the homepage status card."""
    student_name: str
    score: str
    full_mark: float | None = None
    score_rate: str
    grade_text: str
    class_text: str | None = None
    rank_text: str
    school_scope: str
    clarity: str
    school_tiers: list[dict] = Field(default_factory=list)
    rank_basis_note: str | None = None
    safety_guardrail_warning: str | None = None


class Forecast(BaseModel):
    tier: str
    estimated_rank_range: tuple[int, int]
    target_gap: float | None
    confidence: Literal["low", "medium", "high"]
    basis: list[str]
    model_version: str
    reference_year: int
    current_rank: int | None = None
    target_rank: int | None = None
    target_rank_gap: int | None = None
    position_note: str | None = None
    estimated_percentile_range: tuple[float, float] | None = None
    current_percentile: float | None = None
    target_percentile: float | None = None
    target_percentile_gap: float | None = None
    projected_total_range: tuple[float, float] | None = None
    historical_equivalent_score_range: tuple[float, float] | None = None
    score_bridge_method: str | None = None
    score_bridge_source: str | None = None
    position_method: str | None = None
    position_channels: dict[str, dict] = Field(default_factory=dict)
    position_conflict_pp: float | None = None
    current_snapshot: "ForecastScenario | None" = None
    reasonable_projection: "ForecastScenario | None" = None
    exam_outcomes: list["ExamOutcomeScenario"] = Field(default_factory=list)
    prediction_level: Literal["complete", "basic", "unavailable"] = "basic"
    target_comparison: "TargetComparison | None" = None
    school_tiers: dict[str, list[str]] = Field(default_factory=lambda: {"reach": [], "match": [], "safe": []})
    missing_inputs: list[str] = Field(default_factory=list)
    candidate_count_range: tuple[int, int] | None = None
    candidate_count_confidence: str | None = None
    safety_guardrail_warning: str | None = None
    confidence_guardrail_summary: dict | None = None
    projection_basis: Literal[
        "junior_school_tier_prior",
        "district_rank",
        "paired_calibration",
        "score_baseline",
    ] | None = None
    junior_tier_code: Literal["T1", "T2", "T3"] | None = None
    has_distinct_views: bool = False
    preferred_commuter_zones: list[str] = Field(default_factory=list)
    inferred_commuter_zones: list[str] = Field(default_factory=list)


class ForecastScenario(BaseModel):
    title: str
    total_range: tuple[float, float] | None = None
    total_full_mark: float | None = None
    tier: str
    estimated_rank_range: tuple[int, int] = (0, 0)
    estimated_percentile_range: tuple[float, float] | None = None
    current_percentile: float | None = None
    target_percentile_gap: float | None = None
    target_rank_gap: int | None = None
    summary: str
    confidence: Literal["low", "medium", "high"] = "low"
    range_usable: bool = False
    position_available: bool = False
    school_scope: str | None = None
    clarity: Literal["初步估算", "逐渐清晰", "相对稳定"] = "初步估算"
    school_tiers: dict[str, list[str]] = Field(default_factory=lambda: {"reach": [], "match": [], "safe": []})
    school_candidates: dict[str, list[str]] | None = None
    school_fit: dict[str, dict] = Field(default_factory=dict)
    parent_reasons: list[str] = Field(default_factory=list)
    representative_schools: list[str] = Field(default_factory=list)
    school_discovery_message: str = ""
    safety_anchor_eligible: bool | None = None
    safety_guardrail_warning: str | None = None
    school_guardrails: dict[str, dict] = Field(default_factory=dict)
    safety_intercepted_schools: list[dict] = Field(default_factory=list)
    fallback_safe_schools: list[dict] = Field(default_factory=list)
    excluded_unverified_schools: list[dict] = Field(default_factory=list)


class ExamOutcomeScenario(ForecastScenario):
    key: Literal["steady", "strong", "variable"]
    target_relation: str | None = None


class TargetComparison(BaseModel):
    school: str
    school_rank_range: tuple[int, int] | None = None
    current_gap_rank_range: tuple[int, int] | None = None
    projected_gap_rank_range: tuple[int, int] | None = None
    risk: Literal["已进入", "稳妥", "匹配", "边界冲刺", "仍有差距", "数据不足"]
    current_relation: str | None = None
    projected_relation: str | None = None
    confidence_grade: str | None = None
    confidence_label: str | None = None
    display_value_mode: str | None = None
    display_score_text: str | None = None
    display_interval: list[float] | None = None
    display_point_estimate: float | None = None
    reference_year: int | None = None
    reference_score: float | None = None
    reference_rank: int | None = None
    current_score_gap: float | None = None
    current_rank_gap: int | None = None
    projected_score_gap: float | None = None
    projected_rank_gap: int | None = None
    school_district: str | None = None
    school_nature: str | None = None
    caliber_tags: dict | None = None
    safety_anchor_eligible: bool | None = None
    safety_guardrail_warning: str | None = None
    evidence_disclosure: dict | None = None


class DashboardResponse(BaseModel):
    analysis_run_id: str | None = None
    report_id: str | None = None
    analysis_at: datetime | None = None
    student_name: str
    cohort_year: int = 2027
    admission_region: str = "西安城六区"
    profile_complete: bool
    junior_school: str | None
    grade: str | None
    class_type_standard: str | None = None
    class_type_raw: str | None = None
    target_school: str | None
    preferred_zones: list[str] = Field(default_factory=list)
    latest_exam: ExamRead | None
    forecast: Forecast | None
    action_items: list[ActionItem]
    trend: list[ExamRead]
    change_summary: "ScoreChangeSummary | None" = None
    report: "AdmissionReport | None" = None
    first_screen: "HomeFirstScreen | None" = None
    parent_analysis: dict | None = None
    report_update: str | None = None


class ScoreChangeSummary(BaseModel):
    comparable: bool
    previous_exam_name: str | None = None
    previous_exam_date: date | None = None
    summary: str = ""
    reference_change: str | None = None
    total_delta: float | None = None
    score_rate_delta: float | None = None
    grade_rank_delta: int | None = None
    grade_percentile_delta: float | None = None
    city_rank_delta: tuple[int, int] | None = None
    school_scope_changed: bool = False
    previous_position_range: tuple[int, int] | None = None
    previous_target_relation: str | None = None
    previous_target_gap: tuple[int, int] | None = None
    previous_safe_count: int | None = None


class TrendPoint(BaseModel):
    exam_id: str
    exam_name: str
    exam_date: date
    total_score: float
    full_mark: float | None
    score_rate: float | None
    grade_percentile: float | None = None
    class_rank: int | None = None
    grade_rank: int | None = None
    estimated_rank_range: tuple[int, int] | None = None
    projected_rank_range: tuple[int, int] | None = None
    projected_rank_center: int | None = None
    current_rank_range: tuple[int, int] | None = None
    current_rank_center: int | None = None
    has_distinct_views: bool = False
    projection_basis: str | None = None
    comparison_mode: str = "standard"


class TrendResponse(BaseModel):
    points: list[TrendPoint]
    full_mark_label: str = ""


class StudentProfileUpdate(BaseModel):
    student_name: str = Field(min_length=1, max_length=64)
    junior_school: str = Field(min_length=1, max_length=128)
    grade: str = Field(default="初三", pattern="^(初一|初二|初三)$")
    cohort_year: int = Field(default=2027, ge=2020, le=2100)
    admission_region: Literal["西安城六区", "西咸新区", "周边县区"] = "西安城六区"
    class_type_raw: str | None = Field(default=None, max_length=80)
    class_type_standard: Literal["创新", "重点", "平行", "未知"] = "未知"
    target_school: str | None = Field(default=None, max_length=128)
    preferred_zones: list[str] = Field(default_factory=list)

    @field_validator("preferred_zones", mode="before")
    @classmethod
    def sanitize_preferred_zones_field(cls, value):
        from app.services.commuter_zone import sanitize_commuter_zones
        if value is None:
            return []
        if isinstance(value, str):
            return sanitize_commuter_zones([value])
        if isinstance(value, (list, tuple, set)):
            return sanitize_commuter_zones(value)
        return []


class StudentProfileRead(BaseModel):
    id: str
    student_name: str
    junior_school: str | None
    grade: str | None
    cohort_year: int
    admission_region: str
    class_type_raw: str | None
    class_type_standard: str
    target_school: str | None
    preferred_zones: list[str] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class AdmissionScoringSchemeRead(BaseModel):
    city: str
    cohort_year: int
    total_full_mark: float
    counted_subjects: dict[str, float]
    source_title: str
    source_url: str


class AdmissionReport(BaseModel):
    headline: str
    current_position: str
    trend_summary: str
    target_summary: str
    school_context: str
    policy_summary: str
    key_points: list[str]
    data_sources: list[str]


class StudentReportRead(BaseModel):
    id: str
    exam_id: str
    title: str
    status: str
    report_type: Literal["exam", "monthly"] = "exam"
    period_key: str | None = None
    created_at: datetime
    preview: dict = Field(default_factory=dict)

    model_config = {"from_attributes": True}


class StudentReportDetail(StudentReportRead):
    content: dict


class StudentReportAccess(BaseModel):
    url: str
    expires_in: int


class ImportResponse(BaseModel):
    import_id: str
    status: str
    extraction: ExamCreate
    message: str
    recognition_status: Literal['recognized','manual_required','reused'] = 'manual_required'
    pe_confirmation_required: bool = False
    pe_detected: bool = False
    exam_date_detected: bool = False
    total_from_subjects: bool = False
    total_detected: bool = False


SourceType = Literal["official", "school_official", "media", "expert", "parent", "manual"]
Reliability = Literal["official", "verified", "observation"]
FactType = Literal["school", "admission", "policy"]
FactStatus = Literal["pending_review", "approved", "rejected"]


class DataSourceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    source_type: SourceType
    reliability: Reliability = "observation"
    homepage_url: str | None = Field(default=None, max_length=512)


class DataSourceUpdate(DataSourceCreate):
    is_active: bool = True


class DataSourceRead(DataSourceCreate):
    id: str
    is_active: bool
    created_at: datetime

    model_config = {"from_attributes": True}


class EvidenceCreate(BaseModel):
    source_id: str | None = None
    title: str = Field(min_length=1, max_length=240)
    url: str | None = Field(default=None, max_length=1024)
    file_path: str | None = Field(default=None, max_length=512)
    excerpt: str | None = Field(default=None, max_length=4000)


class EvidenceRead(EvidenceCreate):
    id: str
    captured_at: datetime
    source_name: str | None = None
    source_type: SourceType | None = None

    model_config = {"from_attributes": True}


class DataIngestionRead(BaseModel):
    id: str
    source_id: str | None
    evidence_id: str | None
    ingestion_type: str
    title: str
    original_filename: str | None
    file_path: str | None
    source_url: str | None
    extraction_text: str | None
    suggested_facts: list
    status: str
    error_message: str | None
    created_at: datetime

    model_config = {"from_attributes": True}


class CollectionJobCreate(BaseModel):
    source_id: str | None = None
    name: str = Field(min_length=1, max_length=160)
    target_url: str = Field(min_length=8, max_length=1024, pattern=r"^https?://")
    collection_type: str = Field(default="web_page", max_length=32)
    region: str | None = Field(default=None, max_length=80)
    data_type: str | None = Field(default=None, max_length=32)
    extraction_hint: str | None = Field(default=None, max_length=1000)
    interval_minutes: int = Field(default=1440, ge=15, le=10080)
    timeout_seconds: int = Field(default=30, ge=5, le=300)
    max_retries: int = Field(default=3, ge=0, le=10)
    rate_limit_per_minute: int = Field(default=10, ge=1, le=120)
    parser_key: str = Field(default="default", max_length=80)
    governance_rule_version: str | None = Field(default=None, max_length=48)
    owner: str | None = Field(default=None, max_length=64)
    priority: int = Field(default=50, ge=0, le=100)
    is_active: bool = True


class CollectionJobUpdate(BaseModel):
    source_id: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=160)
    target_url: str | None = Field(default=None, min_length=8, max_length=1024, pattern=r"^https?://")
    collection_type: str | None = Field(default=None, max_length=32)
    region: str | None = Field(default=None, max_length=80)
    data_type: str | None = Field(default=None, max_length=32)
    extraction_hint: str | None = Field(default=None, max_length=1000)
    interval_minutes: int | None = Field(default=None, ge=15, le=10080)
    timeout_seconds: int | None = Field(default=None, ge=5, le=300)
    max_retries: int | None = Field(default=None, ge=0, le=10)
    rate_limit_per_minute: int | None = Field(default=None, ge=1, le=120)
    parser_key: str | None = Field(default=None, max_length=80)
    governance_rule_version: str | None = Field(default=None, max_length=48)
    owner: str | None = Field(default=None, max_length=64)
    priority: int | None = Field(default=None, ge=0, le=100)
    is_active: bool | None = None


class CollectionJobRead(CollectionJobCreate):
    id: str
    archived: bool = False
    last_run_at: datetime | None
    last_status: str | None
    last_message: str | None
    created_at: datetime

    model_config = {"from_attributes": True}


class SourceSnapshotRead(BaseModel):
    id: str
    run_id: str
    evidence_id: str | None
    source_url: str
    final_url: str | None
    response_status: int | None
    content_hash: str | None
    attachment_hash: str | None
    structure_hash: str | None
    storage_path: str | None
    change_type: str
    diff_summary: dict
    captured_at: datetime

    model_config = {"from_attributes": True}


class ProcessingStepRead(BaseModel):
    id: str
    run_id: str
    snapshot_id: str | None
    step_name: str
    status: str
    processor_version: str | None
    input_payload: dict
    output_payload: dict
    error_message: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}


class CollectionRunRead(BaseModel):
    id: str
    job_id: str
    trigger_type: str
    status: str
    idempotency_key: str
    attempt: int
    item_count: int
    changed_count: int
    error_message: str | None
    scheduled_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}


class CollectionRunDetail(CollectionRunRead):
    snapshots: list[SourceSnapshotRead] = Field(default_factory=list)
    steps: list[ProcessingStepRead] = Field(default_factory=list)


class CollectionReprocessRequest(BaseModel):
    parser_key: str | None = Field(default=None, max_length=80)
    governance_rule_version: str | None = Field(default=None, max_length=48)


class GovernanceRuleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    version: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    status: Literal["active", "inactive"] = "active"
    rules: dict = Field(default_factory=dict)


class GovernanceRuleRead(GovernanceRuleCreate):
    id: str
    created_by: str
    created_at: datetime

    model_config = {"from_attributes": True}


class OperationAlertRead(BaseModel):
    id: str
    alert_type: str
    severity: str
    source_id: str | None
    job_id: str | None
    run_id: str | None
    status: str
    title: str
    details: dict
    created_at: datetime
    resolved_at: datetime | None

    model_config = {"from_attributes": True}


class OperationAlertUpdate(BaseModel):
    status: Literal["open", "resolved"]
    resolution_note: str | None = Field(default=None,max_length=2000)


class DataGapCreate(BaseModel):
    region: str = Field(min_length=1, max_length=80)
    junior_school: str | None = Field(default=None, max_length=128)
    class_type_standard: str | None = Field(default=None, max_length=24)
    assessment_stage: str | None = Field(default=None, max_length=32)
    gap_type: str = Field(min_length=1, max_length=48)
    affected_users: int = Field(default=1, ge=1, le=1_000_000)
    details: dict = Field(default_factory=dict)


class DataGapRead(DataGapCreate):
    id: str
    priority_score: float
    status: Literal["open", "resolved"]
    created_at: datetime
    resolved_at: datetime | None

    model_config = {"from_attributes": True}


class DataGapUpdate(BaseModel):
    status: Literal["open", "resolved"]
    owner: str | None = Field(default=None,max_length=100)
    stage: str | None = Field(default=None,max_length=40)
    resolution_note: str | None = Field(default=None,max_length=2000)
    release_id: str | None = None


class DataFactCreate(BaseModel):
    fact_type: FactType
    entity_name: str = Field(min_length=1, max_length=160)
    field: str = Field(min_length=1, max_length=80)
    region: str = Field(min_length=1, max_length=80)
    reference_year: int = Field(ge=2020, le=2100)
    scope: dict = Field(default_factory=dict)
    value: dict = Field(default_factory=dict)
    evidence_ids: list[str] = Field(default_factory=list)
    confidence: Reliability = "observation"


class DataFactReview(BaseModel):
    decision: Literal["approved", "rejected"]
    note: str | None = Field(default=None, max_length=2000)
    corrected: DataFactCreate | None = None


class AdmissionImportRow(BaseModel):
    school: str = Field(min_length=1, max_length=160)
    score: float = Field(ge=0, le=1000, allow_inf_nan=False)
    full_mark: float = Field(gt=0, le=1000, allow_inf_nan=False)
    rank: int | None = Field(default=None, ge=1)
    school_code: str | None = Field(default=None, max_length=40)
    campus: str = Field(min_length=1, max_length=80)
    batch: str = Field(min_length=1, max_length=80)
    admission_type: Literal["统招", "定向", "补录"]


class AdmissionImportCreate(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    source_id: str | None = None
    source_url: str | None = Field(default=None, max_length=1024, pattern=r"^https?://")
    published_on: date
    region: str = Field(min_length=1, max_length=80)
    reference_year: int = Field(ge=2020, le=2100)
    excerpt: str = Field(default="", max_length=4000)
    rows: list[AdmissionImportRow] = Field(min_length=1, max_length=200)
    evidence_ids: list[str] = Field(default_factory=list, max_length=20)


class DataFactRead(DataFactCreate):
    id: str
    status: FactStatus
    review_note: str | None
    created_at: datetime
    reviewed_at: datetime | None

    model_config = {"from_attributes": True}


class DataReleaseCreate(BaseModel):
    base_release_id: str | None = None
    remove_fact_ids: list[str] = Field(default_factory=list)
    name: str = Field(min_length=1, max_length=160)
    region: str = Field(min_length=1, max_length=80)
    reference_year: int = Field(ge=2020, le=2100)
    fact_ids: list[str] = Field(min_length=1)
    environment: Literal["production", "test"] = "production"
    data_purpose: Literal["forecast", "school_directory", "demo_or_backtest", "backtest_only"] = "forecast"
    usable_for_prediction: bool = True
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    notes: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def prediction_usage_matches_environment(self) -> "DataReleaseCreate":
        from datetime import timezone
        for field in ('valid_from', 'valid_until'):
            value = getattr(self, field)
            if value and value.tzinfo is None:
                setattr(self, field, value.replace(tzinfo=timezone.utc))
        if self.usable_for_prediction and (self.environment != "production" or self.data_purpose != "forecast"):
            raise ValueError("只有 production/forecast 发布版本可以用于预测")
        if self.valid_from and self.valid_until and self.valid_until <= self.valid_from:
            raise ValueError("失效时间必须晚于生效时间")
        return self


class SchoolRevisionCreate(BaseModel):
    region: str = Field(default='西安',max_length=80)
    reference_year: int = Field(default=2026,ge=2020,le=2100)
    section: Literal['basic','classes','outcomes','conditions']
    source_fact_id: str | None = None
    value: dict
    evidence_ids: list[str] = Field(min_length=1)
    reason: str = Field(min_length=1,max_length=1000)


class DataReleaseRead(BaseModel):
    id: str
    name: str
    region: str
    reference_year: int
    environment: str
    data_purpose: str
    usable_for_prediction: bool
    valid_from: datetime | None
    valid_until: datetime | None
    notes: str | None
    published_at: datetime
    fact_count: int = 0

    model_config = {"from_attributes": True}


class FactLineageRead(BaseModel):
    fact: DataFactRead
    evidence: list[EvidenceRead]
    snapshots: list[SourceSnapshotRead]
    steps: list[ProcessingStepRead]
    releases: list[DataReleaseRead]


class ConsumerFact(BaseModel):
    id: str
    fact_type: FactType
    entity_name: str
    field: str
    region: str
    reference_year: int
    scope: dict
    value: dict
    confidence: Reliability
    evidence: list[EvidenceRead]


class ConsumerDataResponse(BaseModel):
    release: DataReleaseRead | None
    facts: list[ConsumerFact]
    historical_school_reference: dict | None = None
    school_rank_range: tuple[int, int] | None = None
    school_profile: dict | None = None
    admission_references: list[dict] = Field(default_factory=list)
    confidence_grade: str | None = None
    confidence_label: str | None = None
    display_value_mode: str | None = None
    caliber_tags: dict | None = None
    safety_anchor_eligible: bool | None = None
    safety_guardrail_warning: str | None = None
    evidence_disclosure: dict | None = None
    calibrated_fact: dict | None = None
    calibrated_facts: list[dict] = Field(default_factory=list)


class AnalysisModelUpdate(BaseModel):
    parameters: dict = Field(default_factory=dict)
    status: Literal["candidate", "active", "inactive"] = "candidate"


class AnalysisModelRead(BaseModel):
    id: str
    name: str
    version: str
    analysis_type: str
    region: str
    status: str
    parameters: dict
    quality_metrics: dict
    created_at: datetime

    model_config = {"from_attributes": True}


class AnalysisValidationCreate(BaseModel):
    passed: bool = False
    evaluation_kind: Literal['historical_holdout', 'contract_regression', 'manual_review'] = 'manual_review'
    data_release_id: str | None = None
    validation_year: int = Field(ge=2020, le=2100)
    sample_size: int = Field(default=0, ge=0)
    median_absolute_rank_error: float | None = Field(default=None, ge=0)
    interval_coverage: float | None = Field(default=None, ge=0, le=1)
    notes: str | None = Field(default=None, max_length=2000)


class AnalysisValidationRead(AnalysisValidationCreate):
    id: str
    model_id: str
    created_at: datetime

    model_config = {"from_attributes": True}


CalibrationStatus = Literal["pending_review", "approved", "rejected"]


class PositionCalibrationSampleCreate(BaseModel):
    region: str = Field(default="西安", min_length=1, max_length=80)
    junior_school: str = Field(min_length=1, max_length=128)
    school_level: str | None = Field(default=None, max_length=80)
    class_type_raw: str | None = Field(default=None, max_length=80)
    class_type_standard: Literal["创新", "重点", "平行", "未知"] = "未知"
    assessment_stage: str = Field(min_length=1, max_length=32)
    assessment_date: date | None = None
    cohort_year: int = Field(ge=2020, le=2100)
    mock_total_score: float | None = Field(default=None, ge=0, le=1000)
    mock_full_mark: float | None = Field(default=None, gt=0, le=1000)
    grade_rank: int | None = Field(default=None, ge=1)
    grade_size: int | None = Field(default=None, ge=1)
    final_total_score: float | None = Field(default=None, ge=0, le=1000)
    final_full_mark: float | None = Field(default=None, gt=0, le=1000)
    anonymous_group: str | None = Field(default=None, max_length=80)
    final_city_rank: int | None = Field(default=None, ge=1)
    final_candidate_count: int | None = Field(default=None, ge=1)
    evidence_ids: list[str] = Field(default_factory=list)
    source_note: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def rank_is_within_grade_size(self) -> "PositionCalibrationSampleCreate":
        if self.grade_rank and self.grade_size and self.grade_rank > self.grade_size:
            raise ValueError("年级排名不能大于年级人数")
        if self.final_candidate_count and self.final_city_rank and self.final_city_rank > self.final_candidate_count:
            raise ValueError('区域排名不能大于区域人数')
        if self.mock_total_score is not None and self.mock_full_mark and self.mock_total_score > self.mock_full_mark:
            raise ValueError('模考总分不能超过满分')
        if self.final_total_score is not None and self.final_full_mark and self.final_total_score > self.final_full_mark:
            raise ValueError('中考总分不能超过满分')
        if not (self.mock_total_score is not None or self.grade_rank is not None or self.final_total_score is not None or self.final_city_rank is not None):
            raise ValueError("至少填写一项历史成绩或排名")
        return self


class PositionCalibrationSampleReview(BaseModel):
    decision: Literal["approved", "rejected"]
    note: str | None = Field(default=None, max_length=1000)


class PositionCalibrationSampleRead(PositionCalibrationSampleCreate):
    id: str
    status: CalibrationStatus
    review_note: str | None
    created_at: datetime
    reviewed_at: datetime | None

    model_config = {"from_attributes": True}
