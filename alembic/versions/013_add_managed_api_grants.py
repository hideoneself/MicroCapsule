"""Add explicit per-user, per-operation interface grants."""

from alembic import op
import sqlalchemy as sa

revision = "013"
down_revision = "012"


def upgrade():
    op.create_table(
        "managed_api_grants",
        sa.Column("micro_app_id", sa.Integer(), sa.ForeignKey("micro_apps.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("operation", sa.String(64), primary_key=True),
        sa.Column("scope_json", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
    )

    op.create_table(
        "managed_api_audit",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("target_user_id", sa.Integer(), nullable=True),
        sa.Column("app_id", sa.String(64), nullable=False),
        sa.Column("operation", sa.String(64), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("result", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_managed_api_audit_created_at", "managed_api_audit", ["created_at"])


def downgrade():
    op.drop_table("managed_api_audit")
    op.drop_table("managed_api_grants")
