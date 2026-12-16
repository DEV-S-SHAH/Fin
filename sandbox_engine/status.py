"""Graph inspection: what is in the database, at a glance.

``graph_status`` is the one function behind both ``python -m sandbox_engine
inspect`` and ``GET /api/status``. It takes an ``execute(cypher) -> rows``
callable rather than a connection, so the CLI (a raw connection) and the server
(``KnowledgeGraph.execute``) share it. Every number is a ``count()`` read back
from the engine, never something the pipeline remembers writing.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

from .buffer import NODE_TABLES, REL_TABLES

__all__ = ["format_status", "graph_status", "inspect_main"]

Execute = Callable[[str], Sequence[Sequence[Any]]]


def graph_status(execute: Execute) -> dict[str, Any]:
    """Node counts, edge counts and per-ticker coverage."""
    def count(query: str) -> int:
        rows = execute(query)
        return int(rows[0][0]) if rows else 0

    nodes = {table: count(f"MATCH (n:{table}) RETURN count(n)") for table in NODE_TABLES}
    edges = {rel: count(f"MATCH ()-[e:{rel}]->() RETURN count(e)") for rel in REL_TABLES}
    filings = dict(execute("MATCH (c:Company)-[:SUBMITTED]->(f:Filing) RETURN c.ticker, count(f)"))
    chunks = dict(execute("MATCH (n:NarrativeChunk) RETURN n.ticker, count(n)"))
    facts = dict(execute("MATCH (m:MetricFact) RETURN m.ticker, count(m)"))
    tickers = [
        {"ticker": ticker, "name": name, "cik": cik,
         "filings": int(filings.get(ticker, 0)),
         "chunks": int(chunks.get(ticker, 0)),
         "metric_facts": int(facts.get(ticker, 0)),
         "indexed": bool(chunks.get(ticker))}  # search ranks chunks as they are
        for ticker, name, cik in execute(
            "MATCH (c:Company) RETURN c.ticker, c.name, c.cik ORDER BY c.ticker")
    ]
    return {
        "schema": "canonical" if any(nodes.values()) else "empty",
        "nodes": nodes,
        "edges": edges,
        "totals": {"nodes": sum(nodes.values()), "edges": sum(edges.values())},
        "tickers": tickers,
    }


def format_status(status: dict[str, Any], where: str = "") -> str:
    """The human-readable report printed by ``inspect``."""
    lines = [f"FinGraph graph {where}".rstrip(), f"  schema: {status['schema']}"]
    lines.append(f"\nNodes ({status['totals']['nodes']})")
    lines += [f"  {t:<16}{n:>9}" for t, n in status["nodes"].items()]
    lines.append(f"\nEdges ({status['totals']['edges']})")
    lines += [f"  {t:<16}{n:>9}" for t, n in status["edges"].items()]
    lines.append(f"\nTickers ({len(status['tickers'])})")
    if not status["tickers"]:
        lines.append("  none")
    for t in status["tickers"]:
        lines.append(f"  {t['ticker']:<8}{t['name'][:28]:<30}filings {t['filings']:>3}  "
                     f"chunks {t['chunks']:>6}  facts {t['metric_facts']:>6}")
    return "\n".join(lines)


def inspect_main(argv: Sequence[str]) -> int:
    """``python -m sandbox_engine inspect [--db PATH] [--json]``."""
    from . import graph_store

    parser = argparse.ArgumentParser(prog="sandbox_engine inspect",
                                     description="Print node counts, edge counts and tickers.")
    parser.add_argument("--db", default=None, help="a graph file instead of HydraDB")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(list(argv))

    target = Path(args.db) if args.db else graph_store.graph_target()
    try:
        graph = graph_store.KnowledgeGraph(target)
    except Exception as exc:  # noqa: BLE001 - reported, never shown as an empty graph
        print(f"error: cannot open {target}: {exc}\nStart HydraDB (./run_hydradb.sh) and build: "
              "python -m sandbox_engine --reset", file=sys.stderr)
        return 2
    with contextlib.closing(graph):
        status = graph_status(graph.execute)
    print(json.dumps(status, indent=2) if args.json else format_status(status, str(target)))
    return 0
