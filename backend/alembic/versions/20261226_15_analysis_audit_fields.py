"""Add analysis cycle retry tracking and execution audit timestamps on exams."""
from alembic import op
import sqlalchemy as sa


revision = "20261226_15"
down_revision = "20261127_14"
branch_labels = None
depends_on = None


def upgrade():
    existing = {item["name"] for item in sa.inspect(op.get_bind()).get_columns("exams")}
    for column in (
        sa.Column("analysis_cycle_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("analysis_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("analysis_finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("analysis_duration_ms", sa.Integer(), nullable=True),
    ):
        if column.name not in existing:
            op.add_column("exams", column)
    op.execute(
        "UPDATE exams SET analysis_cycle_attempts = analysis_attempts "
        "WHERE analysis_status IN ('failed', 'running') AND analysis_cycle_attempts = 0"
    )


def downgrade():
    with op.batch_alter_table("exams") as batch:
        for name in (
            "analysis_duration_ms",
            "analysis_finished_at",
            "analysis_started_at",
            "analysis_cycle_attempts",
        ):
            batch.drop_column(name)
