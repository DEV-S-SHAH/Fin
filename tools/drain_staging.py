"""Offline database consolidation worker: drain cold-start staging files into the graph.

Reads every ``data/staging/<TICKER>.jsonl`` file, validates each record against
:mod:`sandbox_engine.coldstart_schema`, deduplicates entities via
:class:`~sandbox_engine.entity_resolver.ConceptRegistry`, and commits the results
to the stored graph; rows already there are left alone.

Usage::

    python -m tools.drain_staging [--db PATH] [--staging DIR] [--archive DIR]
                                   [--force] [--dry-run] [--verbose]

Flags
-----
--db PATH           A graph file to write instead of HydraDB.
--staging DIR       Directory containing staged ``*.jsonl`` files.
                    Default: ``data/staging``.
--archive DIR       Directory to move successfully committed ``.jsonl`` files to.
                    Default: ``data/staging/archive``.
--force             Skip the server-port check. A running server keeps reading the
                    graph it opened until it is restarted.
--dry-run           Parse and validate staging files without writing to the DB.
--verbose / -v      Emit DEBUG-level log records.

Server isolation
----------------
The worker refuses to run while a server port is in use unless ``--force`` is
supplied: a running server does not see new rows until it is restarted.

JSONL record format
-------------------
Each line in a staging file must be a JSON object that is either:

1. A *status record* (written by :class:`~sandbox_engine.background.BackgroundIngestQueue`):

   .. code-block:: json

       {"ticker": "RIVN", "status": "staged", "timestamp": "...", "metadata": {}}

   Status records mark a ticker as cold-started but carry no extraction data.
   The drain worker skips them with a ``WARN`` noting the ticker requires a
   full SEC EDGAR pull before it can be committed.

2. An *extraction record* (written by the JIT pipeline after full triple
   extraction):

   .. code-block:: json

       {
         "ticker": "RIVN",
         "status": "extracted",
         "timestamp": "...",
         "payload": {
           "entities": [...],
           "relationships": [...],
           "rejected_count": 0,
           "metadata": {}
         }
       }

   Extraction records are validated against :class:`~sandbox_engine.coldstart_schema.ExtractionPayload`,
   deduplicated, and written to the DB via idempotent loaders.

Safe cleanup
------------
After every successful ticker commit the corresponding ``.jsonl`` is moved to
``data/staging/archive/<TICKER>-<ISO-timestamp>.jsonl`` using an atomic rename
(``os.replace``).  No file is ever deleted — only relocated, so nothing is
irreversible.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import socket
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError

# ---------------------------------------------------------------------------
# Bootstrap path so the module works both as ``python tools/drain_staging.py``
# and as ``python -m tools.drain_staging`` from the repo root.
# ---------------------------------------------------------------------------
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from sandbox_engine.coldstart_schema import ExtractionPayload  # noqa: E402
from sandbox_engine import graph_store  # noqa: E402
from sandbox_engine.stitch import InMemoryOverlayGraph, stitch_coldstart_payload  # noqa: E402

log = logging.getLogger("drain_staging")


# ---------------------------------------------------------------------------
# Typed result
# ---------------------------------------------------------------------------


class DrainResult:
    """Accumulates per-ticker and aggregate drain statistics."""

    def __init__(self) -> None:
        self.tickers_committed: list[str] = []
        self.tickers_skipped_status_only: list[str] = []
        self.tickers_failed: list[str] = []
        self.tickers_dry_run: list[str] = []
        self.records_validated: int = 0
        self.records_rejected: int = 0
        self.nodes_committed: int = 0
        self.edges_committed: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "committed": self.tickers_committed,
            "skipped_status_only": self.tickers_skipped_status_only,
            "failed": self.tickers_failed,
            "dry_run": self.tickers_dry_run,
            "records_validated": self.records_validated,
            "records_rejected": self.records_rejected,
            "nodes_committed": self.nodes_committed,
            "edges_committed": self.edges_committed,
        }


# ---------------------------------------------------------------------------
# Port-9000 server liveness check
# ---------------------------------------------------------------------------

#: Where this repo's servers listen: ``python -m ui.fingraph`` and
#: ``run_server.sh`` use 9100/9101; 9000 is the older default.
_SERVER_PORTS = (9000, 9100, 9101)


def _server_is_reachable(port: int | None = None, timeout: float = 0.5) -> bool:
    """Return True if something is listening on localhost (*port*, or any server port)."""
    for candidate in _SERVER_PORTS if port is None else (port,):
        try:
            with socket.create_connection(("127.0.0.1", candidate), timeout=timeout):
                return True
        except OSError:
            continue
    return False


# ---------------------------------------------------------------------------
# JSONL parsing & validation
# ---------------------------------------------------------------------------


class StagingParseError(ValueError):
    """A JSONL line could not be parsed or validated."""


def _parse_staging_file(path: Path) -> list[dict[str, Any]]:
    """Read and JSON-parse every line in *path*, skipping blank lines.

    Returns a list of raw dicts (not yet validated against the schema).
    Raises :class:`StagingParseError` on any malformed JSON line.
    """
    records: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, start=1):
            stripped = raw.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise StagingParseError(
                    f"{path}:{lineno}: invalid JSON — {exc}"
                ) from exc
            if not isinstance(obj, dict):
                raise StagingParseError(
                    f"{path}:{lineno}: expected a JSON object, got {type(obj).__name__}"
                )
            records.append(obj)
    return records


def _validate_extraction_records(
    records: list[dict[str, Any]],
    ticker: str,
) -> tuple[list[ExtractionPayload], int]:
    """Validate *records* against :class:`ExtractionPayload`.

    Returns ``(valid_payloads, rejected_count)``.  Each *record* must have a
    ``"payload"`` key whose value is an :class:`ExtractionPayload`-compatible dict.
    Records with ``status != "extracted"`` are silently skipped (they carry no
    data to commit).
    """
    valid: list[ExtractionPayload] = []
    rejected = 0

    for rec in records:
        status = rec.get("status", "")
        if status != "extracted":
            continue  # status-only record: no payload to validate
        raw_payload = rec.get("payload")
        if raw_payload is None:
            log.warning("%s: record with status='extracted' has no 'payload' key — skipping", ticker)
            rejected += 1
            continue
        try:
            payload = ExtractionPayload.model_validate(raw_payload)
            valid.append(payload)
        except ValidationError as exc:
            log.warning("%s: schema validation failed — %s", ticker, exc)
            rejected += 1

    return valid, rejected


# ---------------------------------------------------------------------------
# Entity deduplication across payloads
# ---------------------------------------------------------------------------


def _merge_payloads(
    payloads: list[ExtractionPayload],
    ticker: str,
) -> ExtractionPayload:
    """Merge multiple :class:`ExtractionPayload` objects for the same ticker.

    Entities are deduplicated by ``id`` (last-writer-wins for properties).
    Relationships are deduplicated by the ``(source_id, target_id, relation)``
    tuple; the highest-confidence copy wins.
    """
    seen_entity_ids: dict[str, Any] = {}
    seen_rel_keys: dict[tuple[str, str, str], Any] = {}

    for payload in payloads:
        for entity in payload.entities:
            seen_entity_ids[entity.id] = entity

        for rel in payload.relationships:
            key = (rel.source_id, rel.target_id, rel.relation)
            existing = seen_rel_keys.get(key)
            if existing is None or rel.confidence > existing.confidence:
                seen_rel_keys[key] = rel

    total_rejected = sum(p.rejected_count for p in payloads)
    log.debug(
        "%s: merged %d entities and %d relationships from %d payload(s)",
        ticker,
        len(seen_entity_ids),
        len(seen_rel_keys),
        len(payloads),
    )
    return ExtractionPayload(
        entities=list(seen_entity_ids.values()),
        relationships=list(seen_rel_keys.values()),
        rejected_count=total_rejected,
        metadata={"source_ticker": ticker},
    )


# ---------------------------------------------------------------------------
# DB write — stitch overlay then add its nodes to the graph
# ---------------------------------------------------------------------------


def _commit_payload_to_db(
    payload: ExtractionPayload,
    ticker: str,
    target: Any,
) -> dict[str, int]:
    """Stitch *payload* through an overlay graph and add its new nodes to *target*.

    Returns ``{"new_nodes": int, "stitched_backbone_edges": int, "ephemeral_edges": int}``.
    """
    graph = graph_store.KnowledgeGraph(target)
    try:
        overlay = InMemoryOverlayGraph(kg_connection=graph)
        stitch_summary = stitch_coldstart_payload(overlay, payload, ticker)
        rows = _overlay_rows(overlay, graph)
    finally:
        graph.close()
    report = graph_store.load_graph(rows, target)
    return {
        "new_nodes": sum(report["inserted"].values()),
        "stitched_backbone_edges": stitch_summary.get("stitched_backbone_edges", 0),
        "ephemeral_edges": 0,
    }


def _overlay_rows(overlay: InMemoryOverlayGraph, graph: Any) -> dict[str, list[dict[str, Any]]]:
    """The overlay's cold-start nodes, as rows of the canonical tables."""
    rows: dict[str, list[dict[str, Any]]] = {"Company": [], "RiskFactor": []}
    for node_id, attrs in overlay.graph.nodes(data=True):
        if not attrs.get("is_cold_start", False):
            continue
        entity_type = attrs.get("entity_type", "")
        if entity_type == "Company":
            ticker = attrs.get("ticker") or node_id
            rows["Company"].append({"ticker": ticker, "name": attrs.get("name", ticker)})
        elif entity_type == "RiskFactor":
            rows["RiskFactor"].append({"id": node_id, "rf_header": attrs.get("name", node_id)})
        else:
            # ADR-0007 dropped the Competitor/Supplier/Customer tables; say so
            # rather than lose the overlay node without a trace.
            log.warning("cold-start %s node %s has no table in the canonical schema; not drained",
                        entity_type or "untyped", node_id)
    return rows


# ---------------------------------------------------------------------------
# Safe file archiving
# ---------------------------------------------------------------------------


def _archive_staging_file(src: Path, archive_dir: Path, ticker: str) -> Path:
    """Move *src* to *archive_dir*/<TICKER>-<ISO-timestamp>.jsonl atomically."""
    archive_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = archive_dir / f"{ticker}-{ts}.jsonl"
    # Write to a temp file in the same directory, then rename for atomicity.
    tmp_fd, tmp_path = tempfile.mkstemp(dir=archive_dir, prefix=f".{ticker}.tmp.")
    try:
        os.close(tmp_fd)
        shutil.copy2(src, tmp_path)
        os.replace(tmp_path, dest)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    src.unlink()
    log.info("Archived %s → %s", src.name, dest)
    return dest


# ---------------------------------------------------------------------------
# Main drain loop
# ---------------------------------------------------------------------------


def drain(
    db_path: Path,
    staging_dir: Path,
    archive_dir: Path,
    *,
    force: bool = False,
    dry_run: bool = False,
) -> DrainResult:
    """Process all ``*.jsonl`` files in *staging_dir* and commit to *db_path*.

    Parameters
    ----------
    db_path:      A graph file, or the HydraDB target.
    staging_dir:  Directory containing staged JSONL files.
    archive_dir:  Destination for successfully committed files.
    force:        Bypass the server-port check.
    dry_run:      Parse & validate without writing to the DB or archiving files.

    Returns a :class:`DrainResult` with per-ticker and aggregate statistics.
    """
    result = DrainResult()

    # ── Server isolation check ────────────────────────────────────────────────
    if not force and _server_is_reachable():
        log.error(
            "A web server is reachable on one of ports %s. Stop it before draining, "
            "or pass --force to skip this check.",
            _SERVER_PORTS,
        )
        raise RuntimeError(
            f"A server port {_SERVER_PORTS} is in use. Stop the server before draining, "
            "or pass --force."
        )

    # ── Gather staging files ──────────────────────────────────────────────────
    jsonl_files = sorted(staging_dir.glob("*.jsonl"))
    if not jsonl_files:
        log.info("No staged JSONL files found in %s", staging_dir)
        return result

    log.info(
        "Found %d staging file(s) in %s%s",
        len(jsonl_files),
        staging_dir,
        " (dry-run — no writes)" if dry_run else "",
    )

    # ── Per-ticker processing ─────────────────────────────────────────────────
    for jfile in jsonl_files:
        ticker = jfile.stem.upper()
        log.info("Processing %s …", jfile.name)

        # 1. Parse
        try:
            records = _parse_staging_file(jfile)
        except StagingParseError as exc:
            log.error("%s: parse error — %s", ticker, exc)
            result.tickers_failed.append(ticker)
            continue

        if not records:
            log.warning("%s: empty staging file — skipping", ticker)
            result.tickers_skipped_status_only.append(ticker)
            continue

        # 2. Validate extraction records
        payloads, rejected = _validate_extraction_records(records, ticker)
        result.records_validated += len(records) - rejected
        result.records_rejected += rejected

        has_extracted = bool(payloads)

        if not has_extracted:
            # Only status-only records: ticker was staged but never fully extracted.
            log.warning(
                "%s: no extraction records found (status-only). "
                "Run the full JIT extraction pipeline for this ticker before draining.",
                ticker,
            )
            result.tickers_skipped_status_only.append(ticker)
            continue

        # 3. Merge payloads
        merged = _merge_payloads(payloads, ticker)

        if dry_run:
            log.info(
                "[DRY-RUN] %s: would commit %d entities, %d relationships",
                ticker,
                len(merged.entities),
                len(merged.relationships),
            )
            result.tickers_dry_run.append(ticker)
            continue

        # 4. Commit to DB
        try:
            summary = _commit_payload_to_db(merged, ticker, db_path)
            result.nodes_committed += summary.get("new_nodes", 0)
            result.edges_committed += summary.get("ephemeral_edges", 0)
            log.info(
                "%s: committed %d new node(s), %d edge(s). Backbone stitches: %d",
                ticker,
                summary.get("new_nodes", 0),
                summary.get("ephemeral_edges", 0),
                summary.get("stitched_backbone_edges", 0),
            )
        except Exception as exc:
            log.error("%s: DB commit failed — %s", ticker, exc)
            result.tickers_failed.append(ticker)
            continue

        # 5. Archive
        try:
            _archive_staging_file(jfile, archive_dir, ticker)
        except Exception as exc:
            # The commit succeeded; archiving failure is non-fatal but must be
            # reported so the operator can clean up manually.
            log.warning(
                "%s: commit succeeded but archiving failed — %s. "
                "The staging file was NOT removed; re-running will skip this ticker "
                "if the PK is now in the DB.",
                ticker,
                exc,
            )

        result.tickers_committed.append(ticker)

    return result


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="drain_staging",
        description=(
            "Drain cold-start staging files into the graph. "
            "The web server must be stopped first "
            "(or use --force to bypass the check)."
        ),
    )
    p.add_argument(
        "--db",
        type=Path,
        default=None,
        metavar="PATH",
        help=(
            "A graph file to write instead of HydraDB."
        ),
    )
    p.add_argument(
        "--staging",
        type=Path,
        default=Path("data/staging"),
        metavar="DIR",
        help="Directory containing staged *.jsonl files (default: data/staging).",
    )
    p.add_argument(
        "--archive",
        type=Path,
        default=None,
        metavar="DIR",
        help=(
            "Directory to archive successfully committed files to. "
            "Defaults to <staging>/archive."
        ),
    )
    p.add_argument(
        "--force",
        action="store_true",
        help=(
            "Skip the server-port check. A running server does not see the new "
            "rows until it is restarted."
        ),
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse and validate staging files without writing to the DB.",
    )
    p.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Enable DEBUG-level logging.",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s  %(name)s — %(message)s",
    )

    # Resolve paths
    db_path = args.db if args.db else graph_store.graph_target()
    staging_dir: Path = args.staging
    archive_dir: Path = args.archive if args.archive else staging_dir / "archive"

    if not staging_dir.is_dir():
        log.error("Staging directory does not exist: %s", staging_dir)
        return 1

    if not args.dry_run and isinstance(db_path, Path) and not db_path.parent.exists():
        log.error(
            "Database parent directory does not exist: %s. "
            "Run the ingest pipeline at least once to initialise the DB.",
            db_path.parent,
        )
        return 1

    try:
        result = drain(
            db_path=db_path,
            staging_dir=staging_dir,
            archive_dir=archive_dir,
            force=args.force,
            dry_run=args.dry_run,
        )
    except RuntimeError as exc:
        log.error("%s", exc)
        return 1

    # Print summary
    d = result.as_dict()
    print("\n── Drain Summary ──────────────────────────────────────────")
    print(f"  Committed  : {d['committed']}")
    print(f"  Dry-run    : {d['dry_run']}")
    print(f"  Status-only: {d['skipped_status_only']}")
    print(f"  Failed     : {d['failed']}")
    print(f"  Records validated : {d['records_validated']}")
    print(f"  Records rejected  : {d['records_rejected']}")
    print(f"  Nodes written to DB : {d['nodes_committed']}")
    print(f"  Edges written to DB : {d['edges_committed']}")
    print("───────────────────────────────────────────────────────────\n")

    return 1 if result.tickers_failed else 0


if __name__ == "__main__":
    sys.exit(main())
