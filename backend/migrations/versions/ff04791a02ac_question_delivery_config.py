"""Small submission settings for preview, attempts and results."""
from alembic import op
import sqlalchemy as sa

revision = 'ff04791a02ac'
down_revision = 'eb66f2c1a741'
branch_labels = depends_on = None

KEYS = ('lang', 'allowed_languages', 'submission_modes', 'allowed_extensions',
        'entrypoint', 'max_files', 'max_file_bytes', 'max_total_bytes', 'score_step')


def upgrade():
    op.add_column('questions', sa.Column('delivery_config', sa.JSON(), nullable=True))
    connection = op.get_bind()
    questions = sa.table('questions', sa.column('id', sa.Integer), sa.column('check_config', sa.JSON),
                         sa.column('delivery_config', sa.JSON))
    # Stream rows so a collection of large test fixtures never has to fit in memory.
    query = sa.select(questions.c.id, questions.c.check_config).execution_options(yield_per=1)
    for question_id, raw in connection.execute(query):
        cfg = raw if isinstance(raw, dict) else {}
        connection.execute(questions.update().where(questions.c.id == question_id)
                           .values(delivery_config={k: cfg[k] for k in KEYS if k in cfg}))


def downgrade():
    op.drop_column('questions', 'delivery_config')
