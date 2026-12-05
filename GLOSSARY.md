# FinGraph

GraphRAG for US SEC filings. It parses 10-K, 10-Q and 8-K filings deterministically into one LadybugDB property graph, retrieves evidence by graph traversal plus text and vector search, and answers with provenance-tagged citations.

## Language

**Company**:
One US issuer, identified by (ticker, CIK). The ticker is the graph key; the CIK is the SEC identity.
_Avoid_: tenant, entity, symbol (alone)

**Filing**:
One SEC document, identified by CIK, accession number and form type (10-K, 10-Q, 8-K). Carries its filing date and period end.
_Avoid_: report, document, submission

**FiscalPeriod**:
A company's fiscal year or quarter, derived by code from the period end and that company's fiscal calendar.
_Avoid_: calendar quarter, reporting period

**MetricFact**:
One reported number: its canonical metric, the raw US-GAAP tag as filed, the value, unit, scale, the period it was measured over, and the provenance tag. Table line items and XBRL facts are both MetricFacts; `fact_origin` says which.
_Avoid_: metric, raw fact, line item, KPI

**XBRL-first numbers**:
Figures taken from SEC's Company Facts API rather than parsed out of filing HTML (`ingest --numbers xbrl`, ADR-0008). The HTML then supplies prose and segment tables only. `fact_origin` is `xbrl-api` for these rows and `derived` for arithmetic over them.
_Avoid_: API mode, structured mode

**CIK stamp**:
The canonical ten-digit CIK written on every issuer-owned node at staging time. A row without one, or one key staged for two issuers, is refused.
_Avoid_: tenant id, company key

**NarrativeChunk**:
A citable span of filing prose with its SEC item/section path (e.g. `Part I > Item 1A > Risk Factors`), its text, and an embedding vector. It is the only table with HNSW and BM25 indexes.
_Avoid_: passage, snippet, document chunk

**EXPLAINED_BY**:
A deterministic link from a MetricFact to the NarrativeChunks of the same filing that discuss it (MD&A first). Built by label match, never by a model.
_Avoid_: citation edge, similar-to

**Company isolation**:
Retrieval is scoped to one issuer. One database holds many companies; every traversal anchors on seed tickers, and every index search takes a `CompanyScope`.
_Avoid_: multi-tenant graph, global search

**Provenance tag**:
The evidence quality label assigned by retrieval code (STATED, DERIVED, INFERRED, EXTERNAL, GAP), never by the model.
_Avoid_: confidence score, citation grade, quality flag

**Direct answer**:
An answer to a question that needs no graph analysis (a greeting, the company catalogue, or a finance concept with no issuer, period or figure in it), served on the `GENERAL` route without reading any filing. Every sentence is tagged EXTERNAL, so it reduces to QUALIFIED (ADR-0003).
_Avoid_: chit-chat mode, LLM fallback, general route answer

**Graph analysis**:
Answering from an issuer's own filings in the knowledge graph: the KNOWN route (fact resolver or model over retrieved evidence) or the COLD_START route. Required whenever a question names an issuer, a period or a filed figure.
_Avoid_: RAG, search, lookup

**Fiscal year end**:
The last day of a company's financial year, per company (AAPL Sep 30, MSFT Jun 30, TSLA Dec 31). Never assumed to be universal.
_Avoid_: financial year close, accounting year end

**Staging**:
The Arrow/Parquet spill between parse and load. The loader reads it in bounded batches, so a load stays inside the RAM budget.
_Avoid_: cache, buffer pool

**Single writer**:
At most one process writes a `.lbug` file at a time; enforced by an exclusive writer lock. Readers may run concurrently.
_Avoid_: mutex, transaction lock
