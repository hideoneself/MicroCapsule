"""Store the last successful login independently of session retention."""

from alembic import op
import sqlalchemy as sa

revision = "014"
down_revision = "013"


def upgrade():
    op.add_column("users", sa.Column("last_login_at", sa.DateTime(), nullable=True))
    op.execute(sa.text(
        "UPDATE users SET last_login_at = ("
        "SELECT MAX(auth_sessions.created_at) FROM auth_sessions "
        "WHERE auth_sessions.user_id = users.id)"
    ))


def downgrade():
    op.drop_column("users", "last_login_at")
