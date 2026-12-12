import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

from app.database import Base


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_TABLES = {
    "auth_sessions",
    "account_login_security",
    "ip_login_windows",
}


def _columns(inspector, table):
    return {column["name"]: column for column in inspector.get_columns(table)}


def _indexes(inspector, table):
    return {index["name"]: index for index in inspector.get_indexes(table)}


def _schema_contract(inspector):
    contract = {}
    for table in sorted(EXPECTED_TABLES):
        columns = tuple(
            (
                column["name"],
                str(column["type"]),
                column["nullable"],
                column["default"],
                column["primary_key"],
            )
            for column in inspector.get_columns(table)
        )
        indexes = tuple(sorted(
            (
                index["name"],
                tuple(index["column_names"]),
                bool(index["unique"]),
            )
            for index in inspector.get_indexes(table)
        ))
        foreign_keys = tuple(sorted(
            (
                tuple(foreign_key["constrained_columns"]),
                foreign_key["referred_table"],
                tuple(foreign_key["referred_columns"]),
                foreign_key["options"].get("ondelete"),
            )
            for foreign_key in inspector.get_foreign_keys(table)
        ))
        contract[table] = (columns, indexes, foreign_keys)
    return contract


def _run_alembic(repo, revision):
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", revision],
        cwd=repo,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _prepared_revision_010_repo(tmp_path):
    repo = tmp_path / "prepared-010"
    repo.mkdir()
    shutil.copytree(ROOT / "app", repo / "app")
    shutil.copytree(ROOT / "alembic", repo / "alembic")
    shutil.copy2(ROOT / "alembic.ini", repo / "alembic.ini")
    database = repo / "platform.db"
    (repo / "config.ini").write_text(
        "[server]\nsecret_key=schema-test-secret-key-at-least-32-bytes\n"
        f"[database]\nconnection=sqlite:///{database}\n",
        encoding="utf-8",
    )
    with sqlite3.connect(database) as connection:
        # Revision 001 is the first migration, but the original installation already
        # had these core tables. Later revisions 002-010 add columns to them.
        connection.executescript(
            """
            CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(64) NOT NULL);
            CREATE TABLE micro_apps (id INTEGER PRIMARY KEY);
            CREATE TABLE scheduled_tasks (id INTEGER PRIMARY KEY);
            CREATE TABLE app_access_grants (
                app_id VARCHAR(128) NOT NULL,
                user_id INTEGER NOT NULL,
                PRIMARY KEY (app_id, user_id)
            );
            """
        )
        connection.execute("INSERT INTO users (id, username) VALUES (7, 'existing-reader')")
    _run_alembic(repo, "010")
    with sqlite3.connect(database) as connection:
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone() == ("010",)
    return repo, database


def test_models_create_all_with_bounded_columns_indexes_and_foreign_keys():
    # Importing the public model package must register every new table.
    import app.models  # noqa: F401

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    inspector = inspect(engine)
    assert EXPECTED_TABLES <= set(inspector.get_table_names())

    sessions = _columns(inspector, "auth_sessions")
    assert set(sessions) == {
        "session_id", "user_id", "created_at", "expires_at", "last_seen_at",
        "revoked_at", "revoked_reason", "revoked_by_user_id", "client_ip",
        "user_agent", "device_label", "password_version",
    }
    assert sessions["session_id"]["type"].length == 64
    assert sessions["client_ip"]["type"].length == 64
    assert sessions["user_agent"]["type"].length == 512
    assert sessions["device_label"]["type"].length == 128
    assert sessions["revoked_reason"]["type"].length == 64
    assert not sessions["user_id"]["nullable"]
    assert not sessions["expires_at"]["nullable"]
    assert not sessions["last_seen_at"]["nullable"]

    indexes = _indexes(inspector, "auth_sessions")
    assert indexes["ix_auth_sessions_session_id"]["unique"]
    assert indexes["ix_auth_sessions_user_id"]["column_names"] == ["user_id"]
    assert indexes["ix_auth_sessions_expires_at"]["column_names"] == ["expires_at"]

    foreign_keys = {
        tuple(foreign_key["constrained_columns"]): foreign_key
        for foreign_key in inspector.get_foreign_keys("auth_sessions")
    }
    assert foreign_keys[("user_id",)]["referred_table"] == "users"
    assert foreign_keys[("user_id",)]["options"].get("ondelete") == "CASCADE"
    assert foreign_keys[("revoked_by_user_id",)]["options"].get("ondelete") == "SET NULL"


def test_model_server_defaults_support_persistent_security_counters():
    import app.models  # noqa: F401

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO account_login_security (username_key) VALUES ('reader')"
        ))
        account = connection.execute(text(
            "SELECT consecutive_failures FROM account_login_security WHERE username_key='reader'"
        )).one()
        connection.execute(text(
            "INSERT INTO ip_login_windows (client_ip) VALUES ('127.0.0.1')"
        ))
        ip_window = connection.execute(text(
            "SELECT attempt_count FROM ip_login_windows WHERE client_ip='127.0.0.1'"
        )).one()
    assert account.consecutive_failures == 0
    assert ip_window.attempt_count == 0


def _orm_auth_schema_contract():
    import app.models  # noqa: F401

    expected_engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(expected_engine)
    return _schema_contract(inspect(expected_engine))


def test_revision_011_alembic_upgrade_matches_the_complete_orm_contract(tmp_path):
    expected = _orm_auth_schema_contract()

    repo, database = _prepared_revision_010_repo(tmp_path)
    _run_alembic(repo, "head")

    migrated_engine = create_engine(f"sqlite:///{database}")
    assert _schema_contract(inspect(migrated_engine)) == expected
    with migrated_engine.connect() as connection:
        assert connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one() == "015"
        assert connection.execute(
            text("SELECT username FROM users WHERE id=7")
        ).scalar_one() == "existing-reader"


def test_migrated_schema_contract_detects_revision_drift(tmp_path):
    expected = _orm_auth_schema_contract()
    repo, database = _prepared_revision_010_repo(tmp_path)
    migration = repo / "alembic/versions/011_add_auth_sessions.py"
    source = migration.read_text(encoding="utf-8")
    mutated = source.replace("sa.String(512)", "sa.String(511)", 1)
    assert mutated != source
    migration.write_text(mutated, encoding="utf-8")

    _run_alembic(repo, "head")

    migrated_engine = create_engine(f"sqlite:///{database}")
    assert _schema_contract(inspect(migrated_engine)) != expected


def test_prepared_database_contract_requires_current_head_and_session_tables():
    from app import config

    assert config.ALEMBIC_HEADS == ("017",)
    assert EXPECTED_TABLES <= set(config.SCHEMA)
    assert "session_id" in config.SCHEMA["auth_sessions"].split()
    assert "password_version" in config.SCHEMA["auth_sessions"].split()


def test_alembic_revision_017_is_the_single_script_head():
    config = Config(str(ROOT / "alembic.ini"))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == ["017"]
