"""Add delegated micro-application management grants."""
from alembic import op
import sqlalchemy as sa

revision = "008"
down_revision = "007"


def upgrade():
    op.add_column(
        'app_access_grants',
        sa.Column('can_manage', sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade():
    op.drop_column('app_access_grants', 'can_manage')
