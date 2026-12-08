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
- Running `app/` needs Docker (or a PostgreSQL with `pgvector`) and a one-time model download.
