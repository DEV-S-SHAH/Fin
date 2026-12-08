"""PostgreSQL connection and schema.

With nothing configured, a private PostgreSQL (installed by pip, with pgvector) is
created under ``~/.finrag`` on first use. Set ``FINRAG_DSN`` to use another server,
for example a hosted one.
"""

from __future__ import annotations

from pathlib import Path

import psycopg
from psycopg import sql

from .. import settings

_SCHEMA_SQL = Path(__file__).with_name("schema.sql")


class Unavailable(RuntimeError):
    """The database could not be reached. Never to be read as "no data"."""


_embedded = None  # kept so the private server lives as long as this process


def _embedded_dsn() -> str:
    global _embedded
    if _embedded is None:
        try:
            import pixeltable_pgserver
        except ImportError as exc:
            raise Unavailable("run: pip install -r app/requirements.txt (or set FINRAG_DSN)") from exc
        home = Path(settings.get("FINRAG_HOME") or Path.home() / ".finrag")
        home.mkdir(parents=True, exist_ok=True)
        _embedded = pixeltable_pgserver.get_server(home / "pgdata")
    return _embedded.get_uri()


def connect(*, schema: str = "public") -> psycopg.Connection:
    dsn = settings.get("FINRAG_DSN") or _embedded_dsn()
    try:
        conn = psycopg.connect(dsn, autocommit=True, connect_timeout=10)
    except psycopg.OperationalError as exc:
        raise Unavailable(f"PostgreSQL is not reachable: {exc}") from exc
    conn.execute("CREATE EXTENSION IF NOT EXISTS vector SCHEMA public")
    conn.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(schema)))
    return conn


def ensure_schema(conn: psycopg.Connection) -> None:
    conn.execute(_SCHEMA_SQL.read_text())


def reset_schema(conn: psycopg.Connection, schema: str) -> None:
    """Drop and recreate a scratch schema (tests). Refuses to drop ``public``."""
    if schema == "public":
        raise ValueError("refusing to drop the public schema")
    name = sql.Identifier(schema)
    conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(name))
    conn.execute(sql.SQL("CREATE SCHEMA {}").format(name))
    ensure_schema(conn)


def vector_literal(values: list[float]) -> str:
    """pgvector's text form, so no extra client library is needed."""
    return "[" + ",".join(f"{v:.7g}" for v in values) + "]"
