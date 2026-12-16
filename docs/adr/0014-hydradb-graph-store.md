# 0014. HydraDB stores the graph; queries run on an in-memory copy

Date: 2026-12-16
Status: accepted. Replaces LadybugDB and PostgreSQL (ADR-0012's storage choice).

## Decision

[HydraDB](https://github.com/hydra-db/hydradb) is the only database. It runs locally in Docker
(`run_hydradb.sh`), so everything stays on the user's computer.

Querying it directly was too slow: each round trip took 0.2-2 s and a question needs 10-25,
so some answers took 6-21 s. A server therefore copies the graph into in-memory SQLite once
at start (about 4 s for the sample graph) and answers from that copy, translating the engine's
Cypher (`cypher_sql.py`, `memory_graph.py`). `app/` does the same, one company's passages at a time.

## Consequences

- The graph must fit in memory, and a running server does not see a later load until restarted.
- No multi-statement transactions: a load that is interrupted is completed by running it again.
- HydraDB keeps one relationship per (source, type, target); parallel arcs use numbered types.
- A full load takes about 90 s.
- Text search is BM25 plus cosine, computed in Python over one company's passages.
- Tests build graph files with the same in-memory engine and need no Docker.
- Elastic License 2.0: HydraDB may not be offered to others as a hosted or managed service.
  Distributing an app that users run themselves is not that; get legal advice before a hosted product.
