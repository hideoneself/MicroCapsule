"""
迁移 001: 新增上传记录表与平台升级包表

对应 Feature:
- AppUploadRecord      → app_upload_records      (上传记录)
- PlatformUpgrade      → platform_upgrades       (平台升级包)

兼容性: 使用 IF NOT EXISTS 语义，可在新装和已运行的数据库上重复执行。
"""
revision = "001"
down_revision = None

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


def upgrade():
    conn = op.get_bind()
    inspector = inspect(conn)
    existing = inspector.get_table_names()

    # ---- app_upload_records ----
    if "app_upload_records" not in existing:
        op.create_table(
            "app_upload_records",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("app_id", sa.String(128), nullable=False, index=True),
            sa.Column("version", sa.String(32), nullable=False, server_default="1.0.0"),
            sa.Column("file_name", sa.String(256), nullable=False),
            sa.Column("file_size", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("uploaded_by", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(32), nullable=False, server_default="success"),
            sa.Column("scan_findings", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            mysql_charset="utf8mb4",
        )
    else:
        # 表已存在时，确保新增列补齐
        columns = {c["name"] for c in inspector.get_columns("app_upload_records")}
        _add_if_missing(conn, "app_upload_records", columns,
                        "scan_findings", sa.Text(), "[]")

    # ---- platform_upgrades ----
    if "platform_upgrades" not in existing:
        op.create_table(
            "platform_upgrades",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("version", sa.String(32), nullable=False, index=True),
            sa.Column("file_name", sa.String(256), nullable=False),
            sa.Column("file_size", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("description", sa.String(256), nullable=False, server_default=""),
            sa.Column("uploaded_by", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            mysql_charset="utf8mb4",
        )


def downgrade():
    op.drop_table("platform_upgrades")
    op.drop_table("app_upload_records")


def _add_if_missing(conn, table, existing_cols, col_name, col_type, default):
    """安全补列（SQLite 友好）"""
    if col_name not in existing_cols:
        with conn.begin() as trans:
            trans.execute(
                sa.text(
                    f"ALTER TABLE {table} ADD COLUMN {col_name} {col_type.type} "
                    f"DEFAULT '{default}'"
                )
            )
