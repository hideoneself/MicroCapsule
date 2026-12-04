"""Persist the agent-derived internal runtime address without changing old apps."""

from alembic import op
import sqlalchemy as sa

revision = '009'
down_revision = '008'


def upgrade():
    op.add_column('micro_apps', sa.Column('runtime_host', sa.String(253),
                                        nullable=False, server_default=''))


def downgrade():
    op.drop_column('micro_apps', 'runtime_host')
