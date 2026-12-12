"""Record whether a microapplication offers a browser interface."""
from alembic import op
import sqlalchemy as sa

revision = '017'
down_revision = '016'


def upgrade():
    with op.batch_alter_table('micro_apps') as batch:
        batch.add_column(sa.Column('web_ui', sa.Boolean(), nullable=False, server_default=sa.true()))
    op.execute("UPDATE micro_apps SET web_ui = 0 WHERE execution_mode = 'task'")


def downgrade():
    with op.batch_alter_table('micro_apps') as batch:
        batch.drop_column('web_ui')
