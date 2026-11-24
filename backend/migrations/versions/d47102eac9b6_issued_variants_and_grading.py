"""Keep issued variants, answer write versions and durable local check requests."""
from alembic import op
import sqlalchemy as sa

revision = 'd47102eac9b6'
down_revision = '9a6c43e2b807'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('variants', sa.Column('archived', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('variants', sa.Column('revision', sa.Integer(), nullable=False, server_default='1'))
    op.add_column('answers', sa.Column('value_revision', sa.Integer(), nullable=False, server_default='0'))
    op.add_column('answers', sa.Column('versioned_writes', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('answers', sa.Column('check_request_id', sa.String(36)))
    op.add_column('execution_task_files', sa.Column('created_at', sa.DateTime()))
    op.create_table('grade_actions',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('answer_id', sa.Integer(), sa.ForeignKey('answers.id', ondelete='CASCADE'), index=True, nullable=False),
        sa.Column('teacher_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('action', sa.String(16), nullable=False),
        sa.Column('previous_points', sa.Float(precision=53)),
        sa.Column('points', sa.Float(precision=53)),
        sa.Column('created_at', sa.DateTime(), nullable=False))


def downgrade():
    op.drop_table('grade_actions')
    op.drop_column('execution_task_files', 'created_at')
    op.drop_column('answers', 'check_request_id')
    op.drop_column('answers', 'versioned_writes')
    op.drop_column('answers', 'value_revision')
    op.drop_column('variants', 'revision')
    op.drop_column('variants', 'archived')
