"""Translate the managed PostgreSQL URL to password-free libpq CLI arguments."""

from __future__ import annotations

import os
from urllib.parse import parse_qs, unquote, urlsplit


LOCAL_URL = "postgresql+psycopg:///microcapsule"


def pg_cli(connection: str, executable: str, *options: str):
    if connection == LOCAL_URL:
        return [executable, "-d", "microcapsule", *options], os.environ.copy()
    parsed = urlsplit(connection)
    query = parse_qs(parsed.query, strict_parsing=True)
    if (parsed.scheme != "postgresql+psycopg" or not parsed.hostname
            or not parsed.username or not parsed.password or not parsed.path.startswith("/")
            or set(query) != {"sslmode", "connect_timeout"}
            or query["sslmode"] != ["require"] or query["connect_timeout"] != ["5"]
            or not parsed.port or not parsed.path[1:]):
        raise ValueError("Unsupported managed PostgreSQL connection")
    env = os.environ.copy()
    # The updater runs with ProtectHome=yes. libpq still probes
    # ~/.postgresql/postgresql.crt for optional client certificates.
    env["HOME"] = "/opt/microcapsule/data"
    env["PGPASSWORD"] = unquote(parsed.password)
    env["PGSSLMODE"] = "require"
    env["PGCONNECT_TIMEOUT"] = "5"
    return [executable, "-h", parsed.hostname, "-p", str(parsed.port),
            "-U", unquote(parsed.username), "-d", unquote(parsed.path[1:]), *options], env
