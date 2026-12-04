"""
迁移 003: 新增 micro_apps.max_cpu_time_s 列

CPU 时间预算（秒），由沙箱 RLIMIT_CPU 强制执行。
"""
revision = "003"
down_revision = "002"

from alembic import op
import sqlalchemy as sa


def upgrade():
    op.add_column(
        "micro_apps",
        sa.Column(
            "max_cpu_time_s",
            sa.Integer(),
            nullable=False,
            server_default="300",
        ),
    )


def downgrade():
    op.drop_column("micro_apps", "max_cpu_time_s")
