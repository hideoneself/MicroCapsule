"""Managed PostgreSQL CLI arguments must not expose passwords."""

from tools.postgresql_cli import LOCAL_URL, pg_cli


def test_local_postgresql_command():
    command, _ = pg_cli(LOCAL_URL, "pg_dump", "-Fc")
    assert command == ["pg_dump", "-d", "microcapsule", "-Fc"]


def test_external_postgresql_command_keeps_secret_in_environment():
    url = "postgresql+psycopg://micro_app:p%40ssword@10.10.10.230:5432/microcapsule?connect_timeout=5&sslmode=require"
    command, environment = pg_cli(url, "pg_dump", "-Fc")
    assert command == ["pg_dump", "-h", "10.10.10.230", "-p", "5432", "-U", "micro_app", "-d", "microcapsule", "-Fc"]
    assert environment["PGPASSWORD"] == "p@ssword"
    assert environment["HOME"] == "/opt/microcapsule/data"
    assert "p@ssword" not in repr(command)
