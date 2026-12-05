# ADR-0009: Parallel hybrid retrieval scoped by CIK, and XBRL-first cold start

- **Status:** Accepted (2026-12-05).
- **Builds on:** ADR-0005 (scoped text ranking), ADR-0007 (one pipeline), ADR-0008 (XBRL-first numbers, CIK on every node).

## Decision

1. **A query plan, not a route.** `query_plan.plan_query` returns a closed, validated `QueryPlan`: issuers as `(ticker, CIK)`, canonical metrics, fiscal periods (labels on the issuer's own calendar), and one intent (`lookup`, `comparison`, `causal`, `screening`). `QueryPlan.from_dict` applies the same checks to a plan from any other source. KNOWN / COLD_START stays as a property of each issuer, decided by the engine.
2. **Three paths in parallel** (`hybrid_retrieval.HybridEngine`): exact Cypher over `MetricFact` (`m.cik = $cik`) with `Decimal` delta / % change / ratio (`fact_math`, `DERIVED`, arithmetic shown); `indexes.search_narrative` (candidates traversed `Company{cik} -> Filing` and narrowed to the fiscal period, then BM25 + HNSW fused by `rrf_fuse`); one-hop `EXPLAINED_BY` expansion with the CIK on both ends.
3. **Cold start**: an issuer not in the graph has its XBRL Company Facts fetched once, inside the Tier-1 budget (2.5s total, 2.0s socket, unchanged), into `coldstart_overlay.FactsOverlay` (LRU-bounded, TTL, single-flight). Its narrative is a named GAP and background ingestion is queued. `sec_facts.fetch_concept` is now served from that one document instead of one request per tag.
4. **Isolation checked before synthesis**: `enforce_isolation` raises `CrossCompanyLeakError` for any row whose CIK/ticker differs from its bucket or whose bucket is not in the plan; `scope_evidence` blocks other-issuer evidence on the model path.
5. **Quotes are `EXTERNAL`**, held in `Bundle.quotes`, never in the fact table.

## Consequences

- No schema change. Legacy rows with `cik = ''` (pre-ADR-0008) match no CIK-scoped path until re-ingested: a gap, not a leak.
- The KNOWN model path still builds its prompt through `Retriever`; only the isolation check was added there. Moving it onto the engine is a separate decision.
- A Company Facts document for a very large filer can exceed the 2.5s budget on a slow link; that is reported as a gap and the late fetch still fills the overlay.
