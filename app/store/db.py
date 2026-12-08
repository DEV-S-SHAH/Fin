"""PostgreSQL connection and schema."""

from __future__ import annotations

import os
from pathlib import Path

import psycopg
from psycopg import sql

DEFAULT_DSN = "postgresql://finrag@127.0.0.1:5433/finrag"
_SCHEMA_SQL = Path(__file__).with_name("schema.sql")


class Unavailable(RuntimeError):
    """The database could not be reached. Never to be read as "no data"."""


def connect(*, schema: str = "public") -> psycopg.Connection:
    dsn = os.environ.get("FINRAG_DSN", DEFAULT_DSN)
    try:
        conn = psycopg.connect(dsn, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        raise Unavailable(f"PostgreSQL is not reachable; run: docker compose -f app/compose.yaml up -d ({exc})") from exc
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
