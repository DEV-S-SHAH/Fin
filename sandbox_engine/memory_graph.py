"""The graph as the engine reads it: SQLite tables, queried with Cypher.

HydraDB stores the graph (:mod:`sandbox_engine.hydra_graph`). A server copies it
into memory once, here, and answers from the copy: a query takes about a
millisecond instead of a network round trip that can take seconds.

The same form can be written to a file, which needs no server at all. Tests use
that; ``python -m sandbox_engine --db PATH`` does too.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import cypher_sql
from .buffer import ARROW_SCHEMAS, NODE_TABLES, PRIMARY_KEYS, REL_TABLES, StageBuffer

__all__ = ["Database", "Unavailable", "counts", "load_file", "read_file", "write_file"]

Rows = Mapping[str, list[dict[str, Any]]]

_DATE_PROPS = frozenset(
    name for schema in ARROW_SCHEMAS.values() for name in schema.names
    if str(schema.field(name).type) == "date32[day]")


class Unavailable(RuntimeError):
    """The graph could not be read. Never to be read as "no data"."""


def _sql_type(table: str, column: str) -> str:
    arrow = str(ARROW_SCHEMAS[table].field(column).type)
    return {"int64": "INTEGER", "double": "REAL"}.get(arrow, "TEXT")


def columns(table: str) -> list[str]:
    return list(NODE_TABLES[table]) if table in NODE_TABLES else ["_src", "_dst", *REL_TABLES[table][2]]


def _cell(value: Any) -> Any:
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, (list, tuple)):  # an embedding
        return ",".join(repr(float(v)) for v in value)
    return value


def fill(connection: sqlite3.Connection, rows: Rows) -> None:
    """Create the tables and insert *rows*, keyed by table name.

    Arcs are ``{"from": key, "to": key, <props>}``. A repeated node key keeps the
    first row; an arc repeated with the same properties is kept once.
    """
    quote = cypher_sql.quote
    with connection:
        for table in (*NODE_TABLES, *REL_TABLES):
            names = columns(table)
            body = [f"{quote(c)} TEXT" if table in REL_TABLES and c.startswith("_")
                    else f"{quote(c)} {_sql_type(table, c)}" for c in names]
            if table in NODE_TABLES:
                body.append(f"UNIQUE ({quote(PRIMARY_KEYS[table])})")
            connection.execute(f"CREATE TABLE IF NOT EXISTS {quote(table)} "
                               f"(_seq INTEGER PRIMARY KEY, {', '.join(body)})")
        for table in (*NODE_TABLES, *REL_TABLES):
            names = columns(table)
            source = ["from" if c == "_src" else "to" if c == "_dst" else c for c in names]
            found = (tuple(_cell(row.get(c)) for c in source) for row in rows.get(table, ()))
            if table in REL_TABLES:
                found = dict.fromkeys(found)
            connection.executemany(
                f"INSERT OR IGNORE INTO {quote(table)} ({', '.join(map(quote, names))}) "
                f"VALUES ({', '.join('?' * len(names))})", found)
        for rel in REL_TABLES:
            for end in ("_src", "_dst"):
                connection.execute(f"CREATE INDEX IF NOT EXISTS {quote(rel + end)} ON {quote(rel)} ({end})")
        for table, column in (("Company", "cik"), ("MetricFact", "canonical_name"), ("MetricFact", "cik"),
                              ("NarrativeChunk", "cik")):
            connection.execute(f"CREATE INDEX IF NOT EXISTS {quote(table + '_' + column)} "
                               f"ON {quote(table)} ({column})")
    connection.execute("ANALYZE")


def _date_columns(cypher: str) -> list[int]:
    """Positions of the RETURN items that read a date property."""
    body = re.split(r"\bRETURN\b", cypher)[-1]
    body = re.split(r"\b(?:ORDER BY|LIMIT)\b", body)[0].strip().removeprefix("DISTINCT ")
    items, depth, current = [], 0, ""
    for char in body:
        depth += {"(": 1, "[": 1, ")": -1, "]": -1}.get(char, 0)
        if char == "," and depth == 0:
            items.append(current)
            current = ""
        else:
            current += char
    items.append(current)
    return [i for i, item in enumerate(items)
            if (m := re.match(r"\s*(?:(?:min|max)\()?\s*\w+\.(\w+)", item)) and m[1] in _DATE_PROPS]


class _Result:
    def __init__(self, rows: list[list[Any]]) -> None:
        self._rows = rows

    def get_all(self) -> list[list[Any]]:
        return self._rows


class Database:
    """A readable graph. One SQLite connection, shared under a lock.

    Args:
        source: A graph file, or the rows of a graph to hold in memory.
        timeout: Seconds one query may run.
    """

    def __init__(self, source: Path | str | Rows, timeout: float | None = None) -> None:
        self._lock = threading.Lock()
        self._timeout = timeout
        if isinstance(source, (str, Path)):
            path = Path(source).resolve()
            try:
                self._sql = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, check_same_thread=False)
                if not self._sql.execute("SELECT 1 FROM sqlite_master WHERE name = 'Company'").fetchone():
                    raise Unavailable(f"{path} holds no graph")
            except sqlite3.DatabaseError as exc:
                raise Unavailable(f"{path} is not a readable graph: {exc}") from exc
        else:
            self._sql = sqlite3.connect(":memory:", check_same_thread=False)
            fill(self._sql, source)
        self._sql.create_function("pylower", 1, lambda v: None if v is None else str(v).lower(),
                                  deterministic=True)

    def sql(self, statement: str, params: Any = ()) -> list[tuple]:
        with self._lock:
            if self._timeout:
                deadline = time.monotonic() + self._timeout
                self._sql.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)
            return self._sql.execute(statement, params).fetchall()

    def execute(self, cypher: str, params: dict[str, Any] | None = None) -> _Result:
        bound = {
            name: json.dumps([_cell(v) for v in value]) if isinstance(value, (list, tuple, set, frozenset))
            else _cell(value)
            for name, value in (params or {}).items()
        }
        rows = [list(r) for r in self.sql(cypher_sql.translate(cypher), bound)]
        for column in _date_columns(cypher):
            for row in rows:
                if isinstance(row[column], str):
                    row[column] = datetime.date.fromisoformat(row[column])
        return _Result(rows)

    def connect(self) -> "Database":
        return self

    def close(self) -> None:
        """Release the SQLite handle. The pool may call this more than once."""
        self._sql.close()


def counts(database: Database) -> dict[str, int]:
    """Stored rows per table, as the engine's benchmarks expect them."""
    return {t: database.sql(f"SELECT count(*) FROM {cypher_sql.quote(t)}")[0][0]
            for t in (*NODE_TABLES, *REL_TABLES)}


# -- Files ---------------------------------------------------------------------

def read_file(path: Path) -> dict[str, list[dict[str, Any]]]:
    """Every row of the graph file at *path*, as :func:`fill` takes them."""
    with sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True) as connection:
        found = {}
        for table in (*NODE_TABLES, *REL_TABLES):
            names = columns(table)
            keys = ["from" if c == "_src" else "to" if c == "_dst" else c for c in names]
            found[table] = [dict(zip(keys, row)) for row in connection.execute(
                f"SELECT {', '.join(map(cypher_sql.quote, names))} FROM {cypher_sql.quote(table)} ORDER BY _seq")]
    return found


def write_file(path: Path, rows: Rows) -> None:
    """Write *rows* as a graph file, replacing it in one step."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{path.name}.{os.getpid()}.next")
    partial.unlink(missing_ok=True)
    try:
        connection = sqlite3.connect(partial)
        try:
            fill(connection, rows)
        finally:
            connection.close()
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)


def linked(rows: Rows, held: Mapping[str, Iterable[str]]) -> tuple[dict[str, list[dict[str, Any]]], int]:
    """*rows* without the arcs whose endpoints are neither in *rows* nor *held*."""
    keys = {t: set(held.get(t, ())) | {r[PRIMARY_KEYS[t]] for r in rows.get(t, ())} for t in NODE_TABLES}
    found = {t: list(rows.get(t, ())) for t in NODE_TABLES}
    dropped = 0
    for rel, (source, target, _) in REL_TABLES.items():
        found[rel] = [r for r in rows.get(rel, ()) if r["from"] in keys[source] and r["to"] in keys[target]]
        dropped += len(rows.get(rel, ())) - len(found[rel])
    return found, dropped


def staged_rows(source: StageBuffer | Rows) -> Rows:
    if isinstance(source, StageBuffer):
        return {t: source.load_table(t).to_pylist() for t in (*NODE_TABLES, *REL_TABLES)}
    return source


def load_file(source: StageBuffer | Rows, path: Path) -> dict[str, Any]:
    """Add the staged rows to the graph file at *path*; stored rows are left alone."""
    started = time.perf_counter()
    path = Path(path)
    before = read_file(path) if path.exists() else {}
    held = {t: {r[PRIMARY_KEYS[t]] for r in before.get(t, ())} for t in NODE_TABLES}
    staged, dangling = linked(staged_rows(source), held)
    write_file(path, {t: before.get(t, []) + staged[t] for t in (*NODE_TABLES, *REL_TABLES)})
    database = Database(path)
    try:
        now = counts(database)
    finally:
        database.close()
    inserted = {t: now[t] - len(before.get(t, ())) for t in now}
    return {
        "seconds": round(time.perf_counter() - started, 3),
        "inserted": inserted,
        "skipped_duplicates": {t: len(staged[t]) - inserted[t] for t in inserted},
        "dropped_dangling_arcs": dangling,
        "methods": dict.fromkeys(inserted, "sqlite"),
        "schema_rebuilt": [],
    }
