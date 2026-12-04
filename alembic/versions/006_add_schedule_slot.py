"""Persist UTC schedule claims separately from legacy local timestamps."""
from alembic import op
import sqlalchemy as sa

revision = "006"
down_revision = "005"


def upgrade():
    op.add_column("scheduled_tasks", sa.Column("last_scheduled_at", sa.DateTime(), nullable=True))


def downgrade():
    op.drop_column("scheduled_tasks", "last_scheduled_at")
