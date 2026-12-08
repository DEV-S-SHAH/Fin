"""Read access to the graph: schema translation, connection pool, queries.

The graph is a LadybugDB file, or PostgreSQL when ``FINGRAPH_GRAPH=postgres``
(:mod:`sandbox_engine.pg_graph`). Queries are Cypher either way.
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
import ladybug as lb
from .buffer import NODE_TABLES, REL_TABLES
from .config import FINGRAPH_DATA_DIR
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
from . import llm_client
from . import pg_graph

log = logging.getLogger("graphrag_ui")
# The graph this UI serves, built by ``python -m sandbox_engine --reset``.
#
# The Cypher below is written against the blueprint schema (FinancialMetric.
# metric_id, Segment.segment_id, DISAGGREGATED_BY and so on). That schema is
# translated on the way out by ``detect_schema``/``translate_for_engine`` when
# the database turns out to be the engine schema, so the two differ in
# vocabulary but not in meaning.
#
# Priority order: persistent data dir (survives restarts) first, then the
# legacy _run location. The persistent path is the authoritative location.
DB_CANDIDATES = (
    FINGRAPH_DATA_DIR / "sandbox.lbug",
    env_settings.HERE / "_run" / "sandbox.lbug",
)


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


def resolve_db_path() -> Path | pg_graph.PostgresTarget | None:
    """The graph to serve: PostgreSQL if selected, else the first database file on disk.

    Priority order:
    1. Persistent data directory (FINGRAPH_DATA_DIR/sandbox.lbug) -- the
       authoritative LadybugDB that survives restarts.
    2. Legacy _run/sandbox.lbug -- for backwards compatibility.

    The databases are build artefacts and are not in version control, so on a
    fresh clone none of them exist yet and a hard-coded path would abort the
    server with nothing to act on. Resolving here means a clone that *has* run
    the pipeline starts, and one that has not gets told exactly which command
    to run.
    """
    postgres = pg_graph.selected()
    if postgres is not None:
        return postgres
    for candidate in DB_CANDIDATES:
        if candidate.is_file():
            return candidate
    return None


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
    try:
        rows = kg.execute(rpt["cypher"])
        return {
            "id":          rpt["id"],
            "title":       rpt["title"],
            "description": rpt["description"],
            "columns":     rpt["columns"],
            "rows":        rows,
            "row_count":   len(rows),
        }
    except Exception as exc:
        return {"error": str(exc), "id": report_id}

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
#: Four matches LadybugDB's own ``AsyncConnection`` default, and is deliberately
#: small: it bounds concurrent statements, not throughput. Raise it only with a
#: measurement, because each extra connection is another native handle.
#: A read-write handle ignores this and stays at one, since only one write
#: transaction may be open at a time.
GRAPH_QUERY_SLOTS = int(env_settings.setting("GRAPH_QUERY_SLOTS", "4"))


# ── Database Layer ────────────────────────────────────────────────────────────

class ConnectionPool:
    """A bounded set of LadybugDB connections handed out one query at a time.

    Why more than one connection is safe, stated once: LadybugDB's own
    ``Connection`` documents that it expects multi-threaded callers and guards
    the per-connection state that needs guarding. From ``ladybug/connection.py``,
    on preparing a statement:

        Serializes prepare / bind / execute on a single connection so that the
        cached entry's mutable bound state cannot be torn by concurrent callers
        (multi-threaded users or AsyncConnection's thread-pool). [...] The C++
        side has its own ``mtx`` around ``executeWithParams``.

    So the guard this class replaces was protecting nothing LadybugDB does not
    already protect. What one connection *cannot* do is run two queries at once,
    because that ``mtx`` is per connection -- which is the whole reason for the
    pool rather than merely dropping the lock.

    Connections are created lazily up to ``max_size`` and returned to an idle
    stack, so a server that only ever answers one question at a time never pays
    for handles it does not use. ``acquire`` with a timeout is what lets
    readiness answer "busy" instead of queueing.
    """

    def __init__(self, database: Any, max_size: int, max_threads: int = 4,
                 connect: Any = None) -> None:
        self._database = database
        self._connect = connect
        self._max_size = max(1, int(max_size))
        self._max_threads = max(1, int(max_threads))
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

        ``timeout=None`` waits indefinitely, which is what a request wants.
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
            if self._connect is not None:
                return self._connect()
            return lb.Connection(self._database, num_threads=self._max_threads)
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
        """Borrow a connection for one query, closing it if it turns out broken."""
        connection = self.acquire(timeout=timeout)
        if connection is None:
            yield None
            return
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
    def __init__(
        self,
        db_path: Path | pg_graph.PostgresTarget,
        read_only: bool = True,
        buffer_pool_size: int | None = None,
        max_num_threads: int | None = None,
    ):
        # Read-only by default: this UI never writes, and LadybugDB takes an
        # exclusive lock on a read-write handle, so a read-write open makes a
        # second server on another port fail to start at all.
        #: Set by begin_shutdown(); see that method for why a read-only server
        #: needs a write guard at all.
        self.sealed = False
        if isinstance(db_path, pg_graph.PostgresTarget):
            # Always read-only: PostgreSQL is written by the build, not by a server.
            self.path, self.read_only, self.schema = db_path, True, "engine"
            self.db = pg_graph.Database(db_path)
            self.pool = ConnectionPool(self.db, GRAPH_QUERY_SLOTS, connect=self.db.connect)
            return
        self.path = Path(db_path)
        if buffer_pool_size is None:
            raw_pool = os.environ.get("LADYBUG_BUFFER_POOL_BYTES")
            if raw_pool:
                try:
                    buffer_pool_size = int(raw_pool)
                except ValueError:
                    buffer_pool_size = 128 * 1024 * 1024
            else:
                buffer_pool_size = 128 * 1024 * 1024

        if max_num_threads is None:
            raw_threads = os.environ.get("LADYBUG_MAX_THREADS")
            if raw_threads:
                try:
                    max_num_threads = int(raw_threads)
                except ValueError:
                    max_num_threads = 4
            else:
                max_num_threads = 4

        self.db = lb.Database(
            str(db_path),
            read_only=read_only,
            buffer_pool_size=buffer_pool_size,
            max_num_threads=max_num_threads,
        )
        # A read-write handle is pinned to one connection: LadybugDB allows only
        # one open write transaction unless `enable_multi_writes` is set, so
        # fanning queries out there would trade a throughput problem for a
        # correctness one. Read-only handles -- what this server actually opens
        # -- have no such conflict.
        self.read_only = read_only
        self.pool = ConnectionPool(
            self.db,
            GRAPH_QUERY_SLOTS if read_only else 1,
            max_threads=max_num_threads,
        )
        # LadybugDB holds the inode it opened. If the file is rebuilt while a
        # server is running, that handle keeps reading the old inode: every
        # query still succeeds and every answer is from a database that no
        # longer exists on disk. The inode is the only part of a file's identity
        # that a checkpoint cannot change, so freshness is judged on it alone.
        try:
            self._inode: int | None = os.stat(self.path).st_ino
        except OSError:
            self._inode = None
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
        """Whether the file on disk is still the file this handle opened.

        ``probe_read`` answers "can this handle query", which a replaced
        database still passes -- the orphaned inode is perfectly readable and
        perfectly wrong. This answers the other half, "is it the graph on disk",
        which is the only version of the question that catches a rebuild landing
        under a running server. One ``stat``, no query, no lock.
        """
        if isinstance(self.path, pg_graph.PostgresTarget):
            return True, "current"  # a rebuild is a transaction; there is no stale file handle
        if self._inode is None:
            return False, "path_unstatable"
        try:
            current = os.stat(self.path).st_ino
        except OSError:
            return False, "missing_on_disk"
        if current != self._inode:
            return False, "replaced_on_disk"
        return True, "current"

    def probe_read(self, timeout: float = READINESS_LOCK_TIMEOUT) -> tuple[bool, str, float]:
        """Ask this handle one bounded question and report whether it answered.

        Readiness cannot decide "can serve requests" without reading the graph,
        so the check has to be a real query. Three properties keep it from
        turning into load of its own:

        * it borrows a connection from the same pool every other request uses,
          so it cannot open a second handle and contend for LadybugDB's lock;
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
            # The class name is the entire report. The message can carry a
            # filesystem path or a connection string, and readiness is served
            # without authentication.
            log.warning("readiness probe failed: %s", type(exc).__name__)
            return False, type(exc).__name__, elapsed_ms()
        finally:
            self.pool.release(connection)
        return True, "readable", elapsed_ms()

    def _raw_execute(self, cypher: str, params: dict | None = None) -> list[list[Any]]:
        with self.pool.slot() as connection:
            res = connection.execute(cypher, params or {})
            return [list(r) for r in res.get_all()]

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
        counts = {}
        for t in node_tables:
            try:
                counts[t] = self.execute(f"MATCH (n:{t}) RETURN count(n)")[0][0]
            except Exception:
                counts[t] = 0
        rel_counts = {}
        for r in rel_tables:
            try:
                rel_counts[r] = self.execute(f"MATCH ()-[x:{r}]->() RETURN count(x)")[0][0]
            except Exception:
                rel_counts[r] = 0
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
        try:
            for acc, tick in self.execute(
                "MATCH (c:Company)-[:SUBMITTED]->(f:Filing) RETURN f.accession_number, c.ticker"
            ):
                filer[acc] = tick
        except Exception:
            pass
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
        # Avoid toString() which doesn't exist in LadybugDB; format in Python instead.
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
            try:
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
            except Exception as e:
                print(f"DEBUG neighborhood exception: {e}")  # DEBUG
                continue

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
