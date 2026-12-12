"""Optional instructions shown before the test questions."""
from alembic import op
import sqlalchemy as sa

revision = 'c7a9140e2b65'
down_revision = 'ab41d72e9c03'
branch_labels = depends_on = None


def upgrade():
    op.add_column('tests', sa.Column('instructions', sa.Text(), nullable=True))


def downgrade():
    op.drop_column('tests', 'instructions')
