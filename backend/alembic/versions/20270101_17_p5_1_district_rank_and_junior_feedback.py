"""Add exams.district_rank and junior_calibration_feedback table (P5-1)."""

from alembic import op
import sqlalchemy as sa


revision = "20270101_17"
down_revision = "20261227_16"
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

    if "exams" in existing_tables:
        exam_cols = {col["name"] for col in inspector.get_columns("exams")}
        if "district_rank" not in exam_cols:
            op.add_column("exams", sa.Column("district_rank", sa.Integer(), nullable=True))

    if "junior_calibration_feedback" not in existing_tables:
        op.create_table(
            "junior_calibration_feedback",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("author_hash", sa.String(128), nullable=False),
            sa.Column("exam_id", sa.String(36), nullable=False),
            sa.Column("junior_school", sa.String(128), nullable=True),
            sa.Column("school_tier", sa.String(16), nullable=True),
            sa.Column("class_type", sa.String(24), nullable=True),
            sa.Column("class_rank", sa.Integer(), nullable=True),
            sa.Column("grade_rank", sa.Integer(), nullable=True),
            sa.Column("grade_size", sa.Integer(), nullable=True),
            sa.Column("verdict", sa.String(32), nullable=False),
            sa.Column("note_redacted", sa.String(300), nullable=True),
            sa.Column("submission_timestamps_json", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint(
                "author_hash",
                "exam_id",
                name="uq_junior_calibration_feedback_author_exam",
            ),
        )

    for col in ("author_hash", "exam_id", "junior_school", "school_tier", "verdict"):
        _ensure_index(
            "junior_calibration_feedback",
            f"ix_junior_calibration_feedback_{col}",
            [col],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "junior_calibration_feedback" in existing_tables:
        op.drop_table("junior_calibration_feedback")

    if "exams" in existing_tables:
        exam_cols = {col["name"] for col in inspector.get_columns("exams")}
        if "district_rank" in exam_cols:
            with op.batch_alter_table("exams") as batch_op:
                batch_op.drop_column("district_rank")
