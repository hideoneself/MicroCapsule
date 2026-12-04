"""Persist application recovery intent across a graceful platform shutdown."""
from alembic import op
import sqlalchemy as sa

revision = "005"
down_revision = "004"


def upgrade():
    op.add_column("micro_apps", sa.Column(
        "resume_on_start", sa.Integer(), nullable=False, server_default="0"
    ))


def downgrade():
    op.drop_column("micro_apps", "resume_on_start")
