"""Archive collection tasks while preserving run history."""
from alembic import op
import sqlalchemy as sa
revision='20261125_13'
down_revision='20261125_12'
branch_labels=None
depends_on=None

def upgrade():
    if 'archived' not in {c['name'] for c in sa.inspect(op.get_bind()).get_columns('collection_jobs')}:
        op.add_column('collection_jobs',sa.Column('archived',sa.Boolean(),nullable=False,server_default='0'))

def downgrade():
    with op.batch_alter_table('collection_jobs') as batch:batch.drop_column('archived')
