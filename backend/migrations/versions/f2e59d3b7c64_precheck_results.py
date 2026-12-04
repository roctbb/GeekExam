"""Keep the latest and best precheck, and the result credited at submission."""
from alembic import op
import sqlalchemy as sa

revision = 'f2e59d3b7c64'
down_revision = 'f1d48c2a6b53'
branch_labels = None
depends_on = None


def upgrade():
    for name in ('precheck_last', 'precheck_best', 'credited_check'):
        op.add_column('answers', sa.Column(name, sa.JSON(), nullable=True))


def downgrade():
    for name in ('credited_check', 'precheck_best', 'precheck_last'):
        op.drop_column('answers', name)
