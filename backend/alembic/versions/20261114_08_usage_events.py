"""Track paid provider usage for first stage cost accounting."""
from alembic import op
import sqlalchemy as sa

revision = "20261114_08"
down_revision = "20261025_07"
branch_labels = None
depends_on = None

def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "usage_events" not in inspector.get_table_names():
        op.create_table("usage_events",
            sa.Column("id", sa.String(36), primary_key=True), sa.Column("owner_id", sa.String(64)),
            sa.Column("operation", sa.String(64), nullable=False), sa.Column("provider", sa.String(64), nullable=False),
            sa.Column("request_id", sa.String(128)), sa.Column("input_units", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("output_units", sa.Integer(), nullable=False, server_default="0"), sa.Column("unit_type", sa.String(32), nullable=False, server_default="unit"),
            sa.Column("estimated_cost", sa.Float(), nullable=False, server_default="0"), sa.Column("price_version", sa.String(64)),
            sa.Column("status", sa.String(24), nullable=False, server_default="succeeded"), sa.Column("metadata_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
        for field in ("owner_id", "operation", "provider", "request_id", "status", "created_at"):
            op.create_index(f"ix_usage_events_{field}", "usage_events", [field])

def downgrade() -> None:
    op.drop_table("usage_events")
