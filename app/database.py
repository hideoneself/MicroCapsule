"""
数据库引擎与会话管理 + 时间工具函数

使用 SQLAlchemy 2.0 ORM，通过 config.ini 中的 connection 字符串切换底层数据库。
"""
import datetime
import logging

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import settings

logger = logging.getLogger("microcapsule.database")


# ---- 时区工具函数 ----

# 固定 UTC+8 偏移 (Asia/Shanghai, CST)
CST = datetime.timezone(datetime.timedelta(hours=8))


def utcnow() -> datetime.datetime:
    """返回带时区信息的当前 UTC 时间"""
    return datetime.datetime.now(datetime.timezone.utc)


def to_cst(dt: datetime.datetime | None) -> datetime.datetime | None:
    """将 UTC 时间转换为 CST (UTC+8)"""
    if dt is None:
        return None
    if dt.tzinfo is None:
        # 无时区信息，视为 UTC
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(CST)


# ---- ORM 基础 ----

class Base(DeclarativeBase):
    """所有模型的基础类"""
    pass


engine = create_engine(
    settings.database_connection,
    echo=False,
    pool_pre_ping=True,
    connect_args={"check_same_thread": False}
    if settings.database_connection.startswith("sqlite")
    else {},
)


@event.listens_for(engine, "connect")
def _set_sqlite_pragma(dbapi_connection, connection_record):
    if engine.dialect.name == "postgresql":
        if dbapi_connection.info.server_version // 10000 != 19:
            raise RuntimeError("PostgreSQL 19 required")
        with dbapi_connection.cursor() as cursor:
            cursor.execute("SET TIME ZONE 'UTC'")
        dbapi_connection.commit()
    if settings.database_connection.startswith("sqlite"):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db():
    """FastAPI 依赖注入：获取数据库会话"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()



def _auto_migrate_columns():
    """自动补加模型新增的列，避免 column not found 错误。仅对 SQLite 有效。"""
    from sqlalchemy import inspect, text, literal
    if not settings.database_connection.startswith("sqlite"):
        return  # MySQL/Oracle 请使用 Alembic migration

    insp = inspect(engine)
    table_names = insp.get_table_names()

    # 从所有声明模型中收集列定义
    for mapper in Base.registry.mappers:
        table_name = mapper.local_table.name
        if table_name not in table_names:
            continue

        existing_cols = {c["name"] for c in insp.get_columns(table_name)}
        for col in mapper.local_table.columns:
            # ORM Python defaults are not applied to old rows by ALTER TABLE.
            # Include scalar defaults in DDL and repair NULLs from older starts.
            default_sql = None
            if col.default is not None and col.default.is_scalar:
                default_sql = str(literal(col.default.arg).compile(
                    dialect=engine.dialect, compile_kwargs={"literal_binds": True}
                ))
            with engine.begin() as conn:
                if col.name not in existing_cols:
                    col_type = col.type.compile(dialect=engine.dialect)
                    default_clause = f" DEFAULT {default_sql}" if default_sql is not None else ""
                    conn.execute(
                        text(f'ALTER TABLE "{table_name}" ADD COLUMN "{col.name}" {col_type}{default_clause}')
                    )
                    logger.info(f"Auto-migrated: {table_name}.{col.name} ({col_type})")
                if default_sql is not None:
                    conn.execute(
                        text(
                            f'UPDATE "{table_name}" SET "{col.name}" = {default_sql} '
                            f'WHERE "{col.name}" IS NULL'
                        )
                    )


def init_db():
    """首次初始化时创建所有表，并自动补加新增列"""
    # Ensure all models are imported so Base.metadata is populated
    import app.models.user  # noqa: F401
    import app.models.app   # noqa: F401
    import app.models.task   # noqa: F401
    import app.models.upgrade # noqa: F401
    import app.models.auth_session  # noqa: F401
    import app.models.platform_log  # noqa: F401
    Base.metadata.create_all(bind=engine)

    # 自动补加新增列（仅 SQLite；MySQL/Oracle 请用 Alembic）
    _auto_migrate_columns()
