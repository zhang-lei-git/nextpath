"""Freeze calibration samples independently of algorithm versions."""
from alembic import op
import sqlalchemy as sa
from app.domain.models import CalibrationDataset
revision='20261122_10'
down_revision='20261115_09'
branch_labels=None
depends_on=None

def upgrade():
    CalibrationDataset.__table__.create(op.get_bind(),checkfirst=True)
    existing={c['name'] for c in sa.inspect(op.get_bind()).get_columns('position_calibration_samples')}
    for column in (sa.Column('final_full_mark',sa.Float(),nullable=True),sa.Column('anonymous_group',sa.String(80),nullable=True)):
        if column.name not in existing:op.add_column('position_calibration_samples',column)

def downgrade():
    op.drop_table('calibration_datasets')
    with op.batch_alter_table('position_calibration_samples') as batch:
        batch.drop_column('final_full_mark');batch.drop_column('anonymous_group')
