"""Read access to the graph: schema translation, connection pool, queries.

The graph is stored in HydraDB (:mod:`sandbox_engine.hydra_graph`). It is copied
into memory when opened and queried there with Cypher (:mod:`sandbox_engine.memory_graph`).
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any
from .buffer import NODE_TABLES, REL_TABLES
from .retrieval import (  # noqa: F401  (re-exported: callers and tests import these from here)
    Retrieval, Retriever, _bound_metric_periods, _is_overview_question, _names_issuer,
    _owned_risk_ids, _period_label, _prune_filings, _segment_name_matches,
    _wants_section_index, merge_edges, merge_nodes, retriever_for,
)
from .shutdown import (
    DatabaseSealed,
    is_mutation,
)
from . import env_settings
from . import hydra_graph
from . import memory_graph
from . import llm_client

log = logging.getLogger("graphrag_ui")


class GraphError(RuntimeError):
    """The graph could not be read. Never to be shown as "no data"."""


class GraphBusy(GraphError):
    """No graph connection came free in time."""


# ── Schema translation ────────────────────────────────────────────────────────
#
# This UI's Cypher was written against the blueprint schema. The pipeline
# (`python -m sandbox_engine`) builds a graph with a different, smaller schema.
# A fresh clone can only produce the latter, because the databases are build
# artefacts -- so a UI that spoke only the blueprint dialect served a graph
# where every entity query raised "Cannot find property legal_name" and the page
# rendered blank; the engine stores the column as ``name`` and queries now use it.
#
# Rather than maintain two copies of every query, queries are written once in
# blueprint terms and translated per database. Properties with no counterpart
# map to the literal NULL, which preserves the arity of a RETURN list and so
# keeps positional unpacking correct -- dropping the column instead would
# silently shift every later value.
_BLUEPRINT_TO_ENGINE = {
    # node tables
    "FinancialMetric": "MetricFact",
    "DisclosureEvent": "Event",
    "DocumentChunk": "NarrativeChunk",
    # relationship tables
    "DISAGGREGATED_BY": "HAS_SEGMENT",
    "CONTAINS_CHUNK": "HAS_CHUNK",
}

#: Blueprint property -> engine property. A property missing from this map
#: keeps its name. The ones the engine dropped entirely are not listed here:
#: :func:`translate_for_engine` detects those from the real column lists, which
#: is what lets ``period_type`` survive as ``period`` on HAS_SEGMENT while
#: becoming a null on REPORTS_METRIC, a table that has no such column.
_PROP_RENAME = {
    "legal_name": "name",
    "accession_number": "id",
    "period_end_date": "filing_date",
    "metric_id": "id",
    "statement_type": "statement_category",
    "segment_id": "name",
    "dimension_name": "name",
    "dimension_type": "segment_type",
    "event_id": "id",
    "account_class": "statement_category",
    "period_type": "period",
    "document_text": "text",
    "chunk_type": "section",
}


_REL_BIND_RE = re.compile(r"\[\s*(?:(\w+)\s*)?:\s*(\w+)")
_NODE_BIND_RE = re.compile(r"\(\s*(?:(\w+)\s*)?:\s*(\w+)(?:\s*\{[^}]*\})?\s*\)")
#: Blueprint properties that keep their own name whenever the bound engine
#: table really has that column, and fall back to the rename only on graphs
#: that lack it. ``Filing.period_end_date`` is the case that matters: renaming
#: it to ``filing_date`` made every fiscal-year filter compare the *filing* date
#: with the fiscal-year range, so AAPL's FY2025 10-K (period ended 2025-09-27,
#: filed 2025-10-31) fell outside FY2025 and every annual figure dropped out
#: of retrieval. ``accession_number`` is deliberately absent: ``Filing.id`` and
#: ``Filing.accession_number`` hold different values and the edges key on id.
_PREFER_NATIVE = frozenset({"period_end_date"})

_ACCESSOR_RE = re.compile(r"\b(\w+)\.(\w+)\b")
_TABLE_RENAME_RE = re.compile(
    r"\b(" + "|".join(sorted(_BLUEPRINT_TO_ENGINE, key=len, reverse=True)) + r")\b"
)


def _bindings(cypher: str) -> dict[str, tuple[str, bool]]:
    """Map each pattern variable to its ``(blueprint_table, is_relationship)``."""
    found: dict[str, tuple[str, bool]] = {}
    for m in _REL_BIND_RE.finditer(cypher):
        found[m.group(1) or ""] = (m.group(2), True)
    for m in _NODE_BIND_RE.finditer(cypher):
        found[m.group(1) or ""] = (m.group(2), False)
    return found


def _engine_columns(table: str, is_relationship: bool) -> set[str]:
    """Columns of *table* after renaming, or an empty set when unrecognised."""
    name = _BLUEPRINT_TO_ENGINE.get(table, table)
    if is_relationship:
        spec = REL_TABLES.get(name)
        return set(spec[2]) if spec else set()
    return set(NODE_TABLES.get(name, ()))


def translate_for_engine(cypher: str) -> str:
    """Rewrite blueprint-schema Cypher into engine-schema Cypher.

    A blanket search-and-replace over property names gets two things wrong, and
    both surface as parser errors rather than as nulls -- which is why serving a
    rebuilt graph raised "Cannot find property" on entity queries and
    "Invalid input <x.NULL>" on the retrieval queries:

    * It rewrites the *output* name too, so ``r.scale AS scale`` became
      ``r.NULL AS NULL``, and ``AS NULL`` is not a legal projection item.
    * It leaves the accessor prefix behind, so mapping ``scale`` to the literal
      ``NULL`` turned ``x.scale`` into ``x.NULL`` -- a property read on a
      constant, which does not parse at all.

    So properties are only rewritten in ``alias.property`` position, where the
    pattern variables are known, and one the target table has no column for
    becomes the bare ``NULL`` literal. That preserves the arity of a RETURN
    list, so the positional unpacking at each call site still lines up.
    """
    bindings = _bindings(cypher)

    def rewrite(m: re.Match[str]) -> str:
        alias, prop = m.group(1), m.group(2)
        binding = bindings.get(alias)
        if binding is None:
            return m.group(0)
        table, is_relationship = binding
        columns = _engine_columns(table, is_relationship)
        if prop in _PREFER_NATIVE and prop in columns:
            return m.group(0)
        renamed = _PROP_RENAME.get(prop, prop)
        if renamed in columns:
            return f"{alias}.{renamed}"
        return "NULL"

    cypher = _ACCESSOR_RE.sub(rewrite, cypher)
    return _TABLE_RENAME_RE.sub(lambda m: _BLUEPRINT_TO_ENGINE[m.group(1)], cypher)


def detect_schema(kg_execute) -> str:
    """``"blueprint"`` or ``"engine"``, decided by which table actually exists.

    Probing the schema rather than trusting the filename means a rebuild that
    produces either shape is served correctly without configuration.
    """
    for query, schema in (
        ("MATCH (m:FinancialMetric) RETURN count(m)", "blueprint"),
        ("MATCH (m:MetricFact) RETURN count(m)", "engine"),
    ):
        try:
            kg_execute(query)
            return schema
        except Exception:
            continue
    return "blueprint"


def graph_target() -> Path | hydra_graph.HydraTarget:
    """Where the graph is: HydraDB, unless ``FINGRAPH_GRAPH_FILE`` names a graph file."""
    named = env_settings.setting("FINGRAPH_GRAPH_FILE")
    return Path(named) if named else hydra_graph.selected()


def resolve_db_path() -> Path | hydra_graph.HydraTarget | None:
    """The graph to serve, or ``None`` for a named graph file that is not there."""
    target = graph_target()
    return None if isinstance(target, Path) and not target.is_file() else target


def load_graph(source: Any, target: Path | hydra_graph.HydraTarget) -> dict[str, Any]:
    """Add rows (a ``StageBuffer`` or rows per table) to *target*; stored rows are left alone."""
    if isinstance(target, hydra_graph.HydraTarget):
        return hydra_graph.load(source, target)
    return memory_graph.load_file(source, target)


# ---------------------------------------------------------------------------
# 5 Canned Cypher reports available at /api/reports
# ---------------------------------------------------------------------------

CANNED_REPORTS: list[dict] = [
    {
        "id":          "report_net_sales_by_company",
        "title":       "Net Sales by Company (all filings)",
        "description": "Highest reported Net Sales value per company across all filings in the graph.",
        "cypher": """
MATCH (c:Company)-[:SUBMITTED]->(f:Filing)-[r:REPORTS_METRIC]->(m:FinancialMetric)
WHERE coalesce(m.fact_origin, '') <> 'xbrl'
  AND (m.canonical_name CONTAINS 'Net Sales'
    OR m.canonical_name CONTAINS 'Revenue')
RETURN c.ticker        AS ticker,
       c.name          AS company,
       f.form_type     AS form,
       f.fiscal_year   AS fiscal_year,
       f.fiscal_period AS period,
       m.canonical_name AS metric,
       r.value          AS value,
       r.scale          AS scale,
       r.currency       AS currency
ORDER BY c.ticker, r.value DESC
""",
        "columns": ["ticker", "company", "form", "fiscal_year", "period",
                    "metric", "value", "scale", "currency"],
    },
    {
        "id":          "report_profitability",
        "title":       "Profitability Metrics (Gross / Operating / Net Income)",
        "description": "Gross Profit, Operating Income, and Net Income for every filing in the graph.",
        "cypher": """
MATCH (c:Company)-[:SUBMITTED]->(f:Filing)-[r:REPORTS_METRIC]->(m:FinancialMetric)
WHERE coalesce(m.fact_origin, '') <> 'xbrl' AND m.account_class IN ['profit']
RETURN c.ticker        AS ticker,
       f.form_type     AS form,
       f.fiscal_year   AS fiscal_year,
       f.fiscal_period AS period,
       m.canonical_name AS metric,
       r.value          AS value,
       r.scale          AS scale,
       r.currency       AS currency
ORDER BY c.ticker, f.fiscal_year DESC, m.canonical_name
""",
        "columns": ["ticker", "form", "fiscal_year", "period",
                    "metric", "value", "scale", "currency"],
    },
    {
        "id":          "report_segment_breakdown",
        "title":       "Revenue Segment Breakdown",
        "description": "Net Sales disaggregated by product and geographic segments for all companies.",
        "cypher": """
MATCH (m:FinancialMetric)-[d:DISAGGREGATED_BY]->(s:Segment)
WHERE m.canonical_name CONTAINS 'Net Sales'
RETURN m.canonical_name  AS metric,
       s.dimension_name  AS segment,
       s.dimension_type  AS type,
       d.value           AS value,
       d.scale           AS scale,
       d.fiscal_year     AS fiscal_year,
       d.fiscal_period   AS period
ORDER BY d.fiscal_year DESC, d.value DESC
""",
        "columns": ["metric", "segment", "type", "value", "scale",
                    "fiscal_year", "period"],
    },
    {
        "id":          "report_balance_sheet",
        "title":       "Balance Sheet Snapshot (Assets, Liabilities, Equity)",
        "description": "Total Assets, Total Liabilities, and Stockholders Equity across all companies.",
        "cypher": """
MATCH (c:Company)-[:SUBMITTED]->(f:Filing)-[r:REPORTS_METRIC]->(m:FinancialMetric)
WHERE coalesce(m.fact_origin, '') <> 'xbrl'
  AND m.account_class IN ['asset', 'liability', 'equity']
  AND (m.canonical_name CONTAINS 'Total Assets'
    OR m.canonical_name CONTAINS 'Total Liabilities'
    OR m.canonical_name CONTAINS 'Stockholders')
RETURN c.ticker        AS ticker,
       f.fiscal_year   AS fiscal_year,
       f.fiscal_period AS period,
       m.canonical_name AS metric,
       r.value          AS value,
       r.scale          AS scale,
       r.currency       AS currency
ORDER BY c.ticker, f.fiscal_year DESC, m.canonical_name
""",
        "columns": ["ticker", "fiscal_year", "period", "metric",
                    "value", "scale", "currency"],
    },
    {
        "id":          "report_cash_flow",
        "title":       "Cash Flow Summary (Operating / CapEx / Free Cash Flow)",
        "description": "Operating Cash Flow, Capital Expenditures, and Free Cash Flow across all filings.",
        "cypher": """
MATCH (c:Company)-[:SUBMITTED]->(f:Filing)-[r:REPORTS_METRIC]->(m:FinancialMetric)
WHERE coalesce(m.fact_origin, '') <> 'xbrl' AND m.statement_type = 'cash_flow'
RETURN c.ticker        AS ticker,
       f.fiscal_year   AS fiscal_year,
       f.fiscal_period AS period,
       m.canonical_name AS metric,
       r.value          AS value,
       r.scale          AS scale,
       r.currency       AS currency
ORDER BY c.ticker, f.fiscal_year DESC, m.canonical_name
""",
        "columns": ["ticker", "fiscal_year", "period", "metric",
                    "value", "scale", "currency"],
    },
]


def run_report(kg: KnowledgeGraph, report_id: str) -> dict:
    """Execute a canned report and return rows + metadata."""
    rpt = next((r for r in CANNED_REPORTS if r["id"] == report_id), None)
    if rpt is None:
        return {"error": f"Unknown report: {report_id}"}
    rows = kg.execute(rpt["cypher"])
    return {
        "id":          rpt["id"],
        "title":       rpt["title"],
        "description": rpt["description"],
        "columns":     rpt["columns"],
        "rows":        rows,
        "row_count":   len(rows),
    }

#: Seconds a readiness probe waits for a free connection before giving up. The
#: probe is on a load balancer's poll interval, so it has to be able to answer
#: "busy" quickly; waiting behind a slow question to then say the same thing
#: only delays the balancer's decision.
READINESS_LOCK_TIMEOUT = 1.0

#: How many graph queries may run at once. Reads are the bulk of a question --
#: routing, seeding and evidence are about twenty statements -- and they were
#: previously serialised behind one connection, which capped the whole server at
#: one question at a time no matter how many requests were in flight. Measured
#: on this graph, that lock was 94.7% of wall clock while the model call was
#: under 11%.
#:
#: Small on purpose: it bounds concurrent statements, and each takes about a
#: millisecond on the in-memory copy.
GRAPH_QUERY_SLOTS = env_settings.number("GRAPH_QUERY_SLOTS", 4)

#: Seconds one statement may run, and seconds a query waits for a free
#: connection. Without both, a few stuck statements hold every slot and every
#: later request hangs. The slowest statement on the sample graph takes 10 ms.
GRAPH_QUERY_TIMEOUT = env_settings.number("GRAPH_QUERY_TIMEOUT", 15.0)
GRAPH_QUERY_WAIT = env_settings.number("GRAPH_QUERY_WAIT", 10.0)


# ── Database Layer ────────────────────────────────────────────────────────────

class _Slot:
    """One pool slot over the shared in-memory graph."""

    def __init__(self, database: memory_graph.Database) -> None:
        self.execute = database.execute

    def close(self) -> None:
        """The graph is closed by its owner, not by a slot."""


class ConnectionPool:
    """A bounded set of connections handed out one query at a time.

    ``acquire`` with a timeout is what lets readiness answer "busy" instead of
    queueing behind slow questions.
    """

    def __init__(self, database: Any, max_size: int, connect: Any = None) -> None:
        self._connect = connect or (lambda: _Slot(database))
        self._max_size = max(1, int(max_size))
        self._condition = threading.Condition()
        self._idle: list[Any] = []
        self._made = 0
        self._closed = False

    @property
    def max_size(self) -> int:
        return self._max_size

    @property
    def in_use(self) -> int:
        """Connections currently checked out. For tests and diagnostics."""
        with self._condition:
            return self._made - len(self._idle)

    def acquire(self, timeout: float | None = None) -> Any | None:
        """Check out a connection, or return ``None`` if none frees up in time.

        ``timeout=None`` waits indefinitely; :meth:`slot` never asks for that.
        """
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        with self._condition:
            while True:
                if self._closed:
                    raise RuntimeError("graph pool is closed")
                if self._idle:
                    return self._idle.pop()
                if self._made < self._max_size:
                    self._made += 1
                    break
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return None
                self._condition.wait(remaining if remaining is not None else 0.25)
        # Opening a connection runs initialisation work, so it happens outside
        # the condition. A failure has to give the slot back, or a transient
        # error would permanently shrink the pool.
        try:
            return self._connect()
        except Exception:
            with self._condition:
                self._made -= 1
                self._condition.notify()
            raise

    def release(self, connection: Any) -> None:
        with self._condition:
            self._idle.append(connection)
            self._condition.notify()

    def discard(self, connection: Any) -> None:
        """Retire a connection that failed, so it is not handed out again."""
        with self._condition:
            self._made -= 1
            self._condition.notify()
        try:
            connection.close()
        except Exception:
            log.debug("discarding a failed graph connection", exc_info=True)

    def close(self) -> None:
        with self._condition:
            self._closed = True
            idle, self._idle = self._idle, []
            self._condition.notify_all()
        for connection in idle:
            try:
                connection.close()
            except Exception:
                log.debug("error closing a pooled graph connection", exc_info=True)

    @contextlib.contextmanager
    def slot(self, timeout: float | None = None):
        """Borrow a connection for one query, closing it if it turns out broken.

        Raises :class:`GraphBusy` after ``GRAPH_QUERY_WAIT`` (or *timeout*).
        """
        wait = GRAPH_QUERY_WAIT if timeout is None else timeout
        connection = self.acquire(timeout=wait)
        if connection is None:
            raise GraphBusy(f"no graph connection came free in {wait:g}s")
        healthy = True
        try:
            yield connection
        except Exception:
            healthy = False
            raise
        finally:
            if healthy:
                self.release(connection)
            else:
                self.discard(connection)


class KnowledgeGraph:
    def __init__(self, db_path: Path | hydra_graph.HydraTarget, read_only: bool = True):
        """Open the HydraDB graph, or a graph file written by ``memory_graph``."""
        #: Set by begin_shutdown(); see that method for why a read-only server
        #: needs a write guard at all.
        self.sealed = False
        self.read_only = read_only
        self._inode: int | None = None
        self._version = ""
        if isinstance(db_path, hydra_graph.HydraTarget):
            self.path: Any = db_path
            with hydra_graph.connect(db_path) as connection:
                self._version = hydra_graph.version(connection)
                if not self._version:
                    raise memory_graph.Unavailable(
                        f"no graph in {db_path}. Build one: python -m sandbox_engine --reset")
                self.db = memory_graph.Database(hydra_graph.dump(connection), GRAPH_QUERY_TIMEOUT)
        else:
            self.path = Path(db_path)
            self.db = memory_graph.Database(self.path, GRAPH_QUERY_TIMEOUT)
            self._inode = os.stat(self.path).st_ino
        self.pool = ConnectionPool(self.db, GRAPH_QUERY_SLOTS)
        self.schema = detect_schema(self._raw_execute)

    def close(self):
        self.pool.close()
        self.db.close()

    def begin_shutdown(self) -> None:
        """Seal the handle: no new statement may change the database.

        The UI opens read-only by default and none of its request handlers
        writes, so this refuses nothing today. It is here because the
        ``--read-write`` flag exists: a server opened that way holds the
        authoritative file, and a mutation arriving *after* the drain started
        would be committed by a process that is on its way out. Refusing at
        ``execute`` covers every query in the process, including any a future
        handler adds, without each call site having to remember.
        """
        self.sealed = True

    def probe_freshness(self) -> tuple[bool, str]:
        """Whether the stored graph is still the one this handle copied.

        ``probe_read`` answers "can this handle query", which an out-of-date copy
        still passes. A load into HydraDB changes the graph's version; a rebuilt
        graph file has a new inode. Restarting the server picks up either.
        """
        if isinstance(self.path, hydra_graph.HydraTarget):
            try:
                with hydra_graph.connect(self.path) as connection:
                    current = hydra_graph.version(connection)
            except Exception as exc:  # noqa: BLE001 - the served copy still answers
                log.warning("could not check the stored graph: %s", type(exc).__name__)
                return True, "unchecked"
            return (True, "current") if current == self._version else (False, "replaced_in_store")
        try:
            current_inode = os.stat(self.path).st_ino
        except OSError:
            return False, "missing_on_disk"
        if current_inode != self._inode:
            return False, "replaced_on_disk"
        return True, "current"

    def probe_schema(self, timeout: float = READINESS_LOCK_TIMEOUT) -> tuple[bool, str]:
        """Whether every table this graph is served from can be read."""
        if getattr(self, "_schema_complete", False):
            return True, "complete"
        # A blueprint-schema graph has its own tables; detect_schema also falls
        # back to "blueprint" when it recognises neither, so look for one.
        tables = ((*NODE_TABLES, *REL_TABLES) if self.schema == "engine" else ("FinancialMetric",))
        try:
            connection = self.pool.acquire(timeout=max(0.0, timeout))
        except Exception as exc:
            return False, type(exc).__name__
        if connection is None:
            return False, "busy"
        missing = []
        try:
            for table in tables:
                arrow = f"()-[e:{table}]->()" if table in REL_TABLES else f"(e:{table})"
                try:
                    connection.execute(f"MATCH {arrow} RETURN count(e)", {})
                except Exception:  # noqa: BLE001 - the table cannot be served
                    missing.append(table)
        finally:
            self.pool.release(connection)
        if missing:
            return False, "missing_tables: " + ", ".join(missing)
        self._schema_complete = True
        return True, "complete"

    def probe_read(self, timeout: float = READINESS_LOCK_TIMEOUT) -> tuple[bool, str, float]:
        """Ask this handle one bounded question and report whether it answered.

        Readiness cannot decide "can serve requests" without reading the graph,
        so the check has to be a real query. Three properties keep it from
        turning into load of its own:

        * it borrows a connection from the same pool every other request uses,
          so it cannot open a second handle and open a second connection;
        * it borrows under a deadline, so a fully busy pool yields ``busy``
          rather than a queue -- a balancer needs a fast answer it can act on,
          not a late one. Note this is pool exhaustion, not "some query is
          running": with several slots, ordinary in-flight work no longer makes
          readiness flap, which is what it used to do under any load at all;
        * it is a single ``count`` over one label, which is a metadata lookup
          rather than a scan.

        ``Company`` is the table both schemas name identically, so the probe
        needs no blueprint/engine rewrite and cannot fail merely because the
        graph was rebuilt in the other shape. It never raises: every outcome,
        including a closed handle, comes back as a triple.
        """
        started = time.monotonic()

        def elapsed_ms() -> float:
            return round((time.monotonic() - started) * 1000.0, 3)

        # A closed handle has to report rather than raise: this probe is on an
        # unauthenticated readiness path, and the caller expects a
        # (readable, detail, ms) triple for every outcome, including "this
        # server already shut down".
        try:
            connection = self.pool.acquire(timeout=max(0.0, timeout))
        except Exception as exc:
            return False, type(exc).__name__, elapsed_ms()
        if connection is None:
            return False, "busy", elapsed_ms()
        try:
            connection.execute("MATCH (n:Company) RETURN count(n)", {})
        except Exception as exc:
            self.pool.discard(connection)
            # The class name is the entire report. The message can carry a
            # filesystem path or a connection string, and readiness is served
            # without authentication.
            log.warning("readiness probe failed: %s", type(exc).__name__)
            return False, type(exc).__name__, elapsed_ms()
        self.pool.release(connection)
        return True, "readable", elapsed_ms()

    def _raw_execute(self, cypher: str, params: dict | None = None) -> list[list[Any]]:
        try:
            with self.pool.slot() as connection:
                res = connection.execute(cypher, params or {})
                return [list(r) for r in res.get_all()]
        except GraphError:
            raise
        except Exception as exc:
            raise GraphError(f"graph read failed: {exc}") from exc

    def execute(self, cypher: str, params: dict | None = None) -> list[list[Any]]:
        """Run *cypher*, translating it first if this is an engine-schema graph.

        Every query in this module is written in blueprint terms. On an
        engine-schema database they are rewritten here, so the rest of the file
        -- and the canned reports -- need no schema awareness at all.

        This is also the only place a query enters the graph from a request, so
        it is where the drain's write seal is enforced. Reads keep working: an
        in-flight request has to be allowed to finish, which is the whole point
        of draining rather than killing.
        """
        if self.sealed and is_mutation(cypher):
            raise DatabaseSealed(
                "refusing to write: this graph was sealed when the server "
                "began shutting down"
            )
        if self.schema == "engine":
            cypher = translate_for_engine(cypher)
        return self._raw_execute(cypher, params)

    def has_company(self, ticker: str) -> bool:
        """Check if a company with the given ticker exists in the graph."""
        if not ticker:
            return False
        rows = self.execute(
            "MATCH (c:Company {ticker: $ticker}) RETURN c.ticker LIMIT 1",
            {"ticker": ticker.strip().upper()},
        )
        return len(rows) > 0

    def stats(self) -> dict[str, Any]:
        state = llm_client.get_backends().resolve()
        node_tables = ["Company", "Filing", "FinancialMetric", "Segment", "DisclosureEvent", "DocumentChunk"]
        rel_tables = ["SUBMITTED", "REPORTS_METRIC", "DISAGGREGATED_BY", "DISCLOSES_EVENT", "CONTAINS_CHUNK"]
        counts = {t: self.execute(f"MATCH (n:{t}) RETURN count(n)")[0][0] for t in node_tables}
        rel_counts = {r: self.execute(f"MATCH ()-[x:{r}]->() RETURN count(x)")[0][0] for r in rel_tables}
        total_nodes = sum(counts.values())
        total_rels = sum(rel_counts.values())
        entity_types = [(t, counts[t]) for t in node_tables if counts[t] > 0]
        return {
            "nodes": total_nodes,
            "edges": total_rels,
            "table_counts": counts,
            "rel_counts": rel_counts,
            "entity_types": entity_types,
            "schema": self.schema,
            "rag_model": state["model"],
            "rag_backend": state["backend"],
            "rag_reason": state["reason"],
            "rag_needs_input": state["backend"] == "none",
            "rag_key_source": state["key_source"],
            "rag_stored_key_rejected": state["stored_key_rejected"],
            "rag_ollama_reachable": state["ollama_reachable"],
            "rag_ollama_models": state["ollama_models"],
            "rag_forced": state["forced"],
        }

    def all_entities(self, query: str = "", limit: int = 500) -> list[dict[str, Any]]:
        q = query.lower().strip()
        entities = []

        # 1. Company
        for r in self.execute("MATCH (c:Company) RETURN c.ticker, c.name"):
            tid, name = r[0], r[1]
            if not q or q in tid.lower() or q in name.lower() or q in "company":
                # The ticker is the id and the only thing that distinguishes two
                # issuers sharing a legal name, so it doubles as the label hint.
                entities.append({"id": tid, "name": name, "label_hint": tid, "entity_type": "Company", "description": f"Ticker: {tid}"})

        # 2. Filing
        # A filing's label says nothing about who filed it, so a graph spanning
        # several issuers renders one identical box per issuer's 10-K. Fetch the
        # filer to break the tie.
        filer: dict[str, str] = {}
        for acc, tick in self.execute(
            "MATCH (c:Company)-[:SUBMITTED]->(f:Filing) RETURN f.accession_number, c.ticker"
        ):
            filer[acc] = tick
        for r in self.execute("MATCH (f:Filing) RETURN f.accession_number, f.form_type, f.fiscal_year, f.fiscal_period, f.period_end_date"):
            acc, form, fy, fp, ped = r[0], r[1], r[2], r[3], r[4]
            name = f"{form} FY{fy} ({fp})"
            desc = f"Form {form}, Fiscal Year {fy}, Period {fp}, Period End: {ped}"
            if not q or q in name.lower() or q in form.lower() or q in str(fy) or q in "filing":
                entities.append({"id": acc, "name": name, "label_hint": filer.get(acc, acc), "entity_type": "Filing", "description": desc})

        # 3. Segments
        for r in self.execute("MATCH (s:Segment) RETURN s.segment_id, s.dimension_name, s.dimension_type"):
            sid, name, dtype = r[0], r[1], r[2]
            if not q or q in name.lower() or q in dtype.lower() or q in "segment":
                entities.append({"id": sid, "name": name, "entity_type": "Segment", "description": f"Dimension: {dtype}"})

        # 4. DisclosureEvent
        for r in self.execute("MATCH (e:DisclosureEvent) RETURN e.event_id, e.item_code, e.item_title, e.summary"):
            eid, code, title, summary = r[0], r[1], r[2], r[3]
            name = f"Item {code}: {title.strip()[:40]}"
            if not q or q in name.lower() or q in code.lower() or q in "event":
                entities.append({"id": eid, "name": name, "entity_type": "DisclosureEvent", "description": summary[:120]})

        # 5. FinancialMetric
        for r in self.execute("MATCH (m:FinancialMetric) RETURN m.metric_id, m.canonical_name, m.statement_type"):
            mid, name, stype = r[0], r[1], r[2]
            if not q or q in name.lower() or q in mid.lower() or q in stype.lower() or q in "metric":
                entities.append({"id": mid, "name": name, "entity_type": "FinancialMetric", "description": f"Statement: {stype}"})

        return entities[:limit]

    def neighborhood(self, seed_ids: list[str], hops: int = 2, limit: int = 150) -> dict[str, Any]:
        nodes_dict: dict[str, dict[str, Any]] = {}
        edges: list[dict[str, Any]] = []

        # Use a high limit to capture all entities for accurate BFS traversal.
        # The graph has ~122k nodes; 200k provides headroom.
        all_ents = {e["id"]: e for e in self.all_entities(limit=200000)}

        # Fetch ALL connecting relationships (no seed filtering at query time)
        # Use blueprint schema names; execute() translates for engine schema.
        # Avoid toString() which ``cypher_sql`` does not support; format in Python instead.
        # Do NOT include relation name as string literal in RETURN (translation replaces it).
        # Instead, use query index to determine relation type.
        queries = [
            # SUBMITTED: Company -> Filing
            ("MATCH (a:Company)-[r:SUBMITTED]->(b:Filing) RETURN a.ticker, b.accession_number, 'Submitted filing'", "SUBMITTED"),
            # REPORTS_METRIC: Filing -> Metric (period_code is on Metric node, not the edge)
            ("MATCH (a:Filing)-[r:REPORTS_METRIC]->(b:FinancialMetric) WHERE coalesce(b.fact_origin, '') <> 'xbrl' RETURN a.accession_number, b.metric_id, r.value, r.currency, b.period_code", "REPORTS_METRIC"),
            # DISAGGREGATED_BY: Metric -> Segment (period is on the edge in engine schema)
            ("MATCH (a:FinancialMetric)-[r:DISAGGREGATED_BY]->(b:Segment) RETURN a.metric_id, b.segment_id, r.value, r.period", "DISAGGREGATED_BY"),
            # DISCLOSES_EVENT: Filing -> DisclosureEvent
            ("MATCH (a:Filing)-[r:DISCLOSES_EVENT]->(b:DisclosureEvent) RETURN a.accession_number, b.event_id, 'Discloses event'", "DISCLOSES_EVENT"),
        ]

        seen_edges = set()
        for cql, rel in queries:
            for row in self.execute(cql):
                u, v = row[0], row[1]
                # Build description from relation type and remaining columns
                if rel == "REPORTS_METRIC":
                    value, currency, period = row[2], row[3], row[4]
                    desc = f"Reported: value={value:,.2f} {currency or ''}".rstrip()
                    if period:
                        desc += f", period={period}"
                elif rel == "DISAGGREGATED_BY":
                    value, period = row[2], row[3]
                    desc = f"segment value={value:,.2f}, period {period or 'unstated'}"
                else:
                    desc = row[2] if len(row) > 2 else rel

                if u in all_ents:
                    nodes_dict[u] = all_ents[u]
                if v in all_ents:
                    nodes_dict[v] = all_ents[v]
                edge_key = (u, v, rel)
                if edge_key not in seen_edges:
                    seen_edges.add(edge_key)
                    edges.append({"source": u, "target": v, "relation": rel, "description": desc})

        # If seeds provided, extract k-hop subgraph from seeds
        if seed_ids:
            # Build adjacency from all edges
            adj: dict[str, set[str]] = {}
            for e in edges:
                s, t = e["source"], e["target"]
                adj.setdefault(s, set()).add(t)
                adj.setdefault(t, set()).add(s)

            # BFS from seeds up to hops distance
            keep_nodes = set()
            frontier = set(s for s in seed_ids if s in nodes_dict)
            keep_nodes.update(frontier)
            for _ in range(hops):
                next_frontier = set()
                for n in frontier:
                    for nb in adj.get(n, ()):
                        if nb not in keep_nodes:
                            keep_nodes.add(nb)
                            next_frontier.add(nb)
                frontier = next_frontier
                if not frontier:
                    break

            # Filter nodes and edges to k-hop subgraph
            nodes_dict = {nid: node for nid, node in nodes_dict.items() if nid in keep_nodes}
            edges = [e for e in edges if e["source"] in keep_nodes and e["target"] in keep_nodes]

        # Apply limit with priority for financial/source-critical edges
        if len(edges) > limit:
            # Group edges by relation type
            by_type: dict[str, list[dict]] = {}
            for e in edges:
                by_type.setdefault(e["relation"], []).append(e)

            # Priority order: primary edges (financial/source-critical) first,
            # secondary edges (segment/event) fill remaining capacity.
            PRIMARY_TYPES = ("REPORTS_METRIC", "SUBMITTED")
            SECONDARY_TYPES = ("DISAGGREGATED_BY", "DISCLOSES_EVENT")

            limited_edges = []

            # First pass: include all primary edges
            for t in PRIMARY_TYPES:
                if t in by_type:
                    limited_edges.extend(by_type[t])

            # If primary edges already exceed limit, trim them proportionally
            if len(limited_edges) > limit:
                # Ensure SUBMITTED (which connects companies to filings) gets a fair share
                # balanced across all companies so all issuers remain visible in the graph,
                # rather than being crowded out by the massive volume of REPORTS_METRIC edges.
                sub_edges = by_type.get("SUBMITTED", [])
                sub_by_co: dict[str, list[dict]] = {}
                for e in sub_edges:
                    sub_by_co.setdefault(e["source"], []).append(e)

                sub_target = min(len(sub_edges), max(len(sub_by_co) * 4, int(limit * 0.15)))
                per_co = max(1, sub_target // max(1, len(sub_by_co)))
                balanced_sub = []
                chosen_filings = set()
                filing_to_co = {}
                for co, co_edges in sorted(sub_by_co.items()):
                    for e in co_edges[:per_co]:
                        balanced_sub.append(e)
                        chosen_filings.add(e["target"])
                        filing_to_co[e["target"]] = co

                metric_budget = max(1, limit - len(balanced_sub))
                all_metric_edges = by_type.get("REPORTS_METRIC", [])

                # Balance metric edges across companies using chosen filings
                metrics_by_co: dict[str, list[dict]] = {co: [] for co in sub_by_co}
                orphan_metrics: list[dict] = []
                for e in all_metric_edges:
                    co = filing_to_co.get(e["source"])
                    if co:
                        metrics_by_co[co].append(e)
                    else:
                        orphan_metrics.append(e)

                balanced_metrics = []
                num_cos = max(1, len(sub_by_co))
                per_co_metric = max(1, metric_budget // num_cos)
                for co in sorted(sub_by_co.keys()):
                    balanced_metrics.extend(metrics_by_co[co][:per_co_metric])

                if len(balanced_metrics) < metric_budget:
                    remaining_slots = metric_budget - len(balanced_metrics)
                    for co in sorted(sub_by_co.keys()):
                        extra = metrics_by_co[co][per_co_metric:per_co_metric + (remaining_slots // num_cos + 1)]
                        balanced_metrics.extend(extra)
                        if len(balanced_metrics) >= metric_budget:
                            break

                limited_edges = balanced_sub + balanced_metrics[:metric_budget]
                if len(limited_edges) < limit and orphan_metrics:
                    limited_edges.extend(orphan_metrics[:limit - len(limited_edges)])
                # Final trim if still over
                limited_edges = limited_edges[:limit]
            else:
                # Second pass: fill remaining capacity with secondary edges
                remaining = limit - len(limited_edges)
                if remaining > 0:
                    secondary_types = [t for t in SECONDARY_TYPES if t in by_type]
                    if secondary_types:
                        per_secondary = max(1, remaining // len(secondary_types))
                        for t in secondary_types:
                            limited_edges.extend(by_type[t][:per_secondary])
                        # If still over limit (uneven distribution), trim
                        if len(limited_edges) > limit:
                            limited_edges = limited_edges[:limit]

            edges = limited_edges
            # Keep only nodes referenced by remaining edges
            kept_nodes = set()
            for e in edges:
                kept_nodes.add(e["source"])
                kept_nodes.add(e["target"])
            nodes_dict = {nid: node for nid, node in nodes_dict.items() if nid in kept_nodes}

        return {
            "seeds": seed_ids,
            "nodes": merge_nodes(list(nodes_dict.values())),
            "edges": merge_edges(edges),
        }


class UnavailableGraph(KnowledgeGraph):
    """Stands in for a graph that would not open, so the rest of the server runs.

    Every read raises :class:`GraphError` and ``/readyz`` reports not ready.
    """

    def __init__(self, db_path: Any, error: BaseException) -> None:
        self.path, self.read_only, self.schema, self.sealed = db_path, True, "unavailable", False
        self.error = f"{type(error).__name__}: {error}"
        self._inode = None

        def refuse() -> Any:
            raise GraphError(f"the graph did not open: {self.error}")

        self.pool = ConnectionPool(None, 1, connect=refuse)

    def close(self) -> None:
        self.pool.close()


def open_graph(db_path: Path | hydra_graph.HydraTarget | None = None,
               read_only: bool = True) -> KnowledgeGraph | None:
    """The graph to serve.

    One that cannot be opened (HydraDB down, nothing built yet, a damaged file)
    gives an :class:`UnavailableGraph`.
    """
    try:
        db_path = db_path or resolve_db_path()
        if db_path is None:
            return None
        return KnowledgeGraph(db_path, read_only=read_only)
    except Exception as exc:
        log.error(
            "The graph did not open; serving without it until a restart. %s: %s\n"
            "Start HydraDB with ./run_hydradb.sh, build with "
            "python -m sandbox_engine --reset, then restart the server.",
            type(exc).__name__, exc)
        return UnavailableGraph(db_path, exc)
