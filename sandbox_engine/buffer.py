"""Stage 2: Arrow RecordBatch buffering with a Parquet spill to disk.

Takes the dictionaries from :mod:`sandbox_engine.parser` and turns them into
Arrow tables, accumulating them in ``RecordBatch`` chunks and spilling Parquet
files under the staging directory. The loader in :mod:`sandbox_engine.loader`
reads those files back.

Why this stage exists at all
----------------------------

``COPY <table> FROM $arrow`` wants a ``pyarrow.Table``, so a pipeline could go
straight from parser dictionaries to one giant table. Buffering is worth the
stage because it changes three things that matter:

* **The load is decoupled from the parse.** A run can parse, exit, and load the
  Parquet spill on another machine. ``--parse-only`` writes the spill and
  stops; ``--load-only`` builds the graph from a spill written earlier. The
  pipeline is then debuggable at the seam, which is where a schema mismatch
  between parser and DDL actually shows up.
* **Peak memory is bounded by ``batch_rows``, not by the filing.** Rows
  accumulate into a fixed-size ``RecordBatch``; the batch is flushed and its
  memory released before the next is built. A 75-filing run spills instead of
  growing without limit.
* **The spill is inspectable.** Parquet carries the Arrow schema, so a
  mismatch between what the parser produced and what the DDL expects is a
  readable error from ``pyarrow``, not a silent truncation inside the engine.

The Parquet round trip is a real boundary, not a formality: the loader never
sees the parser's Python objects. That is what makes the type mapping in
:func:`arrow_schema` load-bearing rather than decorative.

Type mapping, and the one place it is lossy
-------------------------------------------

Arrow types are chosen to match the DDL exactly, so ``COPY`` does not have to
coerce. ``filing_date`` is a real ``date32`` because a range comparison against
a date literal should not require string parsing in the query.

``fiscal_year`` is the one lossy column. It is declared ``INT64`` in the DDL and
is an ``int64`` here, but a filing whose fiscal year cannot be resolved yields
``None`` from the parser. ``None`` cannot go in a non-nullable ``int64``, so
those rows are written as a **sentinel** and
:func:`arrow_schema`'s companion check in the loader reports them. Dropping the
row instead would lose a filing that otherwise parsed fine; inventing a year
would misfile it. The sentinel is surfaced, not hidden.

    from sandbox_engine.buffer import StageBuffer

    stage = StageBuffer(staging_dir)
    stage.add_result(result)
    for table, path in stage.spill():
        print(table, path)
"""

from __future__ import annotations

import datetime
import html
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

import pyarrow as pa
import pyarrow.parquet as pq

from .config import EMBEDDING_DIM
from .embedding import Embedder, default_embedder
from .explain import explained_by_rows
from .parser import ExtractionResult

__all__ = [
    "ARROW_SCHEMAS",
    "BufferReport",
    "StageBuffer",
    "DATE_FLOOR",
    "FISCAL_YEAR_SENTINEL",
    "LEGACY_TABLES",
    "metric_fact_rows",
    "narrative_chunk_rows",
    "REL_TABLES",
    "NODE_TABLES",
    "PRIMARY_KEYS",
    "RESULT_NODE_SOURCES",
    "arrow_schema",
    "identity_of",
    "to_arrow",
    "write_parquet",
    "read_parquet",
]

log = logging.getLogger("sandbox_engine.buffer")

# ---------------------------------------------------------------------------
# Table contract
#
# Single source of truth, shared with ddl.py. Column order is significant:
# ``COPY`` maps Arrow columns to table columns by position, so a column inserted
# in the wrong place here silently writes values into the wrong properties.
# ---------------------------------------------------------------------------

#: Node tables, in column order. The canonical schema of ADR-0007: five core
#: tables, then the supporting nodes the answer path still reads.
NODE_TABLES: dict[str, tuple[str, ...]] = {
    # -- Canonical core (ADR-0007) --------------------------------------
    # ``fiscal_year_end_*`` is the company's own year end (AGENTS.md section 2).
    "Company": ("ticker", "name", "cik", "sic_code", "sector",
                "fiscal_year_end_month", "fiscal_year_end_day_rule"),
    # ``id`` is the primary key; ``accession_number`` is carried alongside as
    # identity (Filing = CIK | accession | form_type).
    "Filing": ("id", "form_type", "fiscal_year", "fiscal_period",
               "filing_date", "accession_number", "period_end_date",
               "reporting_lag_in_days", "audit_status", "document_type",
               "document_title", "document_url", "source", "source_authority",
               "filing_status", "is_amended", "amendment_type", "exhibit_type",
               "content_hash", "retrieved_at"),
    "FiscalPeriod": ("id", "fiscal_year", "fiscal_quarter", "period_end_date",
                     "calendar_year_overlap", "reporting_lag_in_days",
                     "period_start"),
    # One reported number. Statement-table line items (``fact_origin='table'``,
    # ``raw_tag=''``) and as-filed XBRL facts (``fact_origin='xbrl'``) share the
    # table, so there is one fact track. ``value`` is DOUBLE so ranges and
    # maxima compare numerically; ``provenance_tag`` is written by the
    # deterministic parser (STATED), never by a model. ``period_code`` rather
    # than ``period_type`` so the blueprint->engine translation in query_ui
    # does not rewrite it onto the segment edge's ``period`` property.
    "MetricFact": ("id", "ticker", "canonical_name", "statement_category",
                   "raw_tag", "value", "unit", "scale", "decimals",
                   "period_code", "period_start", "period_end", "period_days",
                   "period_cumulative", "reported_label", "form_type",
                   "context_ref", "fact_origin", "provenance_tag"),
    # Prose, with its SEC item/section hierarchy and an embedding. The only
    # table carrying the HNSW and BM25 indexes (``sandbox_engine.indexes``).
    "NarrativeChunk": ("id", "ticker", "form_type", "item_code", "section",
                       "section_path", "chunk_index", "text", "embedding"),
    # -- Supporting nodes the answer path reads --------------------------
    "Segment": ("name", "segment_type"),
    "Event": ("id", "item_code", "item_title", "summary"),
    "Section": ("id", "form_type", "item_code", "section_title",
                "char_start", "char_end", "char_count"),
    "RiskFactor": ("id", "item_code", "rf_header", "rf_text",
                   "extracted_entities", "severity", "year_disclosed",
                   "year_removed"),
    "CausalRelation": ("id", "relation_type", "subject_type", "subject_name",
                       "object_type", "object_name", "weight", "magnitude",
                       "source_quote", "context"),
}

PRIMARY_KEYS: dict[str, str] = {
    "Company": "ticker",
    "Filing": "id",
    "FiscalPeriod": "id",
    "MetricFact": "id",
    "NarrativeChunk": "id",
    "Segment": "name",
    "Event": "id",
    "Section": "id",
    "RiskFactor": "id",
    "CausalRelation": "id",
}

#: Relationship table -> (source node, target node, property columns).
REL_TABLES: dict[str, tuple[str, str, tuple[str, ...]]] = {
    # Company -> Filing -> {MetricFact, NarrativeChunk}
    "SUBMITTED": ("Company", "Filing", ()),
    "REPORTS_METRIC": ("Filing", "MetricFact", ("value", "currency")),
    "HAS_CHUNK": ("Filing", "NarrativeChunk", ()),
    "REPORTS_FOR": ("Filing", "FiscalPeriod", ()),
    # A deterministic label-match link from a number to the prose that
    # discusses it (``sandbox_engine.explain``). ``score`` orders, never tags.
    "EXPLAINED_BY": ("MetricFact", "NarrativeChunk", ("method", "score")),
    # -- Supporting edges -----------------------------------------------
    "HAS_SEGMENT": ("MetricFact", "Segment", ("value", "period")),
    # A dimensional fact, split by the taxonomy axis that qualified it: "what
    # were net sales in Greater China" answered with the filer's own tagged
    # figure rather than a number scraped from a table cell.
    "BROKEN_DOWN_BY": ("MetricFact", "Segment", ("axis", "member")),
    "DISCLOSES_EVENT": ("Filing", "Event", ()),
    "CONTAINS_SECTION": ("Filing", "Section", ()),
    "REPORTED_IN": ("MetricFact", "Section", ("item_code",)),
}

#: Tables an older build created and this schema no longer has. A database
#: holding any of them is rejected by ``ensure_schema`` with rebuild
#: instructions rather than silently half-migrated (ADR-0007).
LEGACY_TABLES: frozenset[str] = frozenset({
    "Metric", "Chunk", "RawFact", "StandardizedConcept", "Footnote",
    "RestatementEvent", "DiscontinuedOpsSegment", "ProductFamily",
    "GeographicMarket", "Competitor", "Supplier", "Component", "Product",
    "Manufacturing", "ManagementCommentary", "Risk", "Customer",
    "RegulatoryBody", "MacroVariable", "SectorOverlay", "FiscalYear",
    "FiscalQuarter", "Insider", "InsiderTransaction", "InstitutionalHolder",
    "InstitutionalHolding", "Shareholder", "Shareholding", "Security",
    "CorporateEvent", "CapitalRaise", "EquityCompensationPlan", "Exhibit",
    "SupportingDocument",
})

#: Columns stored as a non-string type.
_INT_COLUMNS = frozenset({
    "fiscal_year", "fiscal_year_end_month", "year_disclosed",
    "year_removed", "calendar_year_overlap", "reporting_lag_in_days",
    "char_start", "char_end", "char_count", "scale", "decimals",
    "period_days", "period_cumulative",
    "shares", "voting_authority", "shares_authorized", "shares_outstanding",
    "quarter_number", "chunk_index",
    "volume", "impact_level", "exposure_level", "severity", "likelihood",
})
_DATE_COLUMNS = frozenset({
    "filing_date", "period_start", "period_end", "period_end_date",
    "effective_date", "disposal_date", "launch_date",
    "transaction_date", "event_date", "retrieved_at",
    "year_start_date", "year_end_date", "quarter_start_date", "quarter_end_date",
    "since", "date",
})
#: Node columns stored as DOUBLE. Separate from ``_DOUBLE_PROPS`` because that
#: set types rel-table properties; a fact's reported value is a node column and
#: has to go through the same ``column_type``/``_arrow_type`` pair.
_DOUBLE_COLUMNS = frozenset({
    "reported_value", "weight", "magnitude", "concentration_pct",
    "price_per_share", "value", "amount", "price", "exercise_price",
    "percent_outstanding",
})
#: Node columns holding a fixed-width ``FLOAT[EMBEDDING_DIM]`` vector.
_VECTOR_COLUMNS = frozenset({"embedding"})
#: Rel-table properties stored as DOUBLE.
_DOUBLE_PROPS = frozenset({"value", "weight", "magnitude", "score"})

#: ``(table, ExtractionResult attribute)`` for the UFGS node collections.
#: Listed here rather than in :meth:`StageBuffer.add_result` so the table
#: contract stays in one place: a table added to :data:`NODE_TABLES` without a
#: source attribute here would be created by the DDL and then never populated,
#: which is the shape of a bug that only shows up as an empty table in a query.
RESULT_NODE_SOURCES: tuple[tuple[str, str], ...] = (
    ("Section", "sections"),
    ("RiskFactor", "risk_factors"),
    ("CausalRelation", "causal_relations"),
    ("FiscalPeriod", "fiscal_periods"),
)

#: Written when a filing's fiscal year could not be resolved. Not a real year:
#: no year in this corpus is below it, so a query can filter it out with
#: ``fiscal_year >= 0`` and the loader reports the count.
FISCAL_YEAR_SENTINEL = -1

#: Written when a filing's date could not be parsed. LadybugDB's ``DATE`` floor;
#: distinguishable from a real filing date because no filing is dated 0001-01-01.
DATE_FLOOR = datetime.date(1, 1, 1)

ARROW_SCHEMAS: dict[str, pa.Schema] = {}


def _arrow_type(name: str) -> pa.DataType:
    """Arrow type for a node column, matching the DDL exactly."""
    if name in _VECTOR_COLUMNS:
        return pa.list_(pa.float32(), EMBEDDING_DIM)
    if name in _INT_COLUMNS:
        return pa.int64()
    if name in _DATE_COLUMNS:
        return pa.date32()
    if name in _DOUBLE_COLUMNS:
        return pa.float64()
    return pa.string()


# Built after ``_arrow_type`` is defined: the dict comprehension below calls it
# at import time, so declaring the schemas first would raise NameError.
ARROW_SCHEMAS.update(
    {
        table: pa.schema([(name, _arrow_type(name)) for name in columns])
        for table, columns in NODE_TABLES.items()
    }
)
ARROW_SCHEMAS.update(
    {
        rel: pa.schema(
            [("from", pa.string()), ("to", pa.string())]
            + [
                (name, pa.float64() if name in _DOUBLE_PROPS else pa.string())
                for name in props
            ]
        )
        for rel, (_, _, props) in REL_TABLES.items()
    }
)

def arrow_schema(table: str) -> pa.Schema:
    """The Arrow schema for *table* (node or relationship).

    Raises:
        KeyError: *table* is not in the schema. A typo here would otherwise
            produce a Parquet file that the loader silently skips.
    """
    try:
        return ARROW_SCHEMAS[table]
    except KeyError:
        raise KeyError(
            f"unknown table {table!r}; known tables: "
            f"{', '.join(sorted(ARROW_SCHEMAS))}"
        ) from None


# ---------------------------------------------------------------------------
# Dictionary -> Arrow
# ---------------------------------------------------------------------------


def _coerce(value: Any, dtype: pa.DataType) -> Any:
    """One value coerced to *dtype*.

    Every column here is non-nullable by construction, so nothing resolves to
    ``None`` except a ``DOUBLE`` property, where a genuinely absent measurement
    is legitimately null. An empty string stays an empty string rather than
    becoming null: ``Company.cik`` is documented as storing ``""`` for an
    unresolved CIK, and turning that into ``NULL`` would make
    ``cik = ''`` and ``cik IS NULL`` disagree about the same fact.

    ``date32`` and ``int64`` have no empty value, so the two sentinel cases
    above are the only way a bad value reaches disk -- and both are reported by
    the run report rather than being silent.
    """
    if pa.types.is_fixed_size_list(dtype):
        if value is None:
            return [0.0] * dtype.list_size
        vector = [float(v) for v in value]
        if len(vector) != dtype.list_size:
            raise ValueError(
                f"embedding has {len(vector)} dimensions; the schema fixes "
                f"{dtype.list_size} (config.EMBEDDING_DIM)"
            )
        return vector
    if pa.types.is_floating(dtype):
        if value is None or value == "":
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            log.warning("non-numeric value %r in a DOUBLE column; storing null", value)
            return None
    if pa.types.is_date(dtype):
        if isinstance(value, datetime.date):
            return value
        if value is None or value == "":
            return DATE_FLOOR
        try:
            return datetime.date.fromisoformat(str(value)[:10])
        except ValueError:
            # A filing whose date will not parse is stored as the engine's date
            # floor and reported, not dropped: a wrong-looking date is
            # recoverable, a missing filing is not.
            log.warning("unparseable date %r; storing date floor", value)
            return DATE_FLOOR
    if pa.types.is_integer(dtype):
        if value is None or value == "":
            return FISCAL_YEAR_SENTINEL
        try:
            return int(value)
        except (TypeError, ValueError):
            log.warning("unparseable integer %r; storing %d", value, FISCAL_YEAR_SENTINEL)
            return FISCAL_YEAR_SENTINEL
    return "" if value is None else str(value)


def to_arrow(table: str, rows: Sequence[dict[str, Any]]) -> pa.Table:
    """Build a typed ``pa.Table`` for *table* from *rows*.

    Columns are read from the schema, never from the row dicts, so a row missing
    a column yields ``None`` rather than shifting every later column left. That
    is the failure mode that makes a dict-driven Arrow build dangerous: one
    absent key would write ``canonical_name``'s value into ``statement_category``
    and the error would not surface until a query returned nonsense.
    """
    schema = arrow_schema(table)
    columns = {
        field.name: pa.array(
            [_coerce(row.get(field.name), field.type) for row in rows],
            type=field.type,
        )
        for field in schema
    }
    return pa.table(columns, schema=schema)


def write_parquet(table: pa.Table, path: Path, compression: str = "snappy") -> Path:
    """Write *table* to *path*, returning the path.

    ``zstd`` is not the default despite compressing better: this spill is
    written and immediately re-read in the same run, and snappy's write is
    roughly 3x faster for a 4 MB payload. Compression ratio only matters if the
    spill is archived, which this is not.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path, compression=compression)
    return path


def read_parquet(path: Path) -> pa.Table:
    """Read a spilled Parquet file back as an Arrow table."""
    return pq.read_table(path)


def identity_of(table: str, row: dict[str, Any]) -> tuple[str, ...]:
    """The identity of one staged row.

    A node row is identified by its primary key. A rel row is identified by its
    endpoints *and* its properties, because two arcs between the same pair
    carrying different values are two facts: a later filing restating a number
    must not be deduplicated away.

    Public because the identity rule is the contract benchmark 1 checks the
    loaded graph against, so the benchmark recomputes it from the spilled
    Parquet rather than trusting the loader's own arithmetic.
    """
    if table in NODE_TABLES:
        return (str(row.get(PRIMARY_KEYS[table], "")),)
    _, _, props = REL_TABLES[table]
    return (
        str(row.get("from", "")),
        str(row.get("to", "")),
        *(("" if row.get(name) is None else str(row.get(name))) for name in props),
    )


# ---------------------------------------------------------------------------
# Buffering
# ---------------------------------------------------------------------------


_ITEM_RE = re.compile(r"\bItem\s+(\d{1,2}[A-C]?)\b", re.IGNORECASE)


def _local_tag(tag: str) -> str:
    """``us-gaap:Revenues`` -> ``Revenues``: the concept name without its prefix."""
    return str(tag).split(":", 1)[-1]


def metric_fact_rows(result: ExtractionResult) -> list[dict[str, Any]]:
    """Every number one filing reports, as ``MetricFact`` rows.

    Statement-table line items take their value and currency from the
    ``REPORTS_METRIC`` arc that already carries them (one arc per metric, since
    the period is part of the metric's identity), so the node and the arc agree
    by construction. As-filed XBRL facts keep their raw US-GAAP tag. Both are
    STATED: the provenance of a parsed filing is decided by this code, never by
    a model.
    """
    ticker = str(result.company.get("ticker", ""))
    form = str(result.filing.get("form_type", ""))
    arcs = {arc["to"]: arc for arc in result.edges.get("REPORTS_METRIC", [])}
    rows: list[dict[str, Any]] = []
    for metric in result.metrics.values():
        arc = arcs.get(metric["id"], {})
        rows.append({
            **metric, "ticker": ticker, "raw_tag": "",
            "value": arc.get("value"), "unit": arc.get("currency") or "",
            "scale": 0, "decimals": None, "context_ref": "",
            "form_type": metric.get("form_type") or form,
            "fact_origin": "table", "provenance_tag": "STATED",
        })
    for fact in result.raw_facts.values():
        rows.append({
            "id": fact["id"], "ticker": ticker,
            "canonical_name": _local_tag(fact["xbrl_tag"]),
            "statement_category": "", "raw_tag": fact["xbrl_tag"],
            "value": fact.get("reported_value"), "unit": fact.get("unit", ""),
            "scale": fact.get("scale", 0), "decimals": fact.get("decimals"),
            "period_code": fact.get("period_type", ""),
            "period_start": fact.get("period_start", ""),
            "period_end": fact.get("period_end", ""),
            "reported_label": fact.get("as_filed_label", ""),
            "form_type": form, "context_ref": fact.get("context_ref", ""),
            "fact_origin": "xbrl", "provenance_tag": "STATED",
        })
    return rows


def narrative_chunk_rows(
    result: ExtractionResult, embedder: Embedder
) -> list[dict[str, Any]]:
    """The filing's prose as ``NarrativeChunk`` rows, embedded.

    ``item_code`` and ``section_path`` are read from the heading the chunker
    already attached to each block: ``Item 1A. Risk Factors`` becomes item
    ``1A`` and path ``10-K > Item 1A > Risk Factors``. Deterministic,
    so a reload reproduces the same rows and vectors.
    """
    ticker = str(result.company.get("ticker", ""))
    form = str(result.filing.get("form_type", ""))
    rows: list[dict[str, Any]] = []
    for index, chunk in enumerate(result.chunks.values()):
        # The chunker keeps the heading as printed, entities and all
        # ("Item 7.&#160;&#160;Management&#8217;s Discussion").
        heading = " ".join(html.unescape(str(chunk.get("section", ""))).split())
        match = _ITEM_RE.search(heading)
        item = match.group(1).upper() if match else ""
        title = _ITEM_RE.sub("", heading, count=1).strip(" .:-\u2013\u2014") if match else heading
        path = " > ".join(p for p in (form, f"Item {item}" if item else "", title) if p)
        rows.append({
            "id": chunk["id"], "ticker": ticker, "form_type": form,
            "item_code": item, "section": heading, "section_path": path,
            "chunk_index": index, "text": chunk.get("text", ""),
            "embedding": embedder.embed(str(chunk.get("text", ""))),
        })
    return rows



@dataclass
class BufferReport:
    """What the buffer stage did, for the run report and benchmark 1."""

    rows_per_table: dict[str, int] = field(default_factory=dict)
    distinct_per_table: dict[str, int] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)
    batches: dict[str, int] = field(default_factory=dict)
    sentinel_fiscal_years: int = 0
    bytes_written: int = 0
    seconds: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "rows_per_table": dict(sorted(self.rows_per_table.items())),
            "distinct_per_table": dict(sorted(self.distinct_per_table.items())),
            "files": dict(sorted(self.files.items())),
            "record_batches": dict(sorted(self.batches.items())),
            "sentinel_fiscal_years": self.sentinel_fiscal_years,
            "bytes_written": self.bytes_written,
            "seconds": round(self.seconds, 3),
        }


class StageBuffer:
    """Accumulates parser output into Arrow and spills it to Parquet.

    Rows are held in a pending list per table and flushed into a Parquet file
    whenever that table reaches ``batch_rows``. :meth:`spill` flushes whatever
    is left, so the total row count on disk always equals the total row count
    added, with nothing stranded in memory at the end of a run.

    Alongside the rows, a set of *identity keys* is accumulated per table: the
    primary key for a node table, the endpoint pair plus properties for a rel
    table. The count of distinct keys is what benchmark 1 asserts the loaded
    graph against. It is tracked here, independently of the loader, so the check
    is a real comparison rather than the loader confirming its own arithmetic --
    without it, "stored <= staged" is all that can be asserted, and a loader
    that silently dropped 700 of 796 metrics would pass.
    """

    def __init__(
        self,
        staging: str | Path,
        batch_rows: int = 50_000,
        embedder: Embedder | None = None,
    ) -> None:
        self.embedder = embedder or default_embedder()
        self.staging = Path(staging)
        self.batch_rows = max(1, batch_rows)
        self.report = BufferReport()
        self._pending: dict[str, list[dict[str, Any]]] = {}
        self._keys: dict[str, set[tuple[str, ...]]] = {}
        self._batches: dict[str, int] = {}
        self._part: dict[str, int] = {}
        self._started: float | None = None

    # -- ingest ------------------------------------------------------------

    def add(self, table: str, rows: Iterable[dict[str, Any]]) -> int:
        """Queue *rows* for *table*. Returns the number accepted."""
        arrow_schema(table)          # fail fast on an unknown table name
        materialised = list(rows)
        if not materialised:
            return 0
        keys = self._keys.setdefault(table, set())
        keys.update(identity_of(table, row) for row in materialised)
        self._pending.setdefault(table, []).extend(materialised)
        self._started = self._started or time.perf_counter()
        while len(self._pending[table]) >= self.batch_rows:
            self._flush(table, self.batch_rows)
        return len(materialised)

    def add_result(self, result: ExtractionResult) -> dict[str, int]:
        """Queue every table and edge of one parsed filing.

        Nodes are queued before the edges that reference them. Order is not
        required by the loader, which resolves endpoints itself, but it keeps
        the spill readable in the order a reader expects.
        """
        counts: dict[str, int] = {}
        counts["Company"] = self.add("Company", [result.company])
        counts["Filing"] = self.add("Filing", [result.filing])
        counts["MetricFact"] = self.add("MetricFact", metric_fact_rows(result))
        for name, nodes in (("Segment", result.segments), ("Event", result.events)):
            counts[name] = self.add(name, list(nodes.values()))
        chunk_rows = narrative_chunk_rows(result, self.embedder)
        counts["NarrativeChunk"] = self.add("NarrativeChunk", chunk_rows)
        counts["EXPLAINED_BY"] = self.add(
            "EXPLAINED_BY",
            explained_by_rows(result.metrics, chunk_rows, str(result.filing.get("form_type", ""))),
        )
        for name, nodes in RESULT_NODE_SOURCES:
            counts[name] = self.add(name, list(getattr(result, nodes).values()))
        for rel, rows in result.edges.items():
            # The parser still emits edges of layers ADR-0007 dropped; they have
            # no table, so they are not staged.
            if rel in REL_TABLES:
                counts[rel] = self.add(rel, rows)
        return counts

    # -- spill -------------------------------------------------------------

    def _flush(self, table: str, count: int) -> None:
        """Write *count* pending rows of *table* to the next Parquet part."""
        pending = self._pending[table]
        taken, self._pending[table] = pending[:count], pending[count:]
        arrow = to_arrow(table, taken)
        part = self._part.get(table, 0)
        self._part[table] = part + 1
        path = self.staging / f"{table}.part{part:04d}.parquet"
        write_parquet(arrow, path)
        self._batches[table] = self._batches.get(table, 0) + 1
        self.report.rows_per_table[table] = self.report.rows_per_table.get(table, 0) + len(taken)
        self.report.bytes_written += path.stat().st_size

    def spill(self) -> dict[str, Path]:
        """Flush every remaining row and return ``{table: first part path}``.

        Returns the *first* part per table. The loader reads all parts; this is
        the canonical path, used for the size line in the run report.
        """
        for table in sorted(self._pending):
            if self._pending[table]:
                self._flush(table, len(self._pending[table]))

        first: dict[str, Path] = {}
        for table in sorted(self._part):
            head = self.staging / f"{table}.part0000.parquet"
            first[table] = head
            self.report.files[table] = str(head)
        self.report.batches = dict(self._batches)
        self.report.distinct_per_table = {
            table: len(keys) for table, keys in self._keys.items()
        }
        self.report.sentinel_fiscal_years = self._count_sentinels()
        if self._started is not None:
            self.report.seconds = time.perf_counter() - self._started
        return first

    def _count_sentinels(self) -> int:
        """Filings whose fiscal year could not be resolved.

        Counted from the staged Parquet rather than from the buffer's own state,
        so the number reported is the number that reached disk.
        """
        path = self.staging / "Filing.part0000.parquet"
        if not path.exists():
            return 0
        column = read_parquet(path).column("fiscal_year").to_pylist()
        return sum(1 for value in column if value == FISCAL_YEAR_SENTINEL)

    # -- reading back ------------------------------------------------------

    def parts(self, table: str) -> list[Path]:
        """Every Parquet part for *table*, in order."""
        return sorted(self.staging.glob(f"{table}.part*.parquet"))

    def load_table(self, table: str) -> pa.Table:
        """Concatenate every part of *table* into one Arrow table.

        An empty ``pa.Table`` is returned for a table that was never staged, so
        a filing with no events yields an empty ``Event`` table rather than an
        error. The schema is still attached, which is what lets the loader skip
        the table without a special case.
        """
        parts = self.parts(table)
        if not parts:
            return pa.Table.from_pylist([], schema=arrow_schema(table))
        return pa.concat_tables([read_parquet(part) for part in parts])

    def iter_tables(self) -> Iterator[tuple[str, pa.Table]]:
        """Yield ``(table, arrow)`` for every staged table, nodes then rels."""
        for table in NODE_TABLES:
            yield table, self.load_table(table)
        for rel in REL_TABLES:
            yield rel, self.load_table(rel)

    def clear(self) -> None:
        """Drop the staging directory. Used by ``--reset``."""
        import shutil

        if self.staging.is_dir():
            shutil.rmtree(self.staging)
        self.staging.mkdir(parents=True, exist_ok=True)
        self._pending.clear()
        self._keys.clear()
        self._batches.clear()
        self._part.clear()
        self.report = BufferReport()
