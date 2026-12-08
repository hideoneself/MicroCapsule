"""Durable scheduled run history, resource samples and alert acknowledgement."""
from alembic import op
import sqlalchemy as sa

revision = "015"
down_revision = "014"


def upgrade():
    op.create_table(
        "scheduled_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("scheduled_tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("detail", sa.String(64), nullable=False),
    )
    op.create_index("ix_scheduled_runs_task_id", "scheduled_runs", ["task_id"])
    op.create_index("ix_scheduled_runs_started_at", "scheduled_runs", ["started_at"])
    op.create_table(
        "performance_samples",
        sa.Column("sampled_at", sa.DateTime(), primary_key=True),
        sa.Column("cpu_percent", sa.Float(), nullable=True),
        sa.Column("memory_percent", sa.Float(), nullable=True),
    )
    op.create_table(
        "health_acknowledgements",
        sa.Column("alert_id", sa.Integer(), sa.ForeignKey("app_logs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("acknowledged_at", sa.DateTime(), nullable=False),
    )


def downgrade():
    op.drop_table("health_acknowledgements")
    op.drop_table("performance_samples")
    op.drop_table("scheduled_runs")
