# ADR-0007: One US-only pipeline and one canonical LadybugDB schema

- **Status:** Accepted (2026-12-05).
- **Supersedes:** ADR-0001 (India-first FinGraph) in full, and ADR-0006 (shared provenance contract) as drafted. ADR-0006's `provenance_core` extraction existed to share the grader with `india_graph`; with `india_graph` gone there is nothing to share, and the work is parked in a git stash, not merged.
- **Amends:** ADR-0005 decisions 3 and 4 (see Consequences). Decisions 1, 2, 5, 6 and 7 stand.
- **Scope:** the whole repository.

## Context

FinGraph had three code paths: `sandbox_engine` (US SEC, deterministic), `graphrag` (generic LLM PDF extraction) and `india_graph` (NSE/BSE/MCA, in-memory). They shared a database file at most, and each carried its own entity resolution. The US schema itself had two vocabularies (a "blueprint" one and the engine one, translated at query time), about 40 node tables and 60 edge tables, most of which no answer path reads, and two parallel fact tracks (`Metric` table line items and `RawFact` XBRL facts). For an open-source release this reads as three products.

## Decision

1. **One pipeline.** `india_graph`, `graphrag`, the legacy `ingestion` orchestrator, its PDF loader and the graphrag-based SEC tools are deleted. `ingestion/` keeps only the company registry (fiscal calendars) and SEC acquisition, which the US retrieval path imports.
2. **One canonical schema**, defined once in `sandbox_engine/buffer.py` and applied by `ddl.py`:
   - Nodes: `Company`, `Filing`, `FiscalPeriod`, `MetricFact`, `NarrativeChunk`.
   - Supporting nodes the answer path still reads: `Segment` (dimensional breakdowns), `Section` (SEC item hierarchy), `Event` (8-K items), `RiskFactor`, `CausalRelation` and `StandardizedConcept`.
   - Edges: `SUBMITTED` (Company to Filing), `REPORTS_METRIC` (Filing to MetricFact), `HAS_CHUNK` (Filing to NarrativeChunk), `EXPLAINED_BY` (MetricFact to NarrativeChunk), plus the supporting edges.
   - `MetricFact` merges `Metric` and `RawFact`: one row per reported number, with the canonical metric, the raw US-GAAP tag, value, unit, scale, period start and end, and `provenance_tag`. `fact_origin` records whether it came from a statement table or from XBRL.
   - Every other table (insiders, holdings, supply chain, exhibits and so on) was written but never read, and is dropped.
3. **Native indexes on `NarrativeChunk`:** an HNSW vector index on `embedding` and a BM25 full-text index on `text` (LadybugDB `vector` and `fts` extensions). Both are derived and are rebuilt after every bulk load, because the FTS index is static.
4. **Single writer, staged, bounded.** Writes go parse, Arrow/Parquet staging, then idempotent bulk load under an exclusive writer lock. The loader reads staging in batches sized from a 500 MB budget and caps the engine buffer pool.
5. **Visible state.** `python -m sandbox_engine inspect` and `GET /api/status` report node counts, edge counts, index state and indexed tickers.

## Consequences

- **Breaking:** an existing `.lbug` built with the old schema is rejected with a rebuild instruction (`LegacySchemaError`). Delete the database file and its `.wal`, then run `python -m sandbox_engine --reset`: `--reset` clears staging only and never deletes a database. A rename plus a merge is not migrated in place.
- **ADR-0005:** decision 4 ("adds no table, column or edge") no longer holds: `NarrativeChunk.embedding` and the two indexes are schema. Decision 3 ("lexical first") is superseded for ranking inside the candidate set: BM25 and vector scores are fused. Decision 1 and 2 are kept and enforced in code: a search takes a `CompanyScope`, builds its candidate set from that issuer's filings first, and only orders it. An index hit outside the scope is discarded.
- **Embeddings:** the default embedder is a deterministic feature-hashing embedder (no model, no network). It is lexical, not semantic. A real embedder plugs in through the `Embedder` protocol; changing its dimension needs a rebuild.
- **Provenance is unchanged:** `MetricFact.provenance_tag` is written by deterministic parsing (`STATED`); a similarity score never changes a tag.
- **Memory:** the 500 MB budget bounds what the loader controls, the engine buffer pool (at most 60%) and the Arrow batches it holds (`batch_rows_for`). It is not an RSS guarantee. The engine also allocates outside its pool in proportion to stored text, and sizes a vector column's node group up front (about 128 MB at 256 dimensions), so a pool under about 200 MB cannot load chunks at all. Measured on synthetic 2 KB chunks: 20,000 chunks load and index within the defaults (peak RSS about 1 GB, reported as `over_budget`); at 35,000 the HNSW and BM25 builds exhaust the 256 MB pool and the load report records `index_error` instead of failing the load. The committed corpus is about 4,700 chunks. Larger corpora need `LADYBUG_BUFFER_POOL_BYTES` raised and a larger budget.
- **Not done here:** the parser and `ufgs_extract` still build some collections that the buffer no longer writes; pruning that dead work is a follow-up. `query_ui.py` still translates a "blueprint" vocabulary (`FinancialMetric`, `DocumentChunk`) to engine names; collapsing it to the canonical names is a follow-up. `sandbox_engine/federation.py` (separate per-domain databases joined in memory) is unchanged. `REPORTS_METRIC` still carries `value` and `currency` on the arc as well as on `MetricFact`; the two are written from the same number, and dropping the arc copy means rewriting about 40 readers. Search is not yet wired into the answer path: `search_chunks` is the tested seam.
