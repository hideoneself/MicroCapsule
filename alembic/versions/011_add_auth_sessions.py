"""Add persistent authentication sessions and login protection state."""

from alembic import op
import sqlalchemy as sa


revision = "011"
down_revision = "010"


def upgrade():
    op.create_table(
        "auth_sessions",
        sa.Column("session_id", sa.String(64), primary_key=True),
        sa.Column(
            "user_id", sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "last_seen_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_reason", sa.String(64), nullable=True),
        sa.Column(
            "revoked_by_user_id", sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
        ),
        sa.Column("client_ip", sa.String(64), nullable=False, server_default=""),
        sa.Column("user_agent", sa.String(512), nullable=False, server_default=""),
        sa.Column("device_label", sa.String(128), nullable=False, server_default=""),
        sa.Column("password_version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_index(
        "ix_auth_sessions_session_id", "auth_sessions", ["session_id"], unique=True
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])
    op.create_index("ix_auth_sessions_expires_at", "auth_sessions", ["expires_at"])

    op.create_table(
        "account_login_security",
        sa.Column("username_key", sa.String(64), primary_key=True),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("first_failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_account_login_security_locked_until",
        "account_login_security", ["locked_until"],
    )

    op.create_table(
        "ip_login_windows",
        sa.Column("client_ip", sa.String(64), primary_key=True),
        sa.Column(
            "window_started_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "last_attempt_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_ip_login_windows_window_started_at",
        "ip_login_windows", ["window_started_at"],
    )
    op.create_index(
        "ix_ip_login_windows_last_attempt_at",
        "ip_login_windows", ["last_attempt_at"],
    )


def downgrade():
    op.drop_index("ix_ip_login_windows_last_attempt_at", table_name="ip_login_windows")
    op.drop_index("ix_ip_login_windows_window_started_at", table_name="ip_login_windows")
    op.drop_table("ip_login_windows")
    op.drop_index(
        "ix_account_login_security_locked_until", table_name="account_login_security"
    )
    op.drop_table("account_login_security")
    op.drop_index("ix_auth_sessions_expires_at", table_name="auth_sessions")
    op.drop_index("ix_auth_sessions_user_id", table_name="auth_sessions")
    op.drop_index("ix_auth_sessions_session_id", table_name="auth_sessions")
    op.drop_table("auth_sessions")
