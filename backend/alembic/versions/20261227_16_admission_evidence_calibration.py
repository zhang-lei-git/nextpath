"""Create two-layer admission evidence and calibrated fact tables (P1-1)."""

from alembic import op
import sqlalchemy as sa


revision = "20261227_16"
down_revision = "20261226_15"
branch_labels = None
depends_on = None


def _ensure_index(table_name: str, index_name: str, columns: list[str]) -> None:
    inspector = sa.inspect(op.get_bind())
    existing_indexes = {idx["name"] for idx in inspector.get_indexes(table_name)}
    if index_name not in existing_indexes:
        op.create_index(index_name, table_name, columns)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "raw_admission_evidence" not in existing_tables:
        op.create_table(
            "raw_admission_evidence",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("capture_time", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("publish_time", sa.DateTime(timezone=True), nullable=True),
            sa.Column("source_platform", sa.String(64), nullable=False),
            sa.Column("source_url", sa.String(1024), nullable=True),
            sa.Column("source_post_id", sa.String(128), nullable=True),
            sa.Column("author_id_hash", sa.String(128), nullable=True),
            sa.Column("author_type", sa.String(32), nullable=False, server_default="unknown"),
            sa.Column("source_tier", sa.String(8), nullable=False, server_default="L3"),
            sa.Column("effective_tier", sa.String(8), nullable=True),
            sa.Column("has_primary_artifact", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("is_ai_summary_without_source", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("source_id", sa.String(36), sa.ForeignKey("data_sources.id"), nullable=True),
            sa.Column("evidence_id", sa.String(36), sa.ForeignKey("data_evidence.id"), nullable=True),
            sa.Column("city", sa.String(64), nullable=False, server_default="西安"),
            sa.Column("admission_unit", sa.String(64), nullable=False),
            sa.Column("district", sa.String(64), nullable=True),
            sa.Column("plan_district", sa.String(64), nullable=True),
            sa.Column("school_id", sa.String(64), nullable=True),
            sa.Column("school_name", sa.String(160), nullable=False),
            sa.Column("school_code", sa.String(64), nullable=True),
            sa.Column("campus", sa.String(80), nullable=True),
            sa.Column("reference_year", sa.Integer(), nullable=False),
            sa.Column("batch", sa.String(64), nullable=False, server_default="第二批次"),
            sa.Column("admission_type", sa.String(32), nullable=False, server_default="未知"),
            sa.Column("metric_type", sa.String(40), nullable=False),
            sa.Column("raw_value", sa.String(256), nullable=True),
            sa.Column("numeric_min", sa.Float(), nullable=True),
            sa.Column("numeric_max", sa.Float(), nullable=True),
            sa.Column("score_full_mark", sa.Float(), nullable=True),
            sa.Column("score_basis", sa.String(24), nullable=False, server_default="unknown"),
            sa.Column("reported_rank", sa.Integer(), nullable=True),
            sa.Column("normalized_rank", sa.Integer(), nullable=True),
            sa.Column("normalized_percentile", sa.Float(), nullable=True),
            sa.Column("conditions_json", sa.JSON(), nullable=False),
            sa.Column("content_fingerprint", sa.String(128), nullable=True),
            sa.Column("origin_cluster_key", sa.String(128), nullable=True),
            sa.Column("marketing_risk_score", sa.Float(), nullable=False, server_default="0"),
            sa.Column("stale_repost_flag", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("validation_flags_json", sa.JSON(), nullable=False),
            sa.Column("raw_payload_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )

    for col in (
        "capture_time",
        "publish_time",
        "source_platform",
        "source_post_id",
        "author_id_hash",
        "author_type",
        "source_tier",
        "effective_tier",
        "is_ai_summary_without_source",
        "source_id",
        "evidence_id",
        "city",
        "admission_unit",
        "district",
        "plan_district",
        "school_id",
        "school_name",
        "school_code",
        "campus",
        "reference_year",
        "batch",
        "admission_type",
        "metric_type",
        "content_fingerprint",
        "origin_cluster_key",
        "stale_repost_flag",
        "created_at",
    ):
        _ensure_index("raw_admission_evidence", f"ix_raw_admission_evidence_{col}", [col])

    _ensure_index(
        "raw_admission_evidence",
        "ix_raw_admission_evidence_scope",
        ["admission_unit", "school_code", "campus", "reference_year", "batch", "admission_type", "metric_type"],
    )
    _ensure_index(
        "raw_admission_evidence",
        "ix_raw_admission_evidence_platform_post",
        ["source_platform", "source_post_id"],
    )

    if "calibrated_admission_fact" not in existing_tables:
        op.create_table(
            "calibrated_admission_fact",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("fact_version", sa.String(48), nullable=False, server_default="v1"),
            sa.Column("engine_version", sa.String(48), nullable=False, server_default="evidence_calibration_v1"),
            sa.Column("calibrated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("effective_status", sa.String(24), nullable=False, server_default="active"),
            sa.Column("city", sa.String(64), nullable=False, server_default="西安"),
            sa.Column("admission_unit", sa.String(64), nullable=False),
            sa.Column("district", sa.String(64), nullable=True),
            sa.Column("plan_district", sa.String(64), nullable=True),
            sa.Column("school_id", sa.String(64), nullable=True),
            sa.Column("school_name", sa.String(160), nullable=False),
            sa.Column("school_code", sa.String(64), nullable=False, server_default=""),
            sa.Column("campus", sa.String(80), nullable=False, server_default=""),
            sa.Column("reference_year", sa.Integer(), nullable=False),
            sa.Column("batch", sa.String(64), nullable=False, server_default="第二批次"),
            sa.Column("admission_type", sa.String(32), nullable=False, server_default="统招"),
            sa.Column("metric_type", sa.String(40), nullable=False),
            sa.Column("point_estimate", sa.Float(), nullable=True),
            sa.Column("interval_low", sa.Float(), nullable=True),
            sa.Column("interval_high", sa.Float(), nullable=True),
            sa.Column("rank_interval_low", sa.Integer(), nullable=True),
            sa.Column("rank_interval_high", sa.Integer(), nullable=True),
            sa.Column("percentile_low", sa.Float(), nullable=True),
            sa.Column("percentile_high", sa.Float(), nullable=True),
            sa.Column("score_full_mark", sa.Float(), nullable=True),
            sa.Column("applicability_conditions_json", sa.JSON(), nullable=False),
            sa.Column("highest_evidence_tier", sa.String(8), nullable=False, server_default="L4"),
            sa.Column("raw_post_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("effective_independent_samples", sa.Float(), nullable=False, server_default="0"),
            sa.Column("independent_platform_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("independent_cluster_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("dispersion_metric", sa.Float(), nullable=True),
            sa.Column("confidence_grade", sa.String(24), nullable=False, server_default="D_low_lead"),
            sa.Column("confidence_score", sa.Float(), nullable=False, server_default="0"),
            sa.Column("can_enter_prediction_model", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("can_serve_as_safety_anchor", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("conflict_status", sa.String(32), nullable=False, server_default="insufficient"),
            sa.Column("cross_validation_checks_json", sa.JSON(), nullable=False),
            sa.Column("conflict_resolution_note", sa.Text(), nullable=True),
            sa.Column("supporting_evidence_ids_json", sa.JSON(), nullable=False),
            sa.Column("outlier_evidence_ids_json", sa.JSON(), nullable=False),
            sa.Column("step_audit_log_json", sa.JSON(), nullable=False),
            sa.Column("published_fact_id", sa.String(36), sa.ForeignKey("data_facts.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint(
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
        )

    for col in (
        "fact_version",
        "engine_version",
        "calibrated_at",
        "effective_status",
        "city",
        "admission_unit",
        "district",
        "plan_district",
        "school_id",
        "school_name",
        "school_code",
        "campus",
        "reference_year",
        "batch",
        "admission_type",
        "metric_type",
        "confidence_grade",
        "can_enter_prediction_model",
        "can_serve_as_safety_anchor",
        "conflict_status",
        "published_fact_id",
    ):
        _ensure_index("calibrated_admission_fact", f"ix_calibrated_admission_fact_{col}", [col])

    _ensure_index(
        "calibrated_admission_fact",
        "ix_calibrated_fact_scope",
        ["admission_unit", "school_code", "campus", "reference_year", "batch", "admission_type", "metric_type"],
    )
    _ensure_index(
        "calibrated_admission_fact",
        "ix_calibrated_fact_status_grade",
        ["effective_status", "confidence_grade"],
    )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing_tables = set(inspector.get_table_names())

    if "calibrated_admission_fact" in existing_tables:
        op.drop_table("calibrated_admission_fact")
    if "raw_admission_evidence" in existing_tables:
        op.drop_table("raw_admission_evidence")
