"""Persist platform runtime and security audit logs."""

from alembic import op
import sqlalchemy as sa

revision = "019"
down_revision = "018"


def upgrade():
    op.create_table(
        "platform_logs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("level", sa.String(length=16), nullable=False),
        sa.Column("logger_name", sa.String(length=128), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("source_file", sa.String(length=255), nullable=True),
        sa.Column("source_line", sa.Integer(), nullable=True),
        sa.UniqueConstraint("source_file", "source_line", name="uq_platform_logs_file_line"),
    )
    op.create_index("ix_platform_logs_kind_time", "platform_logs", ["kind", "created_at", "id"])


def downgrade():
    op.drop_index("ix_platform_logs_kind_time", table_name="platform_logs")
    op.drop_table("platform_logs")
