"""Persist score submission identity and restartable analysis state."""
from alembic import op
import sqlalchemy as sa

revision = "20261115_09"
down_revision = "20261114_08"
branch_labels = None
depends_on = None

def upgrade():
    existing = {item["name"] for item in sa.inspect(op.get_bind()).get_columns("exams")}
    for column in (
        sa.Column("submission_key", sa.String(80), nullable=True),
        sa.Column("analysis_status", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("analysis_error", sa.String(500), nullable=True),
        sa.Column("analysis_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    ):
        if column.name not in existing:
            op.add_column("exams", column)
    indexes = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes("exams")}
    if "uq_exams_submission_key" not in indexes:
        op.create_index("uq_exams_submission_key", "exams", ["submission_key"], unique=True)
    op.execute("UPDATE exams SET updated_at=created_at WHERE updated_at IS NULL")

def downgrade():
    op.drop_index("uq_exams_submission_key", table_name="exams")
    with op.batch_alter_table("exams") as batch:
        for name in ("submission_key", "analysis_status", "analysis_error", "analysis_attempts", "revision", "updated_at"):
            batch.drop_column(name)
