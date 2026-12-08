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
