"""Graph inspection: what is in the database, at a glance.

``graph_status`` is the one function behind both ``python -m sandbox_engine
inspect`` and ``GET /api/status``. It takes an ``execute(cypher) -> rows``
callable rather than a connection, so the CLI (a raw connection) and the server
(``KnowledgeGraph.execute``) share it. Every number is a ``count()`` read back
from the engine, never something the pipeline remembers writing.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

from .buffer import LEGACY_TABLES, NODE_TABLES, REL_TABLES
from .indexes import BM25_INDEX, HNSW_INDEX, TABLE as CHUNK_TABLE

__all__ = ["format_status", "graph_status", "inspect_main"]

Execute = Callable[[str], Sequence[Sequence[Any]]]


def _tables(execute: Execute) -> set[str]:
    return {str(row[1]) for row in execute("CALL show_tables() RETURN *")}


def _count(execute: Execute, query: str) -> int:
    rows = execute(query)
    return int(rows[0][0]) if rows else 0


def _index_state(execute: Execute) -> dict[str, bool]:
    found: set[str] = set()
    try:
        for row in execute("CALL SHOW_INDEXES() RETURN *"):
            if row[0] == CHUNK_TABLE:
                found.add(str(row[1]))
    except Exception:  # noqa: BLE001 - extension not loaded in this process
        pass
    return {"bm25": BM25_INDEX in found, "hnsw": HNSW_INDEX in found}


def graph_status(execute: Execute) -> dict[str, Any]:
    """Node counts, edge counts, index state and per-ticker coverage."""
    present = _tables(execute)
    legacy = sorted(present & LEGACY_TABLES)
    if legacy:
        schema = "legacy"
    elif present & set(NODE_TABLES):
        schema = "canonical"
    else:
        schema = "empty"

    nodes = {
        table: _count(execute, f"MATCH (n:{table}) RETURN count(n)") if table in present else 0
        for table in NODE_TABLES
    }
    edges = {
        rel: _count(execute, f"MATCH ()-[e:{rel}]->() RETURN count(e)") if rel in present else 0
        for rel in REL_TABLES
    }
    indexes = _index_state(execute)

    tickers: list[dict[str, Any]] = []
    if "Company" in present and schema != "legacy":
        filings = dict(execute(
            "MATCH (c:Company)-[:SUBMITTED]->(f:Filing) RETURN c.ticker, count(f)"))
        chunks = dict(execute("MATCH (n:NarrativeChunk) RETURN n.ticker, count(n)"))
        facts = dict(execute("MATCH (m:MetricFact) RETURN m.ticker, count(m)"))
        for ticker, name, cik in execute(
                "MATCH (c:Company) RETURN c.ticker, c.name, c.cik ORDER BY c.ticker"):
            n_chunks = int(chunks.get(ticker, 0))
            tickers.append({
                "ticker": ticker, "name": name, "cik": cik,
                "filings": int(filings.get(ticker, 0)),
                "chunks": n_chunks,
                "metric_facts": int(facts.get(ticker, 0)),
                # Searchable by text: it has chunks and both indexes exist.
                "indexed": n_chunks > 0 and indexes["bm25"] and indexes["hnsw"],
            })
    return {
        "schema": schema,
        "legacy_tables": legacy,
        "nodes": nodes,
        "edges": edges,
        "totals": {"nodes": sum(nodes.values()), "edges": sum(edges.values())},
        "indexes": indexes,
        "tickers": tickers,
    }


def format_status(status: dict[str, Any], where: str = "") -> str:
    """The human-readable report printed by ``inspect``."""
    lines = [f"FinGraph graph {where}".rstrip(), f"  schema: {status['schema']}"]
    if status["legacy_tables"]:
        lines.append(f"  built by an older pipeline ({', '.join(status['legacy_tables'][:4])}...); "
                     f"delete the database file and run: python -m sandbox_engine --reset")
    lines.append(f"\nNodes ({status['totals']['nodes']})")
    lines += [f"  {t:<16}{n:>9}" for t, n in status["nodes"].items()]
    lines.append(f"\nEdges ({status['totals']['edges']})")
    lines += [f"  {t:<16}{n:>9}" for t, n in status["edges"].items()]
    idx = status["indexes"]
    lines.append("\nIndexes on NarrativeChunk")
    lines.append(f"  BM25 full-text  {BM25_INDEX:<18}{'yes' if idx['bm25'] else 'missing'}")
    lines.append(f"  HNSW vector     {HNSW_INDEX:<18}{'yes' if idx['hnsw'] else 'missing'}")
    lines.append(f"\nTickers ({len(status['tickers'])})")
    if not status["tickers"]:
        lines.append("  none")
    for t in status["tickers"]:
        flag = "indexed" if t["indexed"] else "not indexed"
        lines.append(f"  {t['ticker']:<8}{t['name'][:28]:<30}filings {t['filings']:>3}  "
                     f"chunks {t['chunks']:>6}  facts {t['metric_facts']:>6}  {flag}")
    return "\n".join(lines)


def inspect_main(argv: Sequence[str]) -> int:
    """``python -m sandbox_engine inspect [--db PATH] [--json]``."""
    import ladybug as lb

    from .config import FINGRAPH_DATA_DIR
    from .indexes import load_extensions

    parser = argparse.ArgumentParser(prog="sandbox_engine inspect",
                                     description="Print node counts, edge counts, indexes and tickers.")
    parser.add_argument("--db", default=str(FINGRAPH_DATA_DIR / "sandbox.lbug"))
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(list(argv))

    path = Path(args.db)
    if not path.exists():
        print(f"error: no graph at {path}. Build one: python -m sandbox_engine --reset",
              file=sys.stderr)
        return 2
    try:
        db = lb.Database(str(path), read_only=True)
    except RuntimeError as exc:
        print(f"error: cannot open {path} read-only ({exc}). Is a writer running?", file=sys.stderr)
        return 2
    try:
        conn = lb.Connection(db)
        try:
            load_extensions(conn)  # so SHOW_INDEXES can see the indexes
        except Exception:  # noqa: BLE001 - offline and never installed: report indexes as missing
            pass
        status = graph_status(lambda q: conn.execute(q).get_all())
    finally:
        db.close()
    print(json.dumps(status, indent=2) if args.json else format_status(status, str(path)))
    return 0
