"""Persist diagnostic reports independently of final AI results."""
from alembic import op
import sqlalchemy as sa

revision = 'f1d48c2a6b53'
down_revision = 'd47102eac9b6'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('execution_runs', sa.Column('test_report', sa.JSON(), nullable=True))
    op.add_column('execution_runs', sa.Column('test_report_hash', sa.String(64), nullable=True))


def downgrade():
    op.drop_column('execution_runs', 'test_report_hash')
    op.drop_column('execution_runs', 'test_report')
