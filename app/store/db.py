"""The platform's records, stored in HydraDB.

Companies, filings, passages and ownership links are nodes and relationships in
HydraDB. Reading it query by query takes seconds, so records are copied into an
in-memory SQLite database (keyword index included) and read from there: the small
tables at start, a company's passages when it is first asked about. Every write
goes to both.

``Store()`` with no target keeps everything in memory only; tests use that.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone
from typing import Any, Sequence

from sandbox_engine import hydra_graph

from .. import settings

_SCHEMA = """
CREATE TABLE company (cik TEXT PRIMARY KEY CHECK (length(cik) = 10), ticker TEXT NOT NULL, name TEXT NOT NULL);
CREATE TABLE filing (cik TEXT NOT NULL, document TEXT NOT NULL, form TEXT NOT NULL, filed TEXT NOT NULL,
    fingerprint TEXT NOT NULL, source TEXT NOT NULL CHECK (source IN ('sec', 'private', 'web')),
    url TEXT NOT NULL, PRIMARY KEY (cik, document));
CREATE TABLE chunk (id INTEGER PRIMARY KEY, cik TEXT NOT NULL, document TEXT NOT NULL, seq INTEGER NOT NULL,
    section TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, embedding TEXT, UNIQUE (cik, document, seq));
CREATE VIRTUAL TABLE chunk_words USING fts5 (section, text, tokenize = 'porter unicode61');
CREATE TABLE node (cik TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL);
CREATE TABLE edge (src TEXT NOT NULL, dst TEXT NOT NULL, relation TEXT NOT NULL, title TEXT NOT NULL,
    filed TEXT NOT NULL, url TEXT NOT NULL, PRIMARY KEY (src, dst, relation));
CREATE TABLE checked (cik TEXT NOT NULL, topic TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY (cik, topic));
"""
_COLUMNS = {
    "company": ("cik", "ticker", "name"),
    "filing": ("cik", "document", "form", "filed", "fingerprint", "source", "url"),
    "chunk": ("id", "cik", "document", "seq", "section", "kind", "text", "embedding"),
    "node": ("cik", "kind", "name"),
    "edge": ("src", "dst", "relation", "title", "filed", "url"),
    "checked": ("cik", "topic", "at"),
}
_KEYS = {"company": ("cik",), "filing": ("cik", "document"), "chunk": ("id",), "node": ("cik",),
         "checked": ("cik", "topic")}
#: What ``app.graph.ownership`` states.
RELATIONS = ("DIRECTOR_OF", "OFFICER_OF", "OWNS_10PCT_OF")


class Unavailable(RuntimeError):
    """The database could not be reached. Never to be read as "no data"."""


class Store:
    def __init__(self, target: hydra_graph.HydraTarget | None = None) -> None:
        self.sql = sqlite3.connect(":memory:")
        self.sql.executescript(_SCHEMA)
        self._hydra = None
        self._loaded: set[str] = set()  # companies whose passages are in memory
        self._namespace = target.namespace if target else "memory"  # ids are made without HydraDB too
        if target is None:
            return
        try:
            self._hydra = hydra_graph.connect(target)
        except hydra_graph.Unavailable as exc:
            raise Unavailable(str(exc)) from exc
        for table in ("company", "filing", "node", "checked"):
            self._copy(table)
        self._copy_edges()

    def close(self) -> None:
        if self._hydra is not None:
            self._hydra.close()
        self.sql.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- HydraDB ---------------------------------------------------------

    def _label(self, name: str) -> str:
        return f"{self._namespace}__{name}"

    def _id(self, table: str, key: Sequence[Any]) -> int:
        return hydra_graph.node_id(self._namespace, table, "\0".join(map(str, key)))

    def _copy(self, table: str, where: str = "", params: dict[str, Any] | None = None) -> None:
        names = _COLUMNS[table]
        returned = ", ".join(f"n.{'uid' if c == 'id' else c}" for c in names)
        rows = self._hydra.raw(f"MATCH (n:{self._label(table)}) {where}RETURN {returned}", params)
        for row in rows:
            self._insert(table, dict(zip(names, row)))

    def _copy_edges(self) -> None:
        for relation in RELATIONS:
            rows = self._hydra.raw(
                f"MATCH (a:{self._label('node')})-[r:{self._label(relation)}]->(b:{self._label('node')}) "
                "RETURN a.cik, b.cik, r.title, r.filed, r.url")
            for src, dst, title, filed, url in rows:
                self._insert("edge", dict(src=src, dst=dst, relation=relation,
                                          title=title or "", filed=filed, url=url))

    def _save(self, table: str, rows: list[dict[str, Any]]) -> None:
        if self._hydra is None:
            return
        shaped: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        for row in rows:
            props = {"uid" if k == "id" else k: v for k, v in row.items() if v is not None}
            props["_id"] = self._id(table, [row[k] for k in _KEYS[table]])
            shaped.setdefault(tuple(sorted(props)), []).append(props)
        for names, group in shaped.items():
            assignments = "".join(f", n.{c} = row.{c}" for c in names if c != "_id")
            statement = (f"UNWIND $rows AS row MERGE (n {{id: row._id}}) "
                         f"SET n:{self._label(table)}{assignments}")
            for batch in hydra_graph.batches(group):
                self._hydra.raw(statement, {"rows": batch})

    # -- memory ----------------------------------------------------------

    def _insert(self, table: str, row: dict[str, Any]) -> None:
        names = _COLUMNS[table]
        if table == "chunk":
            self.sql.execute("DELETE FROM chunk_words WHERE rowid = ?", (row["id"],))
            self.sql.execute("INSERT INTO chunk_words (rowid, section, text) VALUES (?, ?, ?)",
                             (row["id"], row["section"], row["text"]))
        self.sql.execute(f"INSERT OR REPLACE INTO {table} ({', '.join(names)}) "
                         f"VALUES ({', '.join('?' * len(names))})", [row.get(c) for c in names])

    def rows(self, query: str, params: Any = ()) -> list[tuple]:
        return self.sql.execute(query, params).fetchall()

    def load_passages(self, cik: str) -> None:
        if self._hydra is None or cik in self._loaded:
            return
        self._copy("chunk", "WHERE n.cik = $cik ", {"cik": cik})
        self._loaded.add(cik)

    # -- writing ---------------------------------------------------------

    def put(self, table: str, row: dict[str, Any]) -> None:
        with self.sql:
            self._insert(table, row)
        self._save(table, [row])

    def link(self, row: dict[str, Any]) -> None:
        """An ownership link between two stored nodes; an older statement does not replace a newer one."""
        held = self.rows("SELECT filed FROM edge WHERE src = ? AND dst = ? AND relation = ?",
                         (row["src"], row["dst"], row["relation"]))
        if held and held[0][0] > row["filed"]:
            return
        with self.sql:
            self._insert("edge", row)
        if self._hydra is None:
            return
        if row["relation"] not in RELATIONS:
            raise ValueError(f"unknown relation {row['relation']!r}")
        self._hydra.raw(
            f"MERGE (a {{id: $s}})-[:{self._label(row['relation'])} {{title: $title, filed: $filed, url: $url}}]->"
            "(b {id: $d})",
            {"s": self._id("node", [row["src"]]), "d": self._id("node", [row["dst"]]),
             "title": row["title"], "filed": row["filed"], "url": row["url"]})

    def replace_filing(self, filing: dict[str, Any], chunks: list[dict[str, Any]]) -> None:
        """Store *filing* with *chunks* in place of any earlier copy of the document."""
        cik, document = filing["cik"], filing["document"]
        self.load_passages(cik)
        old = [r[0] for r in self.rows("SELECT id FROM chunk WHERE cik = ? AND document = ?", (cik, document))]
        rows = [{**c, "id": self._id("chunk-key", [cik, document, c["seq"]]), "cik": cik, "document": document}
                for c in chunks]
        stale = sorted(set(old) - {r["id"] for r in rows})
        with self.sql:
            for chunk_id in old:
                self.sql.execute("DELETE FROM chunk_words WHERE rowid = ?", (chunk_id,))
            self.sql.execute("DELETE FROM chunk WHERE cik = ? AND document = ?", (cik, document))
            for row in rows:
                self._insert("chunk", row)
        if self._hydra is not None:
            ids = [{"id": self._id("chunk", [i])} for i in stale]
            for batch in hydra_graph.batches(ids):
                self._hydra.raw("UNWIND $rows AS row MATCH (n {id: row.id}) DETACH DELETE n", {"rows": batch})
        self._save("chunk", rows)
        # Last: an interrupted write leaves no filing row, so it is loaded again.
        self.put("filing", filing)

    def set_embeddings(self, vectors: list[tuple[int, str]]) -> None:
        with self.sql:
            self.sql.executemany("UPDATE chunk SET embedding = ? WHERE id = ?", [(v, i) for i, v in vectors])
        rows = []
        for chunk_id, _ in vectors:
            found = self.rows(f"SELECT {', '.join(_COLUMNS['chunk'])} FROM chunk WHERE id = ?", (chunk_id,))
            rows.extend(dict(zip(_COLUMNS["chunk"], r)) for r in found)
        self._save("chunk", rows)

    def mark_checked(self, cik: str, topic: str) -> None:
        self.put("checked", {"cik": cik, "topic": topic, "at": datetime.now(timezone.utc).isoformat()})


def connect() -> Store:
    target = hydra_graph.selected()
    namespace = settings.get("FINRAG_NAMESPACE") or "app"
    return Store(hydra_graph.HydraTarget(target.uri, target.token, namespace))


def vector_literal(values: list[float]) -> str:
    """An embedding as stored text."""
    return ",".join(f"{v:.7g}" for v in values)


def as_date(text: str) -> date:
    return date.fromisoformat(text)
