"""Graph files for tests, written with the two Cypher forms the fixtures use.

``CREATE (:Label {props})`` adds a node and
``MATCH (a:L {k: v}), (b:L {k: v}) CREATE (a)-[:REL {props}]->(b)`` an arc.
Every other statement is a read, answered as the server answers it. No server.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from sandbox_engine import memory_graph
from sandbox_engine.buffer import NODE_TABLES, PRIMARY_KEYS, REL_TABLES

_PATTERN = re.compile(r"\(\s*(\w*)\s*(?::\s*(\w+))?\s*(?:\{(.*?)\})?\s*\)", re.DOTALL)
_ARC = re.compile(r"\(\s*(\w+)\s*\)\s*-\[\s*:\s*(\w+)\s*(?:\{(.*?)\})?\s*\]->\s*\(\s*(\w+)\s*\)", re.DOTALL)
_PAIR = re.compile(r"(\w+)\s*:\s*(date\([^)]*\)|'(?:[^'\\]|\\.)*'|\"[^\"]*\"|\$\w+|\[[^\]]*\]|[^,]+)")


def _value(text: str, params: dict[str, Any]) -> Any:
    text = text.strip()
    if text.startswith("date("):
        return _value(text[5:-1], params)
    if text.startswith("$"):
        return params[text[1:]]
    if text[0] in "'\"":
        return text[1:-1].replace("\\'", "'")
    if text.startswith("["):
        return [_value(v, params) for v in text[1:-1].split(",") if v.strip()]
    if text.lower() in ("null", "true", "false"):
        return {"null": None, "true": True, "false": False}[text.lower()]
    return float(text) if re.search(r"[.eE]", text) else int(text)


def _props(body: str | None, params: dict[str, Any]) -> dict[str, Any]:
    return {key: _value(value, params) for key, value in _PAIR.findall(body or "")}


class Database:
    """A graph file a fixture fills and a ``KnowledgeGraph`` then opens."""

    def __init__(self, path: str | Path, **_: Any) -> None:
        self.path = Path(path)
        if not self.path.exists():
            memory_graph.write_file(self.path, {})
        self.rows = memory_graph.read_file(self.path)
        self._reader: memory_graph.Database | None = None

    def add_node(self, label: str, row: dict[str, Any]) -> None:
        assert label in NODE_TABLES and set(row) <= set(NODE_TABLES[label]), (label, row)
        key = PRIMARY_KEYS[label]
        assert all(r[key] != row[key] for r in self.rows[label]), f"duplicate {label} {row[key]!r}"
        self.rows[label].append(row)

    def add_arc(self, rel: str, source: Any, target: Any, props: dict[str, Any] | None = None) -> None:
        assert set(props or {}) <= set(REL_TABLES[rel][2]), (rel, props)
        self.rows[rel].append({"from": source, "to": target, **(props or {})})

    def changed(self) -> None:
        if self._reader is not None:
            self._reader.close()
            self._reader = None

    def reader(self) -> memory_graph.Database:
        if self._reader is None:
            self._reader = memory_graph.Database(self.rows)
        return self._reader

    def flush(self) -> None:
        memory_graph.write_file(self.path, self.rows)

    def close(self) -> None:
        self.changed()
        self.flush()


class Connection:
    def __init__(self, database: Database, **_: Any) -> None:
        self.database = database

    def execute(self, cypher: str, params: dict[str, Any] | None = None) -> Any:
        params = params or {}
        head, created, tail = cypher.partition("CREATE ")
        if not created:
            return self.database.reader().execute(cypher, params)
        db = self.database
        if not head.strip():
            for _, label, body in _PATTERN.findall(tail):
                db.add_node(label, _props(body, params))
        else:
            bound = {}
            for alias, label, body in _PATTERN.findall(head):
                wanted = _props(body, params)
                bound[alias] = [r[PRIMARY_KEYS[label]] for r in db.rows[label]
                                if all(r.get(k) == v for k, v in wanted.items())]
            source, rel, body, target = _ARC.search(tail).groups()
            for a in bound[source]:
                for b in bound[target]:
                    db.add_arc(rel, a, b, _props(body, params))
        db.changed()
        db.flush()
        return None

    def close(self) -> None:
        pass
