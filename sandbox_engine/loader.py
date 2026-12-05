"""Stage 4: bulk load from the Parquet spill into LadybugDB.

Reads the Arrow tables written by :mod:`sandbox_engine.buffer` and writes them
with ``COPY <table> FROM $arrow``. One statement per table, never a per-row
loop.

    from sandbox_engine.loader import BulkLoader

    with BulkLoader("sandbox_engine/_run/sandbox.lbug") as loader:
        report = loader.load(StageBuffer(staging))

The pre-flight key read is the whole reason this module is careful
-------------------------------------------------------------------

``COPY <table> FROM $arrow`` against a primary key that **already exists
hangs forever**. Not raises -- *hangs*, inside the storage engine, with no
exception, no signal handler, and no way to interrupt it. The load cannot be
wrapped in a timeout because the process is not blocked in Python; it is
blocked in C++. So :meth:`BulkLoader._existing` reads the stored keys first and
only genuinely new rows are copied. **This check is not optional.** A loader
that skips it is a loader that hangs on the second run.

Arcs get the same treatment for a different reason. Both kinds of arc can
repeat across filings, and a duplicate arc is not merely untidy: ``MATCH`` fans
out once per duplicate, so a second run would silently double every row a join
returns. Every candidate arc is therefore checked against the stored set.

Two paths, one threshold
-------------------------

At or above :data:`~sandbox_engine.config.COPY_THRESHOLD` rows, the loader
uses ``COPY`` -- one statement, one Arrow payload. Below it, a parameterised
``UNWIND ... CREATE`` is genuinely cheaper, because ``COPY`` pays a fixed setup
cost per statement that a 3-row ``Company`` table does not earn back. A
three-filing run therefore exercises both paths rather than only the one that
scales, which is the point of a sandbox.

The connection is opened and closed per run
-------------------------------------------

A connection that has committed a sizeable write can hang on its next
parameterised read. Opening the database once per run and closing it before
returning keeps the write-then-read sequence inside one short-lived handle.
Relatedly: open a database path with exactly **one** handle at a time. The
engine does not reject a second handle -- it opens, reads the committed state,
and then silently diverges, with writes through one invisible to the other.
"""

from __future__ import annotations

import fcntl
import logging
import os
import resource
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Sequence

import pyarrow as pa
import pyarrow.parquet as pq

import ladybug as lb

from .buffer import (
    _DATE_COLUMNS,
    _DOUBLE_PROPS,
    _DOUBLE_COLUMNS,
    _INT_COLUMNS,
    _VECTOR_COLUMNS,
    NODE_TABLES,
    PRIMARY_KEYS,
    REL_TABLES,
    StageBuffer,
    arrow_schema,
)
from .config import BUFFER_POOL_BYTES, COPY_THRESHOLD, EMBEDDING_DIM, MEMORY_BUDGET_BYTES
from .ddl import ensure_schema, parse_date
from .indexes import drop_indexes, ensure_indexes, load_extensions

__all__ = ["BulkLoader", "LoadReport", "WalRecoveryError", "WriterBusyError", "batch_rows_for"]

log = logging.getLogger("sandbox_engine.loader")


class WalRecoveryError(RuntimeError):
    """The database has a stale or corrupt write-ahead log.

    Never repaired automatically. The log may hold the only copy of a committed
    transaction, so deleting it to make the error go away can silently discard
    data -- and the error is the last signal that the previous run was
    interrupted.
    """


class WriterBusyError(RuntimeError):
    """Another process (or handle) is writing this database.

    LadybugDB allows one writer. A second handle is not rejected by the engine:
    it opens, reads the committed state and then silently diverges (see the
    module docstring). The exclusive writer lock turns that into an error.
    """


#: Text-bearing columns: sized as prose, not as an identifier.
_TEXT_COLUMNS = frozenset({"text", "rf_text", "source_quote", "context", "summary", "note_text"})
#: Python objects held per staged row at once: the Arrow batch, its ``to_pylist``
#: dicts, the filtered ``fresh`` dicts and the rebuilt ``COPY`` table.
_WORKING_COPIES = 8
_MIN_BATCH_ROWS, _MAX_BATCH_ROWS = 100, 50_000


def _row_bytes(table: str) -> int:
    """A deliberately pessimistic size for one staged row of *table*."""
    if table in REL_TABLES:
        return 2 * 64 + 64 * len(REL_TABLES[table][2])
    total = 0
    for column in NODE_TABLES[table]:
        if column in _VECTOR_COLUMNS:
            total += EMBEDDING_DIM * 4
        elif column in _TEXT_COLUMNS:
            total += 4096
        elif column in _INT_COLUMNS or column in _DATE_COLUMNS or column in _DOUBLE_COLUMNS:
            total += 8
        else:
            total += 64
    return total


def batch_rows_for(table: str, batch_budget_bytes: int) -> int:
    """Rows of *table* to hold in memory at once inside *batch_budget_bytes*."""
    rows = batch_budget_bytes // (_row_bytes(table) * _WORKING_COPIES)
    return max(_MIN_BATCH_ROWS, min(_MAX_BATCH_ROWS, rows))


#: Substrings that identify a write-ahead-log failure. The engine words this
#: several ways depending on how the log is broken: a checksum failure says
#: "the WAL file is corrupted" with no ``.wal`` in the text, while an
#: interrupted replay names the path. Matching on ``.wal`` alone misses the
#: former, and the run then dies with an opaque storage exception instead of
#: recovery instructions.
_WAL_MARKERS = (".wal", "wal file", "write-ahead", "write ahead", "checksum")


def _looks_like_wal(exc: BaseException) -> bool:
    """Whether *exc* is a write-ahead-log failure rather than a real fault."""
    text = str(exc).lower()
    return any(marker in text for marker in _WAL_MARKERS)


@dataclass
class LoadReport:
    """What the load wrote, for the run report and benchmark 1."""

    inserted: dict[str, int] = field(default_factory=dict)
    skipped: dict[str, int] = field(default_factory=dict)
    methods: dict[str, str] = field(default_factory=dict)
    batches: dict[str, int] = field(default_factory=dict)
    dropped_dangling: int = 0
    schema_rebuilt: list[str] = field(default_factory=list)
    indexes: dict[str, bool] = field(default_factory=dict)
    index_error: str = ""
    peak_rss_bytes: int = 0
    over_budget: bool = False
    seconds: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "inserted": dict(sorted(self.inserted.items())),
            "skipped_duplicates": dict(sorted(self.skipped.items())),
            "methods": dict(sorted(self.methods.items())),
            "batches": dict(sorted(self.batches.items())),
            "dropped_dangling_arcs": self.dropped_dangling,
            "schema_rebuilt": list(self.schema_rebuilt),
            "indexes": dict(self.indexes),
            "index_error": self.index_error,
            "peak_rss_bytes": self.peak_rss_bytes,
            "over_budget": self.over_budget,
            "seconds": round(self.seconds, 3),
        }


class BulkLoader:
    """Opens the database, ensures the schema, and bulk-loads the spill."""

    #: Keys read per query. LadybugDB binds a parameter list into a scan, so an
    #: unbounded ``list_contains`` over 800 keys is a single wide predicate; the
    #: window keeps the statement text and the binder's working set bounded.
    KEY_WINDOW = 900

    def __init__(
        self,
        path: str | Path,
        copy_threshold: int = COPY_THRESHOLD,
        buffer_pool_bytes: int | None = None,
        memory_budget_bytes: int = MEMORY_BUDGET_BYTES,
    ) -> None:
        self.path = Path(path)
        self.copy_threshold = max(1, copy_threshold)
        self.memory_budget_bytes = memory_budget_bytes
        # The engine pool takes at most 60% of the budget; the rest is the
        # headroom for the Arrow batches the loader holds (``batch_rows_for``).
        pool_cap = int(memory_budget_bytes * 0.6)
        self.buffer_pool_bytes = min(buffer_pool_bytes or BUFFER_POOL_BYTES, pool_cap)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.report = LoadReport()
        self._schema: dict[str, Any] = {}
        self._lock_fd: int | None = None
        self._acquire_writer_lock()
        try:
            self._open()
        except BaseException:
            self._release_writer_lock()
            raise

    # -- single writer -----------------------------------------------------

    def _acquire_writer_lock(self) -> None:
        """Take the exclusive writer lock beside the database, or refuse.

        ``flock`` is released by the kernel if the process dies, so a crashed
        writer never leaves the database locked.
        """
        lock_path = self.path.with_name(self.path.name + ".writer.lock")
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise WriterBusyError(
                f"{self.path} is being written by another process or handle. "
                f"LadybugDB has a single writer; stop the other writer (or the "
                f"server holding the database) and retry."
            ) from None
        self._lock_fd = fd

    def _release_writer_lock(self) -> None:
        if self._lock_fd is not None:
            try:
                fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(self._lock_fd)
                self._lock_fd = None

    # -- lifecycle ---------------------------------------------------------

    def _open(self) -> None:
        try:
            self.database = lb.Database(
                str(self.path),
                buffer_pool_size=self.buffer_pool_bytes,
            )
        except RuntimeError as exc:
            if _looks_like_wal(exc):
                raise WalRecoveryError(
                    f"{self.path} has a stale or corrupt write-ahead log from a run "
                    f"that did not shut down cleanly ({self.path}.wal). Replay it "
                    f"by opening the database with a matching engine version, or "
                    f"delete the .wal if that run's work is expendable. "
                    f"Original error: {exc}"
                ) from exc
            raise
        self.connection = lb.Connection(self.database)

    def close(self) -> None:
        for closable in (getattr(self, "connection", None), getattr(self, "database", None)):
            close = getattr(closable, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001 - best effort on teardown
                    pass
        self._release_writer_lock()

    def __enter__(self) -> "BulkLoader":
        self._schema = ensure_schema(self.connection)
        self.report.schema_rebuilt = list(self._schema.get("rebuilt", []))
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _add(counter: dict[str, int], key: str, amount: int) -> None:
        """Accumulate across the batches of one table."""
        counter[key] = counter.get(key, 0) + amount

    def _rows(self, query: str, params: dict[str, Any] | None = None) -> list[list[Any]]:
        return [list(row) for row in self.connection.execute(query, params or {}).get_all()]

    def _existing(self, table: str, key: str, keys: Sequence[str]) -> set[str]:
        """Keys already present in *table*.

        The hang-avoidance check. See the module docstring: skipping it makes a
        second run deadlock inside the engine rather than fail.
        """
        if not keys:
            return set()
        present: set[str] = set()
        for start in range(0, len(keys), self.KEY_WINDOW):
            window = [str(key) for key in keys[start : start + self.KEY_WINDOW]]
            rows = self._rows(
                f"MATCH (n:{table}) WHERE list_contains($keys, n.{key}) RETURN n.{key}",
                {"keys": window},
            )
            present.update(str(row[0]) for row in rows)
        return present

    @staticmethod
    def _pythonise(table: pa.Table) -> list[dict[str, Any]]:
        """Arrow rows as Python dicts with dates and floats unboxed.

        ``to_pylist`` already produces native Python, but it hands back
        ``datetime.date`` for ``date32``; the insert path wants the same value
        ``COPY`` would take, which is what the DDL declares.
        """
        return table.to_pylist()

    # -- node insert -------------------------------------------------------

    def _insert_nodes(self, table: str, arrow: pa.Table) -> int:
        """Insert the rows of *table* that are not already stored."""
        if arrow.num_rows == 0:
            self._add(self.report.inserted, table, 0)
            return 0
        columns = NODE_TABLES[table]
        key = PRIMARY_KEYS[table]
        rows = self._pythonise(arrow)
        present = self._existing(table, key, [str(row[key]) for row in rows])

        fresh: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in rows:
            value = str(row[key])
            if value in present or value in seen:
                continue
            seen.add(value)
            fresh.append(
                {
                    # DATE columns go through parse_date so a stored string is
                    # coerced to a real date; INT64 and STRING are already the
                    # right type coming out of Arrow.
                    name: (
                        parse_date(row[name]) if name in _DATE_COLUMNS else row.get(name)
                    )
                    for name in columns
                }
            )
        self._add(self.report.skipped, table, arrow.num_rows - len(fresh))
        if not fresh:
            self._add(self.report.inserted, table, 0)
            self.report.methods[table] = "skipped"
            return 0

        # COPY first, for every table, not just the large ones.
        #
        # UNWIND binds a list of dicts, and the driver types that parameter by
        # inspecting it: it derives one expected struct type by merging every
        # row, then converts each row at the narrowest integer width that fits
        # that row. When one integer column spans two width classes the two
        # disagree and the whole statement is rejected -- ``lag`` holding 34
        # and 307 is bound as INT8 per row against an expected INT16. Nothing
        # about that is visible in the query, and it depends on the data, so
        # which tables load becomes a property of the numbers in them. The
        # original schema never tripped it because ``fiscal_year`` was
        # uniformly 2025; one column of day counts is enough.
        #
        # COPY carries the staged Parquet's types explicitly, so there is
        # nothing to infer. UNWIND stays as a fallback so a table COPY cannot
        # handle still loads.
        copied = self._copy_nodes(table, arrow, fresh, columns)
        if copied:
            return copied
        # A COPY can commit and then fail its post-commit checkpoint ("buffer
        # pool is full"), which the driver reports as a failure although the rows
        # are durable. Falling back blindly would then insert them a second time.
        landed = self._existing(table, key, [str(row[key]) for row in fresh])
        if landed:
            log.warning("COPY into %s committed %d row(s) before failing; not re-inserting them",
                        table, len(landed))
            self._add(self.report.inserted, table, len(landed))
            fresh = [row for row in fresh if str(row[key]) not in landed]
            if not fresh:
                self.report.methods[table] = "copy"
                return len(landed)
        assignments = ", ".join(
            f"{name}: CAST(r.{name} AS INT64)" if name in _INT_COLUMNS
            else f"{name}: r.{name}"
            for name in columns
        )
        self.connection.execute(
            f"UNWIND $rows AS r CREATE (:{table} {{{assignments}}})", {"rows": fresh}
        )
        self.report.methods[table] = "unwind"
        self._add(self.report.inserted, table, len(fresh))
        return len(fresh)

    def _copy_nodes(
        self,
        table: str,
        arrow: pa.Table,
        fresh: Sequence[dict[str, Any]],
        columns: Sequence[str],
    ) -> int:
        """COPY *fresh* into *table*. Returns 0 if COPY did not run.

        COPY maps by position, so the Arrow table is built in
        ``NODE_TABLES[table]`` order -- which it already is, because the buffer
        stage used the same order to build the Parquet schema.
        """
        try:
            self.connection.execute(
                f"COPY {table} FROM $data", {"data": arrow_slice(arrow, fresh)}
            )
        except Exception as exc:  # noqa: BLE001 - fall back, do not fail the load
            log.warning("COPY into %s failed (%s); falling back to UNWIND", table, exc)
            return 0
        self.report.methods[table] = "copy"
        self._add(self.report.inserted, table, len(fresh))
        return len(fresh)

    # -- edge insert -------------------------------------------------------

    def _insert_edges(self, rel: str, arrow: pa.Table) -> int:
        """Insert arcs of *rel* whose endpoints exist and which are not stored."""
        if arrow.num_rows == 0:
            self._add(self.report.inserted, rel, 0)
            return 0
        source, target, props = REL_TABLES[rel]
        source_key, target_key = PRIMARY_KEYS[source], PRIMARY_KEYS[target]
        rows = self._pythonise(arrow)

        have_source = self._existing(source, source_key, sorted({r["from"] for r in rows}))
        have_target = self._existing(target, target_key, sorted({r["to"] for r in rows}))
        usable = [r for r in rows if r["from"] in have_source and r["to"] in have_target]
        dropped = len(rows) - len(usable)
        self.report.dropped_dangling += dropped
        if dropped:
            # A dangling arc means the buffer stage produced an edge whose
            # endpoint node was never queued. Silently dropping is correct --
            # the engine has no representation for it -- but it is a parser bug
            # and is reported rather than absorbed.
            log.warning(
                "dropped %d dangling %s arc(s): endpoint node absent from the "
                "staged nodes", dropped, rel,
            )
        if not usable:
            self._add(self.report.inserted, rel, 0)
            self.report.methods[rel] = "skipped"
            return 0

        usable = self._new_arcs(rel, usable, props)
        self._add(self.report.skipped, rel, len(rows) - len(usable))
        if not usable:
            self._add(self.report.inserted, rel, 0)
            self.report.methods[rel] = "skipped"
            return 0

        if len(usable) >= self.copy_threshold:
            data: dict[str, Any] = {
                "from": [r["from"] for r in usable],
                "to": [r["to"] for r in usable],
            }
            for name in props:
                data[name] = [r.get(name) for r in usable]
            payload = pa.table(
                {
                    name: pa.array(
                        values,
                        type=pa.float64() if name in _DOUBLE_PROPS else pa.string(),
                    )
                    for name, values in data.items()
                }
            )
            self.connection.execute(f"COPY {rel} FROM $data", {"data": payload})
            self.report.methods[rel] = "copy"
        else:
            body = "{" + ", ".join(f"{name}: r.{name}" for name in props) + "}" if props else ""
            payload_rows = [
                {"fk": r["from"], "tk": r["to"], **{p: r.get(p) for p in props}}
                for r in usable
            ]
            self.connection.execute(
                f"UNWIND $rows AS r "
                f"MATCH (a:{source} {{{source_key}: r.fk}}), "
                f"(b:{target} {{{target_key}: r.tk}}) "
                f"CREATE (a)-[:{rel}{body}]->(b)",
                {"rows": payload_rows},
            )
            self.report.methods[rel] = "unwind"
        self._add(self.report.inserted, rel, len(usable))
        return len(usable)

    def _new_arcs(
        self, rel: str, rows: Sequence[dict[str, Any]], props: Sequence[str]
    ) -> list[dict[str, Any]]:
        """Filter *rows* down to arcs not already stored.

        An arc is identified by its endpoints plus its property values, because
        ``REPORTS_METRIC`` legitimately holds several arcs between one filing and
        one metric when a later filing restates it. Arcs whose endpoints *and*
        properties are unchanged are the only ones skipped.

        The query projects the endpoint key columns explicitly. Returning the
        bound nodes and reading ``a.<prop>`` off the struct is a binder error in
        0.20.4 -- ``Cannot find property value for a`` -- because a returned
        node is a struct, not a labelled pattern, and its properties are not
        resolvable by name.
        """
        if not rows:
            return []
        source, target, _ = REL_TABLES[rel]
        source_key, target_key = PRIMARY_KEYS[source], PRIMARY_KEYS[target]
        projection = [f"a.{source_key}", f"b.{target_key}"]
        projection.extend(f"r.{name}" for name in props)
        stored: set[tuple[str, ...]] = set()
        # Only the arcs leaving this batch's source nodes can collide with it,
        # so the stored set is read window by window, not whole.
        sources = sorted({str(row["from"]) for row in rows})
        for start in range(0, len(sources), self.KEY_WINDOW):
            for row in self._rows(
                f"MATCH (a:{source})-[r:{rel}]->(b:{target}) "
                f"WHERE list_contains($froms, a.{source_key}) "
                f"RETURN {', '.join(projection)}",
                {"froms": sources[start : start + self.KEY_WINDOW]},
            ):
                stored.add(tuple(_scalar(value) for value in row))

        fresh: list[dict[str, Any]] = []
        seen: set[tuple[str, ...]] = set()
        for row in rows:
            signature = tuple(
                [str(row["from"]), str(row["to"])]
                + [_scalar(row.get(name)) for name in props]
            )
            if signature in stored or signature in seen:
                continue
            seen.add(signature)
            fresh.append(row)
        return fresh

    # -- orchestration -----------------------------------------------------

    def load(self, buffer: StageBuffer) -> LoadReport:
        """Load every staged node table, then every staged rel table.

        Nodes first, always: an arc whose endpoint has not been created is
        dropped, and the endpoint-existence pre-flight runs against stored
        state. Loading rels before nodes would silently discard them.
        """
        started = time.perf_counter()
        self._drop_indexes()
        pool_headroom = max(self.memory_budget_bytes - self.buffer_pool_bytes, 1)
        for table in NODE_TABLES:
            for batch in self._batches(buffer, table, pool_headroom):
                self._insert_nodes(table, batch)
                self._checkpoint()
        for rel in REL_TABLES:
            for batch in self._batches(buffer, rel, pool_headroom):
                self._insert_edges(rel, batch)
        self._rebuild_indexes()
        self._record_peak_memory()
        self.report.seconds = time.perf_counter() - started
        return self.report

    def _record_peak_memory(self) -> None:
        """Record the process's peak RSS against the budget.

        The budget bounds what this loader controls: the engine buffer pool and
        the Arrow batches it holds. The engine also allocates outside its pool,
        roughly in proportion to the text it stores (measured: about 500 MB of
        extra RSS for 35,000 chunks of 2 KB), so for a very large corpus the
        process can exceed the budget. That is reported here, not hidden.
        """
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        self.report.peak_rss_bytes = int(peak if sys.platform == "darwin" else peak * 1024)
        self.report.over_budget = self.report.peak_rss_bytes > self.memory_budget_bytes
        if self.report.over_budget:
            log.warning(
                "peak RSS %d MB exceeds the %d MB budget; the engine allocates "
                "outside its buffer pool in proportion to stored text",
                self.report.peak_rss_bytes // (1024 * 1024),
                self.memory_budget_bytes // (1024 * 1024),
            )

    def _batches(self, buffer: StageBuffer, table: str, headroom: int) -> Iterator[pa.Table]:
        """The staged rows of *table*, a bounded batch at a time.

        Reads each Parquet part with ``iter_batches`` instead of concatenating
        the table, so peak memory depends on the budget and not on the corpus.
        A table that was never staged yields one empty batch, so the report
        still records it as skipped.
        """
        parts = buffer.parts(table)
        if not parts:
            yield buffer.load_table(table)
            return
        rows = batch_rows_for(table, headroom)
        schema = arrow_schema(table)
        for part in parts:
            for record_batch in pq.ParquetFile(part).iter_batches(batch_size=rows):
                self._add(self.report.batches, table, 1)
                yield pa.Table.from_batches([record_batch], schema=schema)

    def _checkpoint(self) -> None:
        """Flush dirty pages after each batch so the pool never has to hold the
        whole table: without it a 60k-chunk load exhausts a 256 MB pool."""
        try:
            self.connection.execute("CHECKPOINT")
        except Exception as exc:  # noqa: BLE001 - best effort; the commit is already durable
            log.debug("checkpoint skipped: %s", exc)

    def _drop_indexes(self) -> None:
        """A table with a native index cannot take a bulk ``COPY``; drop first."""
        try:
            load_extensions(self.connection)
            drop_indexes(self.connection)
        except Exception as exc:  # noqa: BLE001 - extensions unavailable: no index to drop
            log.info("native index extensions unavailable before load: %s", exc)

    def _rebuild_indexes(self) -> None:
        """Rebuild HNSW and BM25 so they cover the rows just loaded.

        A failure (for example the extensions cannot be installed offline) does
        not fail the load: the graph is complete without the indexes, and the
        report says so.
        """
        try:
            self.report.indexes = ensure_indexes(self.connection, refresh=True)
        except Exception as exc:  # noqa: BLE001
            self.report.index_error = str(exc)
            log.warning("could not build the NarrativeChunk indexes: %s", exc)

    def counts(self) -> dict[str, int]:
        """Stored row count per table, read back from the engine.

        This is the number benchmark 1 asserts against, so it must come from
        ``count()`` in the engine rather than from anything this module counted
        on the way in.
        """
        shape: dict[str, int] = {}
        for table in NODE_TABLES:
            rows = self._rows(f"MATCH (n:{table}) RETURN count(n)")
            shape[table] = int(rows[0][0]) if rows else 0
        for rel in REL_TABLES:
            rows = self._rows(f"MATCH ()-[e:{rel}]->() RETURN count(e)")
            shape[rel] = int(rows[0][0]) if rows else 0
        return shape


def arrow_slice(arrow: pa.Table, rows: Sequence[dict[str, Any]]) -> pa.Table:
    """Rebuild a typed ``pa.Table`` from *rows* using *arrow*'s schema.

    Needed because the ``fresh`` list is a subset of the staged rows, and
    ``COPY`` needs a table whose columns are in the DDL's positional order. The
    schema is taken from the staged table rather than rebuilt, so the types are
    by construction the ones the Parquet schema already declared.
    """
    schema = arrow.schema
    return pa.table(
        {
            field.name: pa.array([row.get(field.name) for row in rows], type=field.type)
            for field in schema
        },
        schema=schema,
    )


def _scalar(value: Any) -> str:
    """A cell as a stable string, for set membership in Python.

    ``None`` and ``""`` both collapse to ``""`` deliberately: an arc with an
    unset property and one with an empty-string property are the same arc to
    the engine, and treating them as distinct would let a re-run insert a
    duplicate every time.
    """
    return "" if value is None else str(value)
