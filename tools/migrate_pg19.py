"""Run as micro from the release directory against a stopped SQLite snapshot."""
import argparse
import datetime
from pathlib import Path

import sqlalchemy as sa
from app.database import Base
import app.models  # register tables


def migrate(source, database):
    src = sa.create_engine("sqlite:///" + source.resolve(strict=True).as_posix())
    target = sa.create_engine(sa.URL.create("postgresql+psycopg", database=database))
    metadata = sa.MetaData()
    for table in Base.metadata.sorted_tables:
        table.to_metadata(metadata)
    sa.Table("alembic_version", metadata, sa.Column("version_num", sa.String(32), primary_key=True))
    with src.connect() as old, target.begin() as new:
        old.exec_driver_sql("BEGIN")
        if old.exec_driver_sql("PRAGMA integrity_check").scalars().all() != ["ok"]:
            raise ValueError("SQLite integrity check failed")
        if old.exec_driver_sql("PRAGMA foreign_key_check").first():
            raise ValueError("SQLite foreign key check failed")
        if new.dialect.server_version_info[0] != 19 or sa.inspect(new).get_table_names():
            raise ValueError("An empty PostgreSQL 19 database is required")
        new.exec_driver_sql("SET LOCAL TIME ZONE 'UTC'")
        inspector = sa.inspect(old)
        missing = set(inspector.get_table_names()) ^ set(metadata.tables)
        if missing:
            raise ValueError(f"Schema mismatch: {missing}")
        metadata.create_all(new)
        for table in metadata.sorted_tables:
            diff = {c["name"] for c in inspector.get_columns(table.name)} ^ set(table.c.keys())
            if diff:
                raise ValueError(f"{table.name} columns differ: {diff}")
            query = sa.select(table).order_by(*table.primary_key.columns)
            rows = []
            for row in old.execute(query).mappings():
                item = dict(row)
                for col in table.columns:
                    value = item[col.name]
                    if isinstance(value, datetime.datetime) and col.type.timezone and not value.tzinfo:
                        item[col.name] = value.replace(tzinfo=datetime.timezone.utc)
                rows.append(item)
            if rows:
                new.execute(table.insert(), rows)
            if new.execute(query).mappings().all() != rows:
                raise ValueError(f"Readback failed: {table.name}")
            key = table.autoincrement_column
            if key is not None and rows:
                seq = new.scalar(sa.text("SELECT pg_get_serial_sequence(:t,:c)"),
                                 {"t": table.name, "c": key.name})
                if seq:
                    new.execute(sa.text("SELECT setval(CAST(:s AS regclass),:n,true)"),
                                {"s": seq, "n": max(1, max(r[key.name] for r in rows))})
            print(table.name, len(rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("database")
    args = parser.parse_args()
    migrate(args.source, args.database)
