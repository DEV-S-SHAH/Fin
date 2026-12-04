# ADR-0005: Text ranking is allowed only inside a graph-anchored, issuer-scoped candidate set

- **Status:** Proposed (2026-12-04). Needs a human to accept before any code is written.
- **Scope:** `sandbox_engine` retrieval for narrative and management-commentary questions. `india_graph` and `graphrag` are untouched.
- **Builds on:** ADR-0004 (graph-only default, extractive answers). **Does not contradict it:** the model-free default stands. This ADR refines the ranking ADR-0004 names as a weak spot.
- **Source:** `.scratch/professional-ingestion/issues/06-vector-vs-graph-adr.md` and the question-type router research.

## Context

Narrative and commentary questions ("does the 10-K cite competition as a risk?", "what did management say about X?") are answered by quoting the best sentence of each retrieved passage (ADR-0004). ADR-0004 records the weakness: passages that share many words with the question but answer a different one, and questions where no chunk is on topic. Transcripts, proxies and 8-K exhibits will add far more prose per company.

AGENTS.md section 2 forbids replacing graph traversal with vector-only retrieval and requires seed-protected traversal, company isolation and retrieval-assigned provenance. The repo has no embedding or vector code today (searched `sandbox_engine`, `graphrag`, `ingestion`).

## Decision

1. **The graph chooses the candidates; text ranking only orders them.** Candidates are `Chunk` and `Section` nodes reached by traversal from the seed ticker (`Company -> Filing -> Chunk / Section`, via `traversal.py` and `neighborhood()`), already filtered to the issuer. Ranking never searches the whole corpus and never chooses the company.
2. **Issuer scope is applied before ranking, not after.** The candidate set is built from one issuer's filings (`CompanyScope.is_single_company`). A cross-company question ranks each issuer's candidates separately and never merges the pools. The misattribution check is unchanged.
3. **Lexical first, embeddings only if it fails.** Start with a lexical scorer (BM25-style term weighting plus the section and item-code prior the extractive answer already uses). Add local embeddings only if the narrative benchmark (evaluation ticket) shows lexical ranking below its pass threshold. No external vector service in either case.
4. **The index is derived and disposable.** Keyed by chunk `id`, built per issuer from the Parquet tier or the graph, stored beside the issuer's data, rebuilt on demand. It adds no table, column or edge to LadybugDB, so there is no schema change and no writer contention. It is never a source of truth.
5. **A score is never provenance.** The tag on a returned passage is assigned by retrieval code from the node's source, as today. A similarity score may order passages and may be shown for debugging, but never raises or lowers a tag. Quotes still have to be verbatim spans (`verify_quotes`).
6. **Unscoped or empty candidate sets fail closed.** If the issuer has no ingested text for the question's document type (for example, no transcript), the answer is a GAP naming what is missing, not a nearest-neighbour guess from another document or issuer.
7. **Seed protection stays.** `_trim()` still protects seed nodes; the ranker may reorder but never drop a seed-anchored section the traversal guaranteed.

## Consequences

- Narrative answers improve where ADR-0004 says they are weakest, without a new store or a model call, and the answer stays model-free by default.
- Two ranking stages exist (traversal, then text). Tests must cover both, plus the anti-leak benchmarks.
- A per-issuer index is one more derived artifact to rebuild after an id change (see the cross-document identity decision, which forces a rebuild).
- Cross-document links come from graph edges, not similarity. Text ranking never creates an edge.

## Tests required (AGENTS.md section 7)

`test_multi_hop_traversal.py`, `test_neighborhood_priority.py`, `TestCompanyIsolation`, anti-leak benchmarks, `test_provenance.py`, and a new narrative-ranking set added to the evaluation benchmark.

## Alternatives considered

- **Corpus-wide vector search first, then graph expansion.** Rejected: it picks the company by text similarity, breaking company isolation and AGENTS.md section 2.
- **Do nothing; keep word-overlap ranking.** Viable for now and the fallback if the benchmark shows no gain, but ADR-0004 already lists its failure modes, and transcripts will make them more frequent.
- **A hosted vector database.** Rejected: new infrastructure and a second place where company scope could leak, for data this size (about 4.7k chunks across 3 companies today).
