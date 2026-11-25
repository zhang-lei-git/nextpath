"""Allow score-only calibration samples without invented ranks."""
from alembic import op
import sqlalchemy as sa

revision = '20261125_12'
down_revision = '20261122_11'
branch_labels = None
depends_on = None


def upgrade():
    columns = {c['name']: c for c in sa.inspect(op.get_bind()).get_columns('position_calibration_samples')}
    required = [name for name in ('grade_rank','grade_size','final_city_rank') if not columns[name]['nullable']]
    if required:
        with op.batch_alter_table('position_calibration_samples') as batch:
            for name in required:
                batch.alter_column(name, existing_type=sa.Integer(), nullable=True)


def downgrade():
    connection = op.get_bind()
    if connection.execute(sa.text('SELECT count(*) FROM position_calibration_samples WHERE grade_rank IS NULL OR grade_size IS NULL OR final_city_rank IS NULL')).scalar():
        raise RuntimeError('Score-only samples must be preserved; cannot downgrade the schema while they exist.')
    with op.batch_alter_table('position_calibration_samples') as batch:
        for name in ('grade_rank','grade_size','final_city_rank'):
            batch.alter_column(name, existing_type=sa.Integer(), nullable=False)
