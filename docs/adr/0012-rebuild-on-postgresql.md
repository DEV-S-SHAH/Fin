# ADR-0012: Rebuild the platform on PostgreSQL with a local embedding model

- **Status:** Accepted (2026-12-08), by the project owner
- **Supersedes, at cutover:** the storage and single-pipeline decision in ADR-0007
- **Plan:** `.scratch/adaptive-rag/spec.md`

## Context

The product is to be one platform that picks among several kinds of retrieval per question. The
current engine answers from the LadybugDB graph; its keyword and vector search is built but not in
the answer path, and its `HashingEmbedder` matches words, not meaning.

Upgrading in place was recommended and the owner chose the rebuild.

## Decision

- New code lives in `app/`, storing everything in PostgreSQL with `pgvector`.
- Chunks are embedded by `BAAI/bge-small-en-v1.5`, run locally. Parsing stays deterministic.
- `sandbox_engine/` stays the running product until `app/` meets the targets in the plan. Neither
  imports the other.

## Consequences

- Until cutover there are two pipelines, and AGENTS.md describes only the old one.
- These AGENTS.md invariants bind `app/` too: retrieval assigns provenance, a retrieval names one
  company, writes are idempotent, a failed read is an error and not "no data", fiscal calendars are
  per company, and live SEC fetches have a 2.5 s budget.
- Running `app/` needs a one-time model download (see the amendment for the database).

## Amendment (2026-12-08): one self-creating database, fetched on demand

Asked for by the owner:

- PostgreSQL is installed by pip (`pixeltable-pgserver`) and created on first use. Docker is not
  needed. `FINRAG_DSN` selects another server.
- No daily job. A question fetches what it needs from SEC; a topic is rechecked after a day.
- The graph is two tables (`node`, `edge`) in the same database, built from Forms 3, 4 and 5.
- The owner's own documents are stored as `private` and labelled `EXTERNAL`.
- LadybugDB is removed only after this has been tested and the web app runs on it.

First-time fetching of a company is ingestion and takes longer than the 2.5 s live-answer budget.
That budget is not yet enforced anywhere in `app/` and must be before it serves the web app.

## Amendment (2026-12-08): PDF parsing

The owner asked for LiteParse and OCRia-nano-1. LiteParse (Apache-2.0) replaces `pypdf`. The OCR
weights carry a modified Open RAIL-M licence with revenue and competing-product limits, which must
be reviewed before commercial use. SEC HTML filings keep the project's own parser.

## Amendment (2026-12-08): the current engine can run on PostgreSQL

Asked for by the owner, as a trial before deciding whether to remove LadybugDB.

- `FINGRAPH_GRAPH=postgres` makes `sandbox_engine` build and serve its graph from PostgreSQL.
  Without it nothing changes.
- The schema (`buffer.py`), the Parquet spill and the Cypher queries are shared. One table per node
  and relationship table; `cypher_sql.py` translates the Cypher subset the engine uses and raises on
  anything else.
- `pip install -r app/requirements.txt` supplies PostgreSQL. It is created under
  `$FINGRAPH_DATA_DIR/pgdata`; `FINGRAPH_PG_DSN` selects another server (version 15 or later).
  `FINGRAPH_PG_SCHEMA` (default `engine`) names the schema.
  Delete that folder, or drop the schema, to rebuild from nothing: as with the `.lbug`
  file, `--reset` does not.
- `sandbox_engine` does not import `app/`, and each keeps its own tables.

```bash
FINGRAPH_GRAPH=postgres python -m sandbox_engine --reset
FINGRAPH_GRAPH=postgres python -m ui.fingraph --port 9100 --no-browser
```

CI installs only `requirements.txt`, so the comparison tests skip there; run them locally.

Still LadybugDB-only, to be ported or dropped before it is removed:

- imports at start-up: `graph_store.py` imports `ladybug`, and `__main__.py` and `ingestion.py`
  import the loader, schema and backup modules that need it;
- keyword and vector search (`indexes.py`, used by `hybrid_retrieval.py`; not in the answer path);
- `inspect`, `--backup`, `tools/drain_staging.py`, `tools/repair_event_codes.py`;
- the in-process benchmarks that name `data/sandbox.lbug`;
- the tests that build a `.lbug` graph, including `tests/test_pg_graph.py`, which uses it as the
  reference.
