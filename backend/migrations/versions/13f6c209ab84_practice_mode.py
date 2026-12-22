"""Keep the test's practice setting fixed for each issued attempt."""
from alembic import op
import sqlalchemy as sa

revision = '13f6c209ab84'
down_revision = 'ff04791a02ac'
branch_labels = depends_on = None


def upgrade():
    for table in ('tests', 'attempts'):
        op.add_column(table, sa.Column('practice_mode', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    for table in ('attempts', 'tests'):
        op.drop_column(table, 'practice_mode')
