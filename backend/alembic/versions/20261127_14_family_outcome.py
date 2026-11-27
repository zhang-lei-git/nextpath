"""Store the source exam and scoring scale for voluntary exam outcomes."""
from alembic import op
import sqlalchemy as sa


revision = '20261127_14'
down_revision = '20261125_13'
branch_labels = None
depends_on = None


def upgrade():
    columns = {column['name'] for column in sa.inspect(op.get_bind()).get_columns('outcome_samples')}
    if 'exam_id' not in columns:
        op.add_column('outcome_samples', sa.Column('exam_id', sa.String(36), nullable=True))
    if 'final_full_mark' not in columns:
        op.add_column('outcome_samples', sa.Column('final_full_mark', sa.Float(), nullable=True))
    if 'review_note' not in columns:
        op.add_column('outcome_samples', sa.Column('review_note', sa.String(1000), nullable=True))


def downgrade():
    with op.batch_alter_table('outcome_samples') as batch:
        batch.drop_column('review_note')
        batch.drop_column('final_full_mark')
        batch.drop_column('exam_id')
