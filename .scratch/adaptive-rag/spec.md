# Adaptive RAG for US stock research: architecture and build plan

Status: proposal, 2026-12-08. Clean-sheet design: it does not assume or assess any existing code.

## 1. Product

Ask a question about a US-listed company and get an answer where every claim links to its source, or a plain "the sources do not say".

**Assumptions to confirm** (changing one changes the design):

- A public web app, free to users, with $0 monthly running cost.
- Research, not advice: no buy, sell or price-target output.
- Start with the S&P 500 and 5 years of filings, then widen.
- One developer.

## 2. Three limits that shape everything

1. **Yahoo Finance is not licensed for a public product.** The [yfinance docs](https://ranaroussi.github.io/yfinance/) say the data is for personal use, and Yahoo has no official public API. Use it for local and personal use only, behind a switch that is **off** in any public deployment.
2. **FRED does not fit a RAG system.** Its [terms update](https://news.research.stlouisfed.org/2024/06/weve-updated-our-terms-of-use-action-requested/) bars caching or storing content and use in developing AI systems. Take macro data from the agencies that publish it.
3. **Free model quotas are tiny.** Secondary sources put [Groq's free tier](https://benchlm.ai/free-tier/groq) near 200,000 tokens a day. At about 6,000 tokens per written answer, that is **about 30 answers a day for all users together**. So most questions must be answered without a hosted model.

Rule that follows: **code computes, retrieval finds, the model only reads and writes.**

## 3. Data sources

| Source | Gives | Conditions | Public app? |
|---|---|---|---|
| SEC EDGAR filings | 10-K, 10-Q, 8-K (press releases in exhibit 99), DEF 14A, 20-F, Forms 3/4/5, 13F | No key; [at most 10 requests/s and a declared User-Agent](https://www.sec.gov/os/accessing-edgar-data) with a contact | Yes |
| SEC XBRL APIs and nightly bulk ZIPs | Reported financial facts (`companyfacts.zip`), filing index (`submissions.zip`) | Same | Yes |
| SEC Financial Statement and Notes data sets | Segment and other dimensional facts, which `companyfacts` leaves out | Same | Yes |
| BLS, BEA, US Treasury, Federal Reserve Board | CPI, jobs, GDP, yields, rates | US government data; check each API's terms | Yes |
| GDELT | News metadata and links | Open with attribution; store headline and link, not article text | Yes |
| Company investor-relations pages | Presentations, some transcripts | Copyright and robots rules vary by site | Link only |
| Yahoo Finance (`yfinance`) | Prices, ratios, news | Personal use; unofficial, can break without notice | **No** |

**Prices in the public app.** I know of no free source that clearly allows redistribution. Choose one:

- Show an embedded third-party chart widget. Its numbers never enter answers. (Recommended; check the widget's terms.)
- Let users add their own market-data API key, if that provider's terms allow it.
- Buy a licence later.

Until then, price-based ratios such as P/E are unavailable in public answers.

**Not available free:** complete earnings-call transcripts and analyst estimates. The product should say so when asked. Earnings press releases in 8-K filings are the substitute.

## 4. Architecture

```mermaid
flowchart TB
  subgraph Ingest["Ingestion (scheduled, no hosted model)"]
    S[Source adapters] --> R[(Raw files, content-hashed)]
    R --> P[Parse: sections, tables, XBRL]
    P --> N[Normalise: issuer, period, metric]
    N --> E[Embed and extract links]
  end
  E --> DB[(PostgreSQL: facts, chunks, vectors, full text, graph edges)]
  subgraph Ask["Question path"]
    Q[Question] --> U[Understand: companies, periods, intent]
    U --> PL[Plan: pick retrievers]
    PL --> RT[SQL, hybrid text, graph, live]
    RT --> G[Evidence check]
    G -->|weak, retry once| PL
    G --> W[Compose or write]
    W --> V[Verify every claim]
    V --> A[Answer with citations]
  end
  DB --> RT
  M[Model gateway: rules, local model, free APIs] -.-> U
  M -.-> W
```

### One database

PostgreSQL with `pgvector` holds everything. One system to run, back up and keep consistent, and company and period filters apply to every kind of search.

- Keyword search: start with built-in full text. It is not true BM25; add a BM25 extension only if evaluation shows it matters (check its licence).
- Graph: an `edges` table and recursive queries. Move to a graph database only if real questions need deep traversal that this cannot serve in time.

### Data model

| Table | Key columns |
|---|---|
| `issuer` | CIK (primary identity), tickers, name, SIC code, fiscal year end |
| `filing` | accession number, CIK, form, filed date, period end, amends |
| `fact` | CIK, canonical metric, XBRL tag, value, unit, period start and end, dimensions, accession |
| `metric_map` | canonical metric to XBRL tags, with priority |
| `section` | accession, item (for example 1A, 7), text |
| `chunk` | section, text, offsets, embedding, search vector, CIK, period |
| `edge` | subject CIK, relation, object, accession, quoted source text, origin (structured, rule or model), confidence |
| `market`, `macro` | series or CIK, date, value, source, retrieval time, licence class |
| `news` | CIK, headline, link, publisher, published time, licence class |

Licence class is one of `public` (may be shown and stored), `link-only` or `personal` (excluded from public builds).

Every row that can appear in an answer carries its source and date. Ticker is never the identity: tickers change and get reused.

### Ingestion

1. Backfill from the SEC bulk ZIPs; poll the filing index for new filings.
2. Keep raw files unchanged; every later step can be rebuilt from them. Re-running a step creates no duplicates.
3. Split by filing item, then by paragraph (about 350 tokens, so text plus prefix stays within the embedding model's 512-token limit). Split long tables by rows, repeating headers and units. Prefix each chunk with company, form, period and section before embedding. Keep a link to the parent section.
4. Edges come from structured data first (officers and owners from Forms 3/4/5, holdings from 13F, subsidiaries from exhibit 21). 13F identifies securities by CUSIP, not CIK, so it needs a mapping step (evaluate OpenFIGI and name matching, check their terms, leave unmatched holdings unlinked), then rules, then a local model for supplier, customer and competitor mentions. A model-made edge must carry the sentence it came from.

Known traps, each needing a test:

- Fiscal years differ by company; never assume calendar quarters.
- Q4 is usually not filed on its own: derive it as full year minus nine months, only for additive flows such as revenue or cash flow (not per-share values or average share counts), and label it derived.
- Companies change XBRL tags between years and invent their own.
- Restatements and amendments: keep both, default to the latest, allow "as originally reported".
- Foreign issuers file 20-F and 6-K, often under IFRS.

**Size estimate** (verify in Phase 0): 500 companies x 5 years x about 700 chunks is about 1.75 million chunks. With 384-dimension vectors that is under 20 GB with indexes.

## 5. Question path

### Understand

Produce a typed plan: companies (CIKs), periods, metrics, intent, and whether live data is needed. Use rules and a company/metric dictionary first; call a small model only when rules are unsure. If the company is ambiguous, ask the user.

### Route

| Question type | Example | Retrieval | Model needed |
|---|---|---|---|
| Figure | "Apple FY2025 revenue?" | SQL on facts | No |
| Calculation or trend | "NVIDIA gross margin over 5 years" | SQL plus Python | No |
| Screen or ranking | "S&P 500 software firms with growth over 20%" | SQL | Only to parse |
| Passage | "What does Tesla say about tariffs?" | Hybrid text search | Optional (can quote) |
| Change over time | "What risks are new this year?" | Align the two sections, diff | Optional |
| Relationship | "Who depends on TSMC?" | Graph, then fetch source passages | Optional |
| Comparison | "Compare AMD and Intel R&D" | One sub-plan per company, then merge | Yes |
| Why / explanation | "Why did Intel's margin fall?" | SQL for the change, text for the reasons | Yes |
| Theme across companies | "How are banks discussing office loans?" | Precomputed sector summaries plus search | Yes |
| Fresh events | "Any 8-K from Boeing this week?" | Live EDGAR, news | Optional |
| Price or valuation | "What is Microsoft's P/E?" | Market adapter plus SQL; local use only, public app says unavailable | No |
| Macro | "How has CPI moved this year?" | SQL on agency data | No |
| Advice | "Should I buy NVDA?" | Decline; offer the facts | No |

A question can need several rows. The plan is a list of retrieval steps that run in parallel. Every company-specific step must name its CIK, and a retriever rejects one that does not. Live fetches get a 2.5 s budget; on timeout the answer states what is missing.

### Which RAG types, and when

"All types" should mean each one earns its place by raising an evaluation score. Each is a plug-in behind one interface: `retrieve(step) -> list of Evidence`.

| Type | Role | Phase |
|---|---|---|
| Structured (SQL over facts; no free-form text-to-SQL, only parameterised templates) | All numbers | 1 |
| Sparse (keyword) | Names, codes, exact phrases | 2 |
| Dense (vector) | Meaning-based matches | 2 |
| Hybrid fusion (reciprocal rank fusion) and reranking | Default for text | 2 |
| Parent-document and contextual chunks | Enough context around a hit | 2 |
| Temporal | Filter by period; diff between periods | 2 |
| Adaptive (router) | Choose the above per question | 3 |
| Conversational | Resolve follow-ups ("and for AMD?") into a full plan before retrieval | 3 |
| Query decomposition | Comparisons and multi-part questions | 3 |
| Corrective (check evidence, retry once or refuse) | Weak retrieval | 3 |
| Live | Filings and news newer than the index | 4 |
| Graph, local (neighbours of a company) | Relationships | 5 |
| Graph, global (community summaries) | Sector themes | 5 |
| Agentic (bounded tool loop) | Open-ended research reports only; capped steps and tokens | 6 |
| Multi-query, HyDE | Add only if recall tests show a gap | Experiment |
| Hierarchical tree summaries (RAPTOR) | Only if section summaries are not enough | Experiment |
| Self-RAG (fine-tuned), multimodal | Cost too high for $0 | Not planned |

Graph retrieval comes late on purpose, although it is the approach you use today: figures and text answer more question types, and graph edges are built from the parsed filings.

### Verify

- Retrieval code assigns each piece of evidence its source tag; the model can cite only tags it was given, and code (not the model) grades the claims.
- Every sentence must cite evidence, and the evidence must belong to the company named.
- Reported numbers must match the source in unit, scale and period, allowing only the displayed rounding. Calculated numbers (margins, growth) must be reproduced by code from cited inputs. A mismatch removes the sentence.
- Text claims are checked by a small local entailment model.
- Each claim is labelled supported, partly supported or unsupported; unsupported claims are removed and the answer says that something was removed. If nothing supported remains, it refuses.
- A failed data read is an error, never "no information found".

## 6. Models and stack

All local models run on CPU. Pick exact versions in Phase 0 by measuring on our own questions.

| Part | Choice |
|---|---|
| Language | Python for backend and ingestion; TypeScript for UI |
| API | FastAPI with streaming |
| Database | PostgreSQL + `pgvector` |
| Embeddings | A small open model (candidate: `bge-small-en-v1.5`) |
| Reranker | A small cross-encoder (candidate: `bge-reranker-base`), top 30 only |
| Filing parser | Evaluate `edgartools` before writing a parser |
| Orchestration | Plain typed Python; no framework until it removes real code |
| Jobs | Scheduler plus a job table in PostgreSQL |
| UI | React with a source viewer that highlights the cited passage |

**Model gateway**, in order: no model (templates and quotes), then a local model through Ollama, then free hosted tiers, then the user's own API key. It tracks quota, caches answers by question plan and data version, and falls back to quoted evidence when quota runs out.

On a free public host the local writing model is likely too slow, so written comparisons and explanations are limited to the hosted quota (about 30 a day on the figure above). Past that, users get quoted evidence or use their own key. Research reports require the user's own key.

- Free hosted limits change often; keep them in configuration and read them from each provider's console.
- Google's free Gemini tier may use your prompts to improve its products (reported by secondary sources; confirm in [Google's terms](https://ai.google.dev/gemini-api/terms)). Tell users before sending their text to any provider.

**Hosting.** Build and index on your own machine. For a free public host, Oracle's Always Free Arm tier was [reportedly cut to 2 cores and 12 GB](https://terminalbytes.com/oracle-cloud-free-tier-changes-2026/); confirm in the console. That is enough for the database and API, not for a good local writing model. A laptop-built index can be copied up.

## 7. Safety

- Filings and news are untrusted input: never let their text act as instructions. The writing model gets no tools; the research agent gets only read-only retrievers over indexed data, with no free URL fetching.
- Outbound requests only to an allow-list of hosts; block private addresses.
- Per-user rate limits; shared SEC request limiter.
- State "not investment advice" and get legal advice before public launch.

## 8. Evaluation (built first, not last)

- **Golden set:** 150 questions across the route table, answers checked by hand against filings, including ones that must be refused.
- **External check:** the open [FinanceBench](https://github.com/patronus-ai/financebench) sample, for internal testing only (check its licence).

| Measure | Proposed target |
|---|---|
| Figure answers exactly right | 98% |
| Right passage in top 10 | 85% |
| Cited source really supports the claim | 95% |
| Another company's data used by mistake | 0 |
| Unanswerable questions refused | 90% |
| Time to answer without a hosted model, 95th percentile | under 3 s |

Every new retriever is compared with the previous setup on this set. No gain, no merge.

## 9. Build plan

Each phase ends in something usable. Durations are rough estimates for one full-time developer.

| Phase | Build | Done when | Weeks |
|---|---|---|---|
| 0. Prove it | Golden set; parse 10 diverse companies; measure embedding speed, index size, reranker and local model speed on the target host | Numbers replace the estimates here | 1-2 |
| 1. Figures | EDGAR and XBRL ingestion (facts for all S&P 500 from bulk files), `metric_map`, SQL retriever, local-only Yahoo adapter, API, minimal UI with citations | Figure target met on 50 hand-checked companies | 3 |
| 2. Text | Section parser, chunks, keyword + vector + fusion + reranker, period diff; S&P 500 text backfill | Passage target met | 3 |
| 3. Adaptive | Router, decomposition, corrective retry, model gateway, verifier | Citation and refusal targets met | 3 |
| 4. Fresh | New-filing polling, on-demand ingestion of any other SEC filer, macro, news, widgets | New 8-K answerable within 1 hour | 2 |
| 5. Graph | Edges from structured forms, then extraction; local and global graph retrieval | Relationship questions beat Phase 3 | 3 |
| 6. Reports and launch | Bounded research agent, auth, limits, monitoring, backups | All targets met on the public host | 3 |

### Test seams

Write tests first at these boundaries, using saved source files so tests run offline:

1. `adapter.fetch(request) -> raw document`
2. `parse(raw) -> sections, facts`
3. `understand(question) -> plan`
4. `retrieve(step) -> evidence`
5. `verify(draft, evidence) -> labelled claims`
6. `answer(question) -> answer` (end to end, model faked)

### Layout

```text
app/
  sources/     one adapter per source, each declaring its licence class
  ingest/      parse, normalise, chunk, embed, edges
  store/       schema, migrations, queries
  retrieve/    one module per retriever
  answer/      understand, plan, check, compose, verify
  models/      gateway, quota, cache
  api/
web/
evals/
tests/
```

The licence class lets the public build exclude restricted sources by configuration, with a test that proves it.

### First tickets

In [`issues/`](issues/), one file each.

## 10. Open decisions

1. Public app, or personal tool? A personal tool can use Yahoo prices and ratios freely within its terms.
2. Where do prices come from in a public version (section 3)?
3. Is sending user questions to a free hosted model acceptable, given the data-use terms?
4. S&P 500 first, or a smaller set of sectors in more depth?
