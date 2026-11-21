"""Capture verified school strata for sample fallback."""
from alembic import op
import sqlalchemy as sa
revision='20261122_11'
down_revision='20261122_10'
branch_labels=None
depends_on=None

def upgrade():
    if 'school_level' not in {c['name'] for c in sa.inspect(op.get_bind()).get_columns('position_calibration_samples')}:
        op.add_column('position_calibration_samples',sa.Column('school_level',sa.String(80),nullable=True))

def downgrade():
    with op.batch_alter_table('position_calibration_samples') as batch:batch.drop_column('school_level')
