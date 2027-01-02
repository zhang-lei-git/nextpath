"""Add student_profiles.preferred_zones_json (P5-3)."""

from alembic import op
import sqlalchemy as sa


revision = "20270102_18"
down_revision = "20270101_17"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    if "student_profiles" not in existing_tables:
        return
    cols = {col["name"] for col in inspector.get_columns("student_profiles")}
    if "preferred_zones_json" not in cols:
        op.add_column(
            "student_profiles",
            sa.Column("preferred_zones_json", sa.Text(), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    if "student_profiles" not in existing_tables:
        return
    cols = {col["name"] for col in inspector.get_columns("student_profiles")}
    if "preferred_zones_json" in cols:
        with op.batch_alter_table("student_profiles") as batch_op:
            batch_op.drop_column("preferred_zones_json")
