"""Opt-in strict exams and their device restriction handles."""
from alembic import op
import sqlalchemy as sa

revision = '9a6c43e2b807'
down_revision = 'b01c46a31f27'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('presence_configs', sa.Column('strict_mode', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('attempt_presence', sa.Column('restriction_id', sa.String(36)))


def downgrade():
    op.drop_column('attempt_presence', 'restriction_id')
    op.drop_column('presence_configs', 'strict_mode')
