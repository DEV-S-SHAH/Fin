"""Translate the engine's read-only Cypher into SQL for :mod:`sandbox_engine.memory_graph`.

One table per node and per relationship table of :mod:`sandbox_engine.buffer`. A
relationship row holds its endpoints' primary keys in ``_src``/``_dst``, and every
row carries ``_seq``, its load order. The SQL is SQLite's.

Only what the engine writes is supported: ``MATCH``, ``OPTIONAL MATCH`` (one hop),
``WHERE``, ``RETURN [DISTINCT]``, ``ORDER BY``, ``LIMIT`` and ``NOT EXISTS {}``.
Not supported: ordering by a ``RETURN`` alias, and
a property filter in ``OPTIONAL MATCH``. Anything else raises :class:`Unsupported`: a query that cannot be translated must
fail, not return something that reads as "the filings do not say".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from .buffer import NODE_TABLES, PRIMARY_KEYS, REL_TABLES

__all__ = ["Unsupported", "quote", "translate"]


class Unsupported(ValueError):
    """Cypher outside the supported subset."""


_TOKEN = re.compile(
    r"\s*(?:(?P<string>'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")"
    r"|(?P<number>\d+(?:\.\d+)?)"
    r"|(?P<param>\$\w+)"
    r"|(?P<name>`[^`]*`|[A-Za-z_]\w*)"
    r"|(?P<op><>|<=|>=|->|<-|[=<>()\[\]{}:,.*|+/-]))"
)

_AGGREGATES = {"avg", "count", "max", "min", "sum"}
_FUNCTIONS = {"coalesce", "size", "tolower"}
_ESCAPES = {"\\": "\\", "'": "'", '"': '"', "n": "\n", "t": "\t", "r": "\r"}
_WORDS = {"and", "or", "not", "is", "null", "true", "false"}
_CLAUSES = ("where", "optional", "match", "return", "order", "limit")


@dataclass(frozen=True)
class _Token:
    kind: str
    text: str

    def is_(self, word: str) -> bool:
        return self.kind in ("name", "op") and self.text.lower() == word


def _tokens(text: str) -> list[_Token]:
    found, at, end = [], 0, len(text.rstrip())
    while at < end:
        match = _TOKEN.match(text, at)
        if match is None:
            raise Unsupported(f"cannot read Cypher at: {text[at:at + 40]!r}")
        kind = match.lastgroup
        value = match.group(kind)
        if kind == "name":
            value = value.strip("`")
        found.append(_Token(kind, value))
        at = match.end()
    return found


@dataclass
class _Node:
    alias: str
    label: str | None
    props: dict[str, _Token]


@dataclass
class _Rel:
    alias: str
    label: str | None
    source: _Node
    target: _Node


def quote(name: str) -> str:
    """*name* as a SQL identifier."""
    return '"' + name.replace('"', '""') + '"'


class _Query:
    def __init__(self, cypher: str) -> None:
        self.tokens = _tokens(cypher)
        self.at = 0
        self.nodes: dict[str, _Node] = {}
        self.rels: dict[str, _Rel] = {}
        self.anonymous = 0
        #: ``alias.property`` names read per variable, for the unions of untyped patterns.
        self.reads: dict[str, set[str]] = {}
        for i in range(len(self.tokens) - 2):
            a, dot, b = self.tokens[i:i + 3]
            if a.kind == "name" and dot.is_(".") and b.kind == "name":
                self.reads.setdefault(a.text, set()).add(b.text)

    # -- reading ---------------------------------------------------------
    def peek(self, offset: int = 0) -> _Token | None:
        i = self.at + offset
        return self.tokens[i] if i < len(self.tokens) else None

    def accept(self, word: str) -> bool:
        token = self.peek()
        if token is not None and token.is_(word):
            self.at += 1
            return True
        return False

    def expect(self, word: str) -> None:
        if not self.accept(word):
            token = self.peek()
            raise Unsupported(f"expected {word!r}, found {token.text if token else 'the end'!r}")

    def take(self) -> _Token:
        token = self.peek()
        if token is None:
            raise Unsupported("the query ends early")
        self.at += 1
        return token

    # -- patterns --------------------------------------------------------
    def _name(self) -> str:
        self.anonymous += 1
        return f"_a{self.anonymous}"

    def node(self) -> _Node:
        self.expect("(")
        alias = self.take().text if self.peek().kind == "name" else None
        label = self.take().text if self.accept(":") else None
        props: dict[str, _Token] = {}
        if self.accept("{"):
            while True:
                key = self.take().text
                self.expect(":")
                props[key] = self.take()
                if not self.accept(","):
                    break
            self.expect("}")
        self.expect(")")
        if label is not None and label not in NODE_TABLES:
            raise Unsupported(f"no node table {label!r}")
        if alias in self.nodes:
            if props or label not in (None, self.nodes[alias].label):
                raise Unsupported(f"{alias!r} is described twice")
            return self.nodes[alias]
        node = _Node(alias or self._name(), label, props)
        self.nodes[node.alias] = node
        return node

    def pattern(self) -> tuple[list[_Node], list[_Rel]]:
        nodes, rels = [self.node()], []
        while True:
            if self.accept("-"):
                backwards = False
            elif self.accept("<-"):
                backwards = True
            else:
                return nodes, rels
            alias = label = None
            if self.accept("["):
                alias = self.take().text if self.peek().kind == "name" else None
                label = self.take().text if self.accept(":") else None
                self.expect("]")
            if label is not None and label not in REL_TABLES:
                raise Unsupported(f"no relationship table {label!r}")
            self.expect("-" if backwards else "->")
            nodes.append(self.node())
            source, target = (nodes[-1], nodes[-2]) if backwards else (nodes[-2], nodes[-1])
            if label is not None:
                for node, end in ((source, REL_TABLES[label][0]), (target, REL_TABLES[label][1])):
                    if node.label not in (None, end):
                        raise Unsupported(f"{label} does not connect {node.label}")
                    node.label = end
            rel = _Rel(alias or self._name(), label, source, target)
            self.rels[rel.alias] = rel
            rels.append(rel)

    # -- tables ----------------------------------------------------------
    def _candidates(self, rel: _Rel) -> list[str]:
        """The relationship tables an untyped ``[r]`` can stand for."""
        names = [name for name, (source, target, _) in REL_TABLES.items()
                 if rel.source.label in (None, source) and rel.target.label in (None, target)]
        if rel.source.label is None or not names:
            raise Unsupported("an untyped relationship needs a labelled source node")
        return names

    def rel_table(self, rel: _Rel) -> str:
        if rel.label is not None:
            return f"{quote(rel.label)} AS {quote(rel.alias)}"
        parts = []
        for name in self._candidates(rel):
            columns = ["_src", "_dst", "_seq", f"'{REL_TABLES[name][1]}' AS _label"]
            columns += [quote(p) if p in REL_TABLES[name][2] else f"NULL AS {quote(p)}"
                        for p in sorted(self.reads.get(rel.alias, ()))]
            parts.append(f"SELECT {', '.join(columns)} FROM {quote(name)}")
        return f"({' UNION ALL '.join(parts)}) AS {quote(rel.alias)}"

    def node_table(self, node: _Node) -> str:
        if node.label is not None:
            return f"{quote(node.label)} AS {quote(node.alias)}"
        incoming = [rel for rel in self.rels.values() if rel.target is node and rel.label is None]
        if not incoming:
            raise Unsupported("a node without a label must be the target of a relationship")
        wanted = sorted(self.reads.get(node.alias, ()))
        parts = []
        for label in dict.fromkeys(REL_TABLES[n][1] for n in self._candidates(incoming[0])):
            columns = [f"'{label}' AS _label", f"{quote(PRIMARY_KEYS[label])} AS _pk", "_seq"]
            columns += [quote(p) if p in NODE_TABLES[label] else f"NULL AS {quote(p)}" for p in wanted]
            parts.append(f"SELECT {', '.join(columns)} FROM {quote(label)}")
        return f"({' UNION ALL '.join(parts)}) AS {quote(node.alias)}"

    def joins(self, rel: _Rel) -> list[str]:
        edge = quote(rel.alias)
        conditions = []
        for node, column in ((rel.source, "_src"), (rel.target, "_dst")):
            key = PRIMARY_KEYS[node.label] if node.label else "_pk"
            conditions.append(f"{edge}.{column} = {quote(node.alias)}.{quote(key)}")
        if rel.target.label is None:
            conditions.append(f"{edge}._label = {quote(rel.target.alias)}._label")
        return conditions

    def property_filters(self, node: _Node) -> list[str]:
        return [f"{self.column(node.alias, key)} = {self.value(token)}" for key, token in node.props.items()]

    # -- expressions -----------------------------------------------------
    def column(self, alias: str, prop: str) -> str:
        if alias in self.nodes:
            label = self.nodes[alias].label
            columns = NODE_TABLES[label] if label else None
        elif alias in self.rels:
            label = self.rels[alias].label
            columns = REL_TABLES[label][2] if label else None
        else:
            raise Unsupported(f"unknown variable {alias!r}")
        if columns is not None and prop not in columns:
            raise Unsupported(f"{label} has no property {prop!r}")
        return f"{quote(alias)}.{quote(prop)}"

    def value(self, token: _Token) -> str:
        if token.kind == "param":
            return f":{token.text[1:]}"
        if token.kind == "number":
            return token.text
        if token.kind == "string":
            def unescape(match: re.Match[str]) -> str:
                if match.group(1) not in _ESCAPES:
                    raise Unsupported(f"unsupported escape {match.group(0)!r}")
                return _ESCAPES[match.group(1)]

            inner = re.sub(r"\\(.)", unescape, token.text[1:-1], flags=re.DOTALL)
            return "'" + inner.replace("'", "''") + "'"
        if token.is_("null") or token.is_("true") or token.is_("false"):
            return token.text.upper()
        raise Unsupported(f"expected a value, found {token.text!r}")

    def operand(self) -> str:
        token = self.take()
        name = token.text.lower()
        if token.kind == "name" and self.peek() is not None and self.peek().is_("("):
            self.expect("(")
            if name == "count" and self.accept("*"):
                self.expect(")")
                return "count(*)"
            if name == "count" and self.peek().is_("distinct") and self.peek(1).text in (*self.nodes, *self.rels) and self.peek(2).is_(")"):
                self.at += 1
                alias = self.take().text
                self.expect(")")
                return f"count(DISTINCT {quote(alias)}._seq)"
            if name == "count" and self.peek().text in (*self.nodes, *self.rels) and self.peek(1).is_(")"):
                alias = self.take().text
                self.expect(")")
                return f"count({quote(alias)}._seq)"
            if name not in _AGGREGATES and name not in _FUNCTIONS:
                raise Unsupported(f"unsupported function {token.text!r}")
            distinct = "DISTINCT " if name in _AGGREGATES and self.accept("distinct") else ""
            arguments = [distinct + self.expression()]
            while self.accept(","):
                arguments.append(self.expression())
            self.expect(")")
            if name == "tolower":
                return f"pylower({arguments[0]})"  # SQLite's lower() is ASCII only
            return f"{'length' if name == 'size' else name}({', '.join(arguments)})"
        if token.kind == "name" and self.accept("."):
            return self.column(token.text, self.take().text)
        if token.kind == "name" and name not in _WORDS:
            raise Unsupported(f"unsupported word {token.text!r}")
        return self.value(token)

    def expression(self) -> str:
        """A boolean or value expression, up to a ``,``, ``)`` or clause keyword."""
        parts: list[str] = []
        while True:
            token = self.peek()
            if token is None or token.is_(",") or token.is_(")") or token.is_("}") or any(
                    token.is_(word) for word in (*_CLAUSES, "as", "asc", "desc")):
                break
            if self.accept("("):
                parts.append(f"({self.expression()})")
                self.expect(")")
            elif self.accept("not"):
                parts.append("NOT")
            elif self.accept("exists"):
                parts.append(self.exists())
            elif token.is_("and") or token.is_("or") or token.is_("is"):
                parts.append(self.take().text.upper())
            elif token.kind == "op" and token.text in ("=", "<>", "<", ">", "<=", ">=", "+", "-", "*", "/"):
                parts.append(self.take().text)
            elif self.accept("in"):
                parts[-1] = self.membership(parts[-1])
            elif self.accept("contains"):
                parts[-1] = f"instr({parts[-1]}, {self.operand()}) > 0"
            elif self.accept("starts"):
                self.expect("with")
                parts[-1] = f"instr({parts[-1]}, {self.operand()}) = 1"
            else:
                parts.append(self.operand())
        if not parts:
            raise Unsupported("empty expression")
        return " ".join(parts)

    def membership(self, left: str) -> str:
        if not self.accept("["):
            return f"{left} IN (SELECT value FROM json_each({self.value(self.take())}))"
        items = [self.value(self.take())]
        while self.accept(","):
            items.append(self.value(self.take()))
        self.expect("]")
        return f"{left} IN ({', '.join(items)})"

    def exists(self) -> str:
        self.expect("{")
        self.expect("match")
        outer = set(self.nodes)
        nodes, rels = self.pattern()
        inner = [n for n in nodes if n.alias not in outer]
        tables = [self.node_table(n) for n in inner] + [self.rel_table(r) for r in rels]
        where = [c for r in rels for c in self.joins(r)] + [c for n in inner for c in self.property_filters(n)]
        self.expect("}")
        for node in inner:
            del self.nodes[node.alias]
        return f"EXISTS (SELECT 1 FROM {', '.join(tables)} WHERE {' AND '.join(where) or 'TRUE'})"

    # -- the statement ---------------------------------------------------
    def sql(self) -> str:
        self.expect("match")
        patterns = [self.pattern()]
        while self.accept(","):
            patterns.append(self.pattern())
        nodes = list({n.alias: n for found, _ in patterns for n in found}.values())
        rels = [r for _, found in patterns for r in found]
        tables = [self.node_table(n) for n in nodes] + [self.rel_table(r) for r in rels]
        where = [c for r in rels for c in self.joins(r)] + [c for n in nodes for c in self.property_filters(n)]
        if self.accept("where"):
            where.append(f"({self.expression()})")
        order_by = [f"{quote(item.alias)}._seq" for item in (*nodes, *rels)]

        source = ", ".join(tables)
        if self.accept("optional"):
            self.expect("match")
            known = set(self.nodes)
            found, hop = self.pattern()
            new = [n for n in found if n.alias not in known]
            if len(hop) != 1 or len(new) != 1 or new[0] is not hop[0].target or new[0].props:
                raise Unsupported("OPTIONAL MATCH supports one hop to a new node")
            # CROSS JOIN, not commas: the LEFT JOIN condition must see every earlier table.
            source = " CROSS JOIN ".join(tables)
            to_source, to_target = self.joins(hop[0])
            source += (f" LEFT JOIN ({self.rel_table(hop[0])} JOIN {self.node_table(new[0])}"
                       f" ON {to_target}) ON {to_source}")
            order_by += [f"{quote(new[0].alias)}._seq", f"{quote(hop[0].alias)}._seq"]

        self.expect("return")
        distinct = self.accept("distinct")
        items, grouped, aggregated = [], [], False
        while True:
            start = self.at
            item = self.expression()
            if any(t.kind == "name" and t.text.lower() in _AGGREGATES for t in self.tokens[start:self.at]):
                aggregated = True
            else:
                grouped.append(str(len(items) + 1))
            if self.accept("as"):
                item += f" AS {quote(self.take().text)}"
            items.append(item)
            if not self.accept(","):
                break

        order: list[str] = []
        if self.accept("order"):
            self.expect("by")
            while True:
                key = self.expression()
                # Nulls sort as the largest value, as the engine expects.
                direction = " DESC NULLS FIRST" if self.accept("desc") else ""
                if not direction:
                    self.accept("asc")
                    direction = " NULLS LAST"
                if key != "NULL":  # a property this schema lacks; SQL rejects ordering by a constant
                    order.append(key + direction)
                if not self.accept(","):
                    break
        limit = f" LIMIT {self.value(self.take())}" if self.accept("limit") else ""
        if self.peek() is not None:
            raise Unsupported(f"unsupported clause at {self.peek().text!r}")

        sql = f"SELECT {', '.join(items)} FROM {source}"
        if where:
            sql += f" WHERE {' AND '.join(where)}"
        # Load order is the tie-break, so a query always returns rows the same way.
        if distinct or aggregated:
            if grouped:
                sql += f" GROUP BY {', '.join(grouped)}"
                order += [f"min({column})" for column in order_by]
        else:
            order += order_by
        if order:
            sql += f" ORDER BY {', '.join(order)}"
        return sql + limit


@lru_cache(maxsize=512)
def translate(cypher: str) -> str:
    """SQL with ``:name`` placeholders for the Cypher ``$name`` parameters."""
    cypher = re.sub(r"\blist_contains\(\s*(\$\w+)\s*,\s*(\w+\.\w+)\s*\)", r"\2 IN \1", cypher)
    cypher = re.sub(r"\bdate\(\s*('[^']*'|\$\w+)\s*\)", r"\1", cypher)
    cypher = re.sub(r"\blower\(", "toLower(", cypher)
    try:
        return _Query(cypher).sql()
    except (AttributeError, IndexError) as exc:  # ran off the end of the tokens
        raise Unsupported(f"cannot translate: {cypher[:80]!r}") from exc
