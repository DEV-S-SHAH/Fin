"""The engine's graph in PostgreSQL, selected by ``FINGRAPH_GRAPH=postgres``.

The same tables as the LadybugDB graph (:mod:`sandbox_engine.buffer` is the schema),
loaded from the same Parquet spill and read with the same Cypher, translated by
:mod:`sandbox_engine.cypher_sql`.

With no ``FINGRAPH_PG_DSN``, a private PostgreSQL installed by pip is created under
``$FINGRAPH_DATA_DIR/pgdata``. Deleting that folder is how to rebuild from nothing.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import env_settings
from .buffer import ARROW_SCHEMAS, NODE_TABLES, PRIMARY_KEYS, REL_TABLES, StageBuffer
from .config import FINGRAPH_DATA_DIR
from . import cypher_sql

__all__ = ["Database", "PostgresTarget", "Unavailable", "counts", "load", "selected"]


class Unavailable(RuntimeError):
    """PostgreSQL could not be used. Never to be read as "no data"."""


@dataclass(frozen=True)
class PostgresTarget:
    """Which PostgreSQL graph: stands where a ``.lbug`` path would."""

    dsn: str = field(default="", repr=False)  # may hold a password
    data_dir: Path | None = None
    schema: str = "engine"

    def __str__(self) -> str:
        return f"PostgreSQL schema {self.schema!r}"

    def uri(self) -> str:
        if self.dsn:
            return self.dsn
        try:
            import pixeltable_pgserver
        except ImportError as exc:
            raise Unavailable("run: pip install -r app/requirements.txt (or set FINGRAPH_PG_DSN)") from exc
        home = self.data_dir or FINGRAPH_DATA_DIR / "pgdata"
        home.mkdir(parents=True, exist_ok=True)
        # The server is kept by the library and stops when this process exits.
        return pixeltable_pgserver.get_server(home).get_uri()


def selected() -> PostgresTarget | None:
    """The configured PostgreSQL graph, or ``None`` when LadybugDB is in use."""
    chosen = env_settings.setting("FINGRAPH_GRAPH").lower()
    if chosen in ("", "ladybug"):
        return None
    if chosen != "postgres":  # falling back would pass a LadybugDB run off as a PostgreSQL one
        raise Unavailable(f"FINGRAPH_GRAPH={chosen!r}: use 'postgres', or leave it unset for LadybugDB")
    return PostgresTarget(dsn=env_settings.setting("FINGRAPH_PG_DSN"),
                          schema=env_settings.setting("FINGRAPH_PG_SCHEMA", "engine"))


def _connect(target: PostgresTarget) -> Any:
    try:
        import psycopg
        from psycopg import sql
    except ImportError as exc:
        raise Unavailable("run: pip install -r app/requirements.txt") from exc

    try:
        conn = psycopg.connect(target.uri(), autocommit=True, connect_timeout=10)
    except psycopg.OperationalError as exc:
        raise Unavailable(f"PostgreSQL is not reachable ({type(exc).__name__})") from exc
    conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(target.schema)))
    return conn


class _Result:
    def __init__(self, rows: list[tuple]) -> None:
        self._rows = rows

    def get_all(self) -> list[tuple]:
        return self._rows


class _Connection:
    """The part of a LadybugDB connection the engine uses."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def execute(self, cypher: str, params: dict[str, Any] | None = None) -> _Result:
        return _Result(self._conn.execute(cypher_sql.translate(cypher), params or {}).fetchall())

    def close(self) -> None:
        self._conn.close()


class Database:
    """A built PostgreSQL graph, opened for reading Cypher."""

    def __init__(self, target: PostgresTarget) -> None:
        self.target = target
        with _connect(target) as conn:
            if conn.execute("SELECT to_regclass(%s)", [f'"{target.schema}"."Company"']).fetchone()[0] is None:
                raise Unavailable(f"no graph in {target}. Build one: "
                                  "FINGRAPH_GRAPH=postgres python -m sandbox_engine --reset")

    def connect(self) -> _Connection:
        conn = _connect(self.target)
        conn.execute("SET default_transaction_read_only = on")
        return _Connection(conn)

    def close(self) -> None:
        """Nothing to release: each connection is closed by the pool."""


def counts(connection: _Connection) -> dict[str, int]:
    """Stored rows per table, as the engine's benchmarks expect them."""
    queries = {table: f"MATCH (n:{table}) RETURN count(n)" for table in NODE_TABLES}
    queries |= {rel: f"MATCH ()-[e:{rel}]->() RETURN count(e)" for rel in REL_TABLES}
    return {table: connection.execute(query).get_all()[0][0] for table, query in queries.items()}


# ── Building ──────────────────────────────────────────────────────────────────

def _column_type(table: str, column: str) -> str:
    arrow = str(ARROW_SCHEMAS[table].field(column).type)
    if arrow.startswith(("fixed_size_list", "list")):
        return "real[]"
    # "C" sorts text by bytes, as LadybugDB does.
    return {"int64": "bigint", "double": "double precision", "date32[day]": "date"}.get(arrow, 'text COLLATE "C"')


def _columns(table: str) -> list[str]:
    return list(NODE_TABLES[table]) if table in NODE_TABLES else ["_src", "_dst", *REL_TABLES[table][2]]


def _create(conn: Any, schema: str) -> None:
    conn.execute(f"CREATE SCHEMA IF NOT EXISTS {cypher_sql.quote(schema)}")
    for table, columns in NODE_TABLES.items():
        body = [f"{cypher_sql.quote(c)} {_column_type(table, c)}" for c in columns]
        conn.execute(f"CREATE TABLE IF NOT EXISTS {cypher_sql.quote(table)} ({', '.join(body)}, "
                     f"_seq bigserial, PRIMARY KEY ({cypher_sql.quote(PRIMARY_KEYS[table])}))")
        if "cik" in columns:
            conn.execute(f"CREATE INDEX IF NOT EXISTS {cypher_sql.quote(table + '_cik')} ON {cypher_sql.quote(table)} (cik)")
    for rel, (source, target, props) in REL_TABLES.items():
        body = [f'_src text COLLATE "C" NOT NULL REFERENCES {cypher_sql.quote(source)}',
                f'_dst text COLLATE "C" NOT NULL REFERENCES {cypher_sql.quote(target)}']
        body += [f"{cypher_sql.quote(p)} {_column_type(rel, p)}" for p in props]
        # An arc is its endpoints plus its properties, as in the LadybugDB loader.
        identity = ", ".join(cypher_sql.quote(c) for c in _columns(rel))
        conn.execute(f"CREATE TABLE IF NOT EXISTS {cypher_sql.quote(rel)} ({', '.join(body)}, "
                     f"_seq bigserial, UNIQUE NULLS NOT DISTINCT ({identity}))")
        conn.execute(f"CREATE INDEX IF NOT EXISTS {cypher_sql.quote(rel + '_dst')} ON {cypher_sql.quote(rel)} (_dst)")
    # CREATE IF NOT EXISTS accepts a drifted table silently, so look.
    for table in (*NODE_TABLES, *REL_TABLES):
        found = [r[0] for r in conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position", [schema, table])]
        if found != [*_columns(table), "_seq"]:
            raise Unavailable(f"{table} in schema {schema!r} does not match this version of the engine. "
                              "Drop the schema and build again.")


def load(buffer: StageBuffer, target: PostgresTarget) -> dict[str, Any]:
    """Load the staged rows. One transaction; rows already stored are left alone."""
    started = time.perf_counter()
    inserted: dict[str, int] = {}
    skipped: dict[str, int] = {}
    dangling = 0
    with _connect(target) as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [target.schema])  # one writer
        _create(conn, target.schema)
        for table in (*NODE_TABLES, *REL_TABLES):  # nodes first: arcs need their endpoints
            staged = buffer.load_table(table)
            if table in REL_TABLES:
                staged = staged.rename_columns(
                    [{"from": "_src", "to": "_dst"}.get(n, n) for n in staged.column_names])
            columns = _columns(table)
            names = ", ".join(cypher_sql.quote(c) for c in columns)
            conn.execute(f"CREATE TEMP TABLE staged ON COMMIT DROP AS SELECT {names} FROM {cypher_sql.quote(table)} "
                         "WITH NO DATA")
            conn.execute("ALTER TABLE staged ADD _at bigserial")
            with conn.cursor().copy(f"COPY staged ({names}) FROM STDIN") as copy:
                for batch in staged.to_batches(max_chunksize=5_000):
                    for row in batch.to_pylist():
                        copy.write_row([row.get(c) for c in columns])
            where = ""
            if table in REL_TABLES:
                source, end, _ = REL_TABLES[table]
                where = (f" WHERE EXISTS (SELECT 1 FROM {cypher_sql.quote(source)} n WHERE n.{cypher_sql.quote(PRIMARY_KEYS[source])} = s._src)"
                         f" AND EXISTS (SELECT 1 FROM {cypher_sql.quote(end)} n WHERE n.{cypher_sql.quote(PRIMARY_KEYS[end])} = s._dst)")
                dangling += conn.execute(
                    f"SELECT (SELECT count(*) FROM staged) - (SELECT count(*) FROM staged s{where})").fetchone()[0]
            inserted[table] = conn.execute(
                f"INSERT INTO {cypher_sql.quote(table)} ({names}) SELECT {names} FROM staged s{where} "
                "ORDER BY _at ON CONFLICT DO NOTHING").rowcount
            skipped[table] = staged.num_rows - inserted[table]
            conn.execute("DROP TABLE staged")
        conn.execute("ANALYZE")
    return {
        "seconds": round(time.perf_counter() - started, 3),
        "inserted": inserted,
        "skipped_duplicates": skipped,
        "dropped_dangling_arcs": dangling,
        "methods": dict.fromkeys(inserted, "copy"),
        "schema_rebuilt": [],
    }
