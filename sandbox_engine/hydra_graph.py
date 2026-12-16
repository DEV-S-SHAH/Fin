"""The graph's storage: HydraDB (https://github.com/hydra-db/hydradb), over Bolt.

The tables of :mod:`sandbox_engine.buffer` are the schema: a node table is a label,
a relationship table a relationship type, so the graph is a real one inside HydraDB.
It is written here and read back whole by :func:`dump`; questions are answered from
that copy (:mod:`sandbox_engine.memory_graph`), never by querying HydraDB live.

What HydraDB differs in:

* node ids are integers, so a node's HydraDB id is a hash of namespace, label and
  key, and the engine's ``id`` is stored as ``uid``;
* there is one relationship per (source, type, target), so a second arc between the
  same pair uses a numbered type (``HAS_SEGMENT_2``);
* there are no dates or nulls: dates are ISO text, a null property is left out.

A *namespace* prefixes every label and type, so several graphs share one server.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from itertools import groupby
from pathlib import Path
from typing import Any, Iterable

from . import env_settings
from .buffer import NODE_TABLES, PRIMARY_KEYS, REL_TABLES, StageBuffer
from .config import FINGRAPH_DATA_DIR
from .memory_graph import linked, staged_rows

__all__ = ["Connection", "HydraTarget", "Unavailable", "batches", "connect", "drop", "dump", "load", "selected", "version"]

#: HydraDB rejects a batch above 1024 items, or a request above 2 MiB.
_BATCH = 1000
_BATCH_BYTES = 1_000_000
#: Writes that carry relationship properties go one statement each.
_WRITERS = 32
#: Most arcs of one type between one pair of nodes, for tables with properties.
_SLOTS = 4


class Unavailable(RuntimeError):
    """HydraDB could not be used. Never to be read as "no data"."""


@dataclass(frozen=True)
class HydraTarget:
    """Which HydraDB graph."""

    uri: str = "bolt://127.0.0.1:7687"
    token: str = field(default="", repr=False)
    namespace: str = "engine"

    def __str__(self) -> str:
        return f"HydraDB {self.uri} namespace {self.namespace!r}"


def token_file() -> Path:
    """Where ``run_hydradb.sh`` keeps the node's token."""
    return Path(env_settings.setting("FINGRAPH_HYDRA_TOKEN_FILE") or FINGRAPH_DATA_DIR / "hydradb" / "auth-token")


def selected() -> HydraTarget:
    """The configured graph."""
    token = env_settings.setting("FINGRAPH_HYDRA_TOKEN")
    if not token and token_file().is_file():
        token = token_file().read_text(encoding="utf-8").strip()
    return HydraTarget(
        uri=env_settings.setting("FINGRAPH_HYDRA_URI", "bolt://127.0.0.1:7687"),
        token=token,
        namespace=env_settings.setting("FINGRAPH_HYDRA_NAMESPACE", "engine"),
    )


def node_id(namespace: str, label: str, key: str) -> int:
    digest = hashlib.blake2b(f"{namespace}\0{label}\0{key}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big") >> 1  # non-negative int64


def _property(table: str, column: str) -> str:
    return "uid" if column == "id" else column


def _plain(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime.date) else value


class Connection:
    """A Bolt connection to one namespace. Safe to share between threads."""

    def __init__(self, target: HydraTarget, timeout: float | None = 25.0) -> None:
        try:
            from neo4j import GraphDatabase
        except ImportError as exc:
            raise Unavailable("run: pip install -r requirements.txt") from exc
        self.target = target
        self._timeout = timeout
        self._driver = GraphDatabase.driver(target.uri, auth=("neo4j", target.token),
                                            connection_timeout=10)
        try:
            self._driver.verify_connectivity()
        except Exception as exc:
            self._driver.close()
            raise Unavailable(f"{target} is not reachable ({type(exc).__name__}). "
                              "Start it with: ./run_hydradb.sh") from exc

    def raw(self, statement: str, params: dict[str, Any] | None = None) -> list[list[Any]]:
        """Run a statement already written for HydraDB."""
        from neo4j import Query

        with self._driver.session(database="default") as session:
            return [list(r.values()) for r in
                    session.run(Query(statement, timeout=self._timeout), params or {})]

    def close(self) -> None:
        self._driver.close()

    def __enter__(self) -> "Connection":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


def connect(target: HydraTarget | None = None) -> Connection:
    return Connection(target or selected())


# -- Writing -------------------------------------------------------------------

def _value(value: Any) -> Any:
    """A property as HydraDB stores it, or ``None`` to leave it out."""
    if value is None:
        return None
    if isinstance(value, (list, tuple)):  # an embedding: no list properties
        return ",".join(repr(float(v)) for v in value)
    return _plain(value)


def batches(items: list[Any]) -> Iterable[list[Any]]:
    batch: list[Any] = []
    size = 0
    for item in items:
        length = len(json.dumps(item, ensure_ascii=False).encode())
        if batch and (len(batch) == _BATCH or size + length > _BATCH_BYTES):
            yield batch
            batch, size = [], 0
        batch.append(item)
        size += length
    if batch:
        yield batch


def _label(connection: Connection, table: str) -> str:
    return f"{connection.target.namespace}__{table}"


def _types(connection: Connection, rel: str) -> list[str]:
    base = _label(connection, rel)
    slots = _SLOTS if REL_TABLES[rel][2] else 1
    return [base, *(f"{base}_{n}" for n in range(2, slots + 1))]


def write_nodes(connection: Connection, table: str, rows: list[dict[str, Any]]) -> int:
    """Upsert *rows* of one node table; the first row of a repeated key wins."""
    namespace, key = connection.target.namespace, PRIMARY_KEYS[table]
    unique: dict[str, dict[str, Any]] = {}
    for row in rows:
        unique.setdefault(row[key], row)
    start = time.time_ns()
    shaped = []
    for offset, (primary, row) in enumerate(unique.items()):
        props = {_property(table, c): _value(row.get(c)) for c in NODE_TABLES[table]}
        props = {k: v for k, v in props.items() if v is not None}
        shaped.append({"_id": node_id(namespace, table, primary), "seq": start + offset, **props})
    # One statement names one set of properties, so group rows that share it.
    shaped.sort(key=lambda r: sorted(r))
    for names, group in groupby(shaped, key=lambda r: tuple(sorted(r))):
        assignments = "".join(f", n.{c} = row.{c}" for c in names if c != "_id")
        statement = (f"UNWIND $rows AS row MERGE (n {{id: row._id}}) "
                     f"SET n:{_label(connection, table)}{assignments}")
        for batch in batches(list(group)):
            connection.raw(statement, {"rows": batch})
    return len(shaped)


def _read_nodes(connection: Connection, table: str) -> list[dict[str, Any]]:
    names = NODE_TABLES[table]
    returned = ", ".join(["n.seq", *(f"n.{_property(table, c)}" for c in names)])
    found = connection.raw(f"MATCH (n:{_label(connection, table)}) RETURN {returned}")
    return [dict(zip(names, row[1:])) for row in sorted(found, key=lambda r: r[0] or 0)]


def _read_arcs(connection: Connection, rel: str, kind: str) -> list[dict[str, Any]]:
    source, target, props = REL_TABLES[rel]
    returned = ", ".join([f"a.{_property(source, PRIMARY_KEYS[source])}",
                          f"b.{_property(target, PRIMARY_KEYS[target])}",
                          "a.seq", "b.seq", *(f"r.{p}" for p in props)])
    found = connection.raw(f"MATCH (a:{_label(connection, source)})-[r:{kind}]->"
                           f"(b:{_label(connection, target)}) RETURN {returned}")
    return [{"from": row[0], "to": row[1], "_order": (row[2] or 0, row[3] or 0),
             **dict(zip(props, row[4:]))} for row in found]


def write_arcs(connection: Connection, table: str, rows: list[dict[str, Any]],
               held: Iterable[dict[str, Any]] = ()) -> int:
    """Add the arcs ``{"from": key, "to": key, <props>}`` that are not in *held*.

    An arc is its endpoints plus its properties. Endpoints must already exist.
    Returns the number added.
    """
    namespace = connection.target.namespace
    source, target, props = REL_TABLES[table]

    def found(row: dict[str, Any]) -> dict[str, Any]:
        values = {p: _value(row.get(p)) for p in props}
        return {p: v for p, v in values.items() if v is not None}

    stored: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in held:
        stored.setdefault((row["from"], row["to"]), []).append(found(row))
    fresh: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        pair, values = (row["from"], row["to"]), found(row)
        if values not in stored.get(pair, []) and values not in fresh.get(pair, []):
            fresh.setdefault(pair, []).append(values)

    kinds = _types(connection, table)
    plain: list[dict[str, int]] = []
    singles: list[tuple[str, dict[str, Any]]] = []
    for pair, variants in fresh.items():
        taken = len(stored.get(pair, []))
        if taken + len(variants) > len(kinds):
            raise Unavailable(f"{table} has {taken + len(variants)} different arcs between one pair of "
                              f"nodes; this version stores {len(kinds)}")
        ends = {"s": node_id(namespace, source, pair[0]), "d": node_id(namespace, target, pair[1])}
        if not props:
            plain.append(ends)
            continue
        for kind, values in zip(kinds[taken:], variants):
            inline = ", ".join(f"{p}: ${p}" for p in values)
            inline = f" {{{inline}}}" if inline else ""
            singles.append((f"MERGE (a {{id: $s}})-[:{kind}{inline}]->(b {{id: $d}})", {**ends, **values}))
    for batch in batches(plain):
        connection.raw(f"UNWIND $rows AS row CREATE (a {{id: row.s}})-[:{kinds[0]}]->(b {{id: row.d}})",
                       {"rows": batch})
    with ThreadPoolExecutor(_WRITERS) as pool:
        list(pool.map(lambda item: connection.raw(*item), singles))
    return sum(len(v) for v in fresh.values())


def dump(connection: Connection) -> dict[str, list[dict[str, Any]]]:
    """The whole namespace, as rows per table, in load order."""
    arcs = [(rel, kind) for rel in REL_TABLES for kind in _types(connection, rel)]
    with ThreadPoolExecutor(8) as pool:
        nodes = dict(zip(NODE_TABLES, pool.map(lambda t: _read_nodes(connection, t), NODE_TABLES)))
        found = list(pool.map(lambda item: _read_arcs(connection, *item), arcs))
    rows: dict[str, list[dict[str, Any]]] = {**nodes, **{rel: [] for rel in REL_TABLES}}
    for (rel, _), part in zip(arcs, found):
        rows[rel].extend(part)
    for rel in REL_TABLES:
        rows[rel].sort(key=lambda r: r["_order"])
    return rows


def version(connection: Connection) -> str:
    """Changes with every finished load. Empty if no load has finished."""
    found = connection.raw(f"MATCH (n:{_label(connection, 'Build')}) RETURN n.version")
    return str(found[0][0]) if found else ""


def load(source: StageBuffer | dict, target: HydraTarget) -> dict[str, Any]:
    """Load staged rows. Rows already stored are left alone.

    HydraDB commits each statement by itself, so an interrupted load leaves part
    of the rows behind; running it again completes it. A server reads the graph
    once at start, so it never sees a load half done.
    """
    started = time.perf_counter()
    inserted: dict[str, int] = {}
    skipped: dict[str, int] = {}
    with connect(target) as connection:
        before = dump(connection)
        held = {t: {r[PRIMARY_KEYS[t]] for r in before[t]} for t in NODE_TABLES}
        staged, dangling = linked(staged_rows(source), held)
        for table in NODE_TABLES:  # nodes first: arcs need their endpoints
            fresh = [r for r in staged[table] if r[PRIMARY_KEYS[table]] not in held[table]]
            inserted[table] = write_nodes(connection, table, fresh)
            skipped[table] = len(staged[table]) - inserted[table]
        for rel in REL_TABLES:
            inserted[rel] = write_arcs(connection, rel, staged[rel], before[rel])
            skipped[rel] = len(staged[rel]) - inserted[rel]
        connection.raw(f"UNWIND $rows AS row MERGE (n {{id: row._id}}) "
                       f"SET n:{_label(connection, 'Build')}, n.version = row.version",
                       {"rows": [{"_id": node_id(target.namespace, "Build", "ready"),
                                  "version": secrets.token_hex(8)}]})
    return {
        "seconds": round(time.perf_counter() - started, 3),
        "inserted": inserted,
        "skipped_duplicates": skipped,
        "dropped_dangling_arcs": dangling,
        "methods": dict.fromkeys(inserted, "bolt"),
        "schema_rebuilt": [],
    }


def drop(connection: Connection) -> None:
    """Delete every node of this namespace."""
    for table in ("Build", *NODE_TABLES):
        ids = [r[0] for r in connection.raw(f"MATCH (n:{_label(connection, table)}) RETURN n.id")]
        for batch in batches(ids):
            connection.raw("UNWIND $rows AS row MATCH (n {id: row.id}) DETACH DELETE n",
                           {"rows": [{"id": i} for i in batch]})
