"""Preserve original snapshots and mark independent VP9 fragments by duration."""
from alembic import op
import sqlalchemy as sa

revision = 'eb66f2c1a741'
down_revision = 'da59a3e04b12'
branch_labels = depends_on = None


def upgrade():
    op.add_column('screen_frames', sa.Column('video_ms', sa.Integer(), nullable=True))


def downgrade():
    if op.get_bind().scalar(sa.text('SELECT 1 FROM screen_frames WHERE video_ms IS NOT NULL LIMIT 1')):
        raise RuntimeError('Export or expire saved WebM recordings before removing video metadata.')
    op.drop_column('screen_frames', 'video_ms')
