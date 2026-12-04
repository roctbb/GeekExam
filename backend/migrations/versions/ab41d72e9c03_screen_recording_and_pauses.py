"""Private screen recordings and teacher-controlled pauses."""
from alembic import op
import sqlalchemy as sa

revision = 'ab41d72e9c03'
down_revision = 'f2e59d3b7c64'
branch_labels = depends_on = None


def upgrade():
    op.add_column('tests', sa.Column('attempts_paused', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('presence_configs', sa.Column('record_screen', sa.Boolean(), nullable=False, server_default=sa.false()))
    for column in [sa.Column('manual_paused', sa.Boolean(), nullable=False, server_default=sa.false()),
                   sa.Column('paused_at', sa.DateTime()), sa.Column('paused_seconds', sa.Float(), nullable=False, server_default='0'),
                   sa.Column('recording_required', sa.Boolean(), nullable=False, server_default=sa.false()),
                   sa.Column('screen_session_id', sa.String(36))]:
        op.add_column('attempts', column)
    op.create_table('screen_sessions',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('test_id', sa.Integer(), sa.ForeignKey('tests.id', ondelete='SET NULL'), index=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('attempt_id', sa.Integer(), sa.ForeignKey('attempts.id', ondelete='SET NULL'), index=True),
        sa.Column('token_digest', sa.String(64), nullable=False), sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('last_frame_at', sa.DateTime()), sa.Column('stopped_at', sa.DateTime()),
        sa.Column('admission', sa.JSON()), sa.Column('candidate', sa.JSON()), sa.Column('proof_id', sa.String(36)),
        sa.Column('config_version', sa.Integer(), nullable=False))
    op.create_table('screen_frames', sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('session_id', sa.String(36), sa.ForeignKey('screen_sessions.id', ondelete='CASCADE'), nullable=False, index=True),
        sa.Column('received_at', sa.DateTime(), nullable=False), sa.Column('size', sa.Integer(), nullable=False),
        sa.Column('uploaded', sa.Boolean(), nullable=False, server_default=sa.false(), index=True))
    op.create_table('attempt_pause_actions', sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('attempt_id', sa.Integer(), sa.ForeignKey('attempts.id', ondelete='CASCADE'), nullable=False, index=True),
        sa.Column('teacher_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('scope', sa.String(12), nullable=False), sa.Column('paused', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False))


def downgrade():
    for table in ('attempt_pause_actions', 'screen_frames', 'screen_sessions'):
        op.drop_table(table)
    for column in ('screen_session_id', 'recording_required', 'paused_seconds', 'paused_at', 'manual_paused'):
        op.drop_column('attempts', column)
    op.drop_column('presence_configs', 'record_screen')
    op.drop_column('tests', 'attempts_paused')
