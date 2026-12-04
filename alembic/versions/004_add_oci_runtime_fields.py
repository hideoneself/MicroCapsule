"""
迁移 004: 新增 micro_apps OCI 运行时持久化列。

默认值保留既有 Python 微应用的行为，并使现有数据库行可直接迁移。
"""
revision = "004"
down_revision = "003"

from alembic import op
import sqlalchemy as sa


def upgrade():
    op.add_column(
        "micro_apps",
        sa.Column("runtime_type", sa.String(length=16), nullable=False, server_default="python"),
    )
    op.add_column(
        "micro_apps",
        sa.Column("image_ref", sa.String(length=512), nullable=False, server_default=""),
    )
    op.add_column(
        "micro_apps",
        sa.Column("container_id", sa.String(length=128), nullable=False, server_default=""),
    )
    op.add_column(
        "micro_apps",
        sa.Column("container_port", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "micro_apps",
        sa.Column("max_cpu", sa.Float(), nullable=False, server_default="1.0"),
    )


def downgrade():
    op.drop_column("micro_apps", "max_cpu")
    op.drop_column("micro_apps", "container_port")
    op.drop_column("micro_apps", "container_id")
    op.drop_column("micro_apps", "image_ref")
    op.drop_column("micro_apps", "runtime_type")
