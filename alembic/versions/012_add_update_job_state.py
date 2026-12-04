"""Add durable root-updater job state."""

from alembic import op
import sqlalchemy as sa


revision = "012"
down_revision = "011"


def upgrade():
    op.add_column("platform_upgrades", sa.Column("task_id", sa.String(64), nullable=True))
    op.add_column(
        "platform_upgrades",
        sa.Column("phase", sa.String(32), nullable=False, server_default="legacy"),
    )
    op.add_column(
        "platform_upgrades",
        sa.Column("safe_message", sa.String(256), nullable=False, server_default=""),
    )
    op.add_column("platform_upgrades", sa.Column("started_at", sa.DateTime(), nullable=True))
    op.add_column("platform_upgrades", sa.Column("finished_at", sa.DateTime(), nullable=True))
    op.create_index("ix_platform_upgrades_task_id", "platform_upgrades", ["task_id"], unique=True)


def downgrade():
    op.drop_index("ix_platform_upgrades_task_id", table_name="platform_upgrades")
    op.drop_column("platform_upgrades", "finished_at")
    op.drop_column("platform_upgrades", "started_at")
    op.drop_column("platform_upgrades", "safe_message")
    op.drop_column("platform_upgrades", "phase")
    op.drop_column("platform_upgrades", "task_id")
