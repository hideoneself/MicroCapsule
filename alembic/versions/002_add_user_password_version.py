"""
迁移 002: 新增 users.password_version 列

用于 JWT 吊销：修改/重置密码时版本号递增，旧令牌立即失效。
"""
revision = "002"
down_revision = "001"

from alembic import op
import sqlalchemy as sa


def upgrade():
    op.add_column(
        "users",
        sa.Column(
            "password_version",
            sa.Integer(),
            nullable=False,
            server_default="1",
        ),
    )


def downgrade():
    op.drop_column("users", "password_version")
