"""Mark applications that explicitly support report generation."""
from alembic import op
import sqlalchemy as sa

revision = '018'
down_revision = '017'


def upgrade():
    with op.batch_alter_table('micro_apps') as batch:
        batch.add_column(sa.Column('report_enabled', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.execute("UPDATE micro_apps SET report_enabled = 1 WHERE app_id = 'report-center-demo'")


def downgrade():
    with op.batch_alter_table('micro_apps') as batch:
        batch.drop_column('report_enabled')
