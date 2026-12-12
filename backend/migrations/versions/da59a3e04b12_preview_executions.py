"""Teacher preview runs and files without student attempts."""
from alembic import op
import sqlalchemy as sa

revision = 'da59a3e04b12'
down_revision = 'c7a9140e2b65'
branch_labels = depends_on = None


def upgrade():
    for table, constraint in [('execution_runs', 'ck_execution_run_owner'), ('execution_uploads', 'ck_execution_upload_owner')]:
        with op.batch_alter_table(table) as batch:
            batch.alter_column('answer_id', existing_type=sa.Integer(), nullable=True)
            batch.add_column(sa.Column('preview_user_id', sa.Integer(), nullable=True))
            batch.create_foreign_key('fk_' + table + '_preview_user', 'users', ['preview_user_id'], ['id'], ondelete='CASCADE')
            batch.create_index('ix_' + table + '_preview_user_id', ['preview_user_id'])
            batch.create_check_constraint(constraint, '(answer_id IS NULL) != (preview_user_id IS NULL)')


def downgrade():
    for table, constraint in [('execution_runs', 'ck_execution_run_owner'), ('execution_uploads', 'ck_execution_upload_owner')]:
        op.execute(sa.text('DELETE FROM ' + table + ' WHERE preview_user_id IS NOT NULL'))
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(constraint, type_='check')
            batch.drop_index('ix_' + table + '_preview_user_id')
            batch.drop_constraint('fk_' + table + '_preview_user', type_='foreignkey')
            batch.drop_column('preview_user_id')
            batch.alter_column('answer_id', existing_type=sa.Integer(), nullable=False)
