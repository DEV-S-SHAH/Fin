# ADR-0001: FinGraph becomes India-first, all-listed-company, inside `ui/fingraph`

- **Status:** Superseded by ADR-0007 (2026-12-05). Was: Accepted (2026-12-01). Open questions are tracked in `.scratch/india-universal/spec.md` §13.
- **Spec:** `.scratch/india-universal/spec.md`
- **Supersedes (in part):** `INDIA_DESIGN.md` §1 *Scope* ("India only, single region"), §3/§4 *Chat UI / Tech stack* (React + Vite + FastAPI), §5 *Launch scope* (NIFTY 50), §5 *Persistence boundary* ("nothing persists between sessions").

## Context

FinGraph has two working halves that never meet:

- `ui/fingraph` (vanilla JS + `server.py`) is the only web UI. It is wired only to the US SEC pipeline (`sandbox_engine` + LadybugDB).
- `india_graph` is a library. It has NSE/BSE/MCA/Google/Yahoo sources, a per-session NetworkX graph, retrieval-assigned provenance and `grade_answer()`. Its FastAPI layer and its React `frontend/` were deleted. India answers come from a deterministic template, with no LLM and no price or technical data. The launch scope is NIFTY 50, and only cached tickers resolve to a CIN.

We want an India-first product that covers every NSE/BSE-listed company inside the existing UI, plus a multi-agent "research view" modelled on TradingAgents (analysts → bull/bear debate → manager → risk panel).

## Decision

1. **Two pipelines stay separate.** `india_graph` remains its own pipeline beside `sandbox_engine` and `graphrag`. In v1, `india_graph` does not open, read or write any LadybugDB (`.lbug`) file and does not import `sandbox_engine` write paths (`buffer`, `loader`, `drain_staging`, `store`). `ui/fingraph` reaches it only through a thin adapter (`ui/fingraph/india_api.py`) on the existing server, with no business logic in handlers. No FastAPI, no second web server and no React frontend.
2. **Market model.** `Market = US | IN`, chosen in the UI and carried on every request. The market selects the pipeline. It never merges code paths.
   - US identity stays `(ticker, CIK)`.
   - IN identity is `IndiaCompanyId = (CIN, NSE symbol, BSE code, ISIN)`. The CIN is canonical. Symbol, code and ISIN are aliases, and any of them may be blank except ISIN. If the CIN cannot be resolved, the company binds on its ISIN with an explicit `cin_unresolved` flag. **A CIN is never guessed.**
3. **Ephemeral session graph plus an optional company cache.** The session graph stays in memory, holds one company, is built just in time and is destroyed on TTL or logout. A separate, optional, on-disk **company cache** keeps per-company metadata and parsed Source records only, with a TTL per source and atomic `.tmp` → `os.replace` writes. It never stores graphs, answers, user questions, raw payloads or provenance tags. Cached records are replayed through the same `GraphWriter`, so provenance is still assigned on read.
4. **Provenance by source, assigned by code** (extends `provenance_for_source`):

   | Origin | Tag |
   |---|---|
   | NSE, BSE, MCA, SEBI (filings, master data, text-layer pages of exchange documents) | STATED |
   | Yahoo Finance, Google Finance, news/RSS, any unknown named source (fails closed) | EXTERNAL |
   | Ratios, growth rates, technical indicators, sentiment scores, report diffs computed locally, with inputs recorded | DERIVED |
   | OCR-transcribed document pages | INFERRED |
   | Analyst-agent / debate / manager sentences | graded by `grade_answer()`. INFERRED only if hedged **and** citing STATED/DERIVED evidence. Unhedged forward claims or uncited sentences are GAP and are removed. |

   Agent output is never citable evidence. Later agents may read earlier reports as context, but they may cite only evidence-block tags.
5. **Research, not advice.** The research view ends in a **research stance** (Bullish / Neutral / Bearish, with a confidence level), never BUY/SELL/HOLD, a target price or position sizing. A deterministic post-filter enforces this in code, not only in the prompt. Every research output carries the SEBI disclaimer. Simulated trades and P&L-based learning are out of scope.
6. **Indian conventions by default (market = IN).**
   - The fiscal year runs April to March and is named by the year it ends: FY2027 = 1 Apr 2026 to 31 Mar 2027. Per-company overrides are allowed.
   - Period labels look like `Q1FY26`, `H1FY26` and `FY26`.
   - Amounts are stored in rupees and shown in INR with lakh/crore formatting and Indian digit grouping.
   - Timestamps are stored with an offset and shown in IST (UTC+05:30).

## Consequences

- **Positive:** No LadybugDB schema change and no single-writer contention from India, and US behaviour is untouched. Covering "all companies" costs nothing up front, and repeat visits are fast through the cache. The provenance contract and company isolation carry over unchanged.
- **Negative:** India facts cannot join US graph traversal or federated queries in v1. Two retrieval stacks must keep the same provenance semantics (`sandbox_engine/provenance.py` and `india_graph/provenance.py`). The first visit to a cold company depends on live scraping, which can be slow or blocked.
- **AGENTS.md follow-ups** (spec issue 14): add `india_graph` to §3, add the India SSRF hosts to §8, add the research-not-advice rule, list the India research agents as allowed LLM use in §5, and add the India test table to §7.
- **Revisit when:** we need cross-market queries, nightly pre-ingestion of all ~5,000 companies, or a licensed data vendor. Each of those would need a new ADR covering LadybugDB node types for India.

## Alternatives considered

- **Ingest India into LadybugDB now.** Rejected for v1. It needs new node types (an escalation trigger in AGENTS.md §11), conflicts with the single-writer rule during live browsing, and pre-ingesting ~5,000 companies runs into the scraping-legality question.
- **Revive FastAPI + React.** Rejected. It duplicates auth, rate limiting, SSRF and rendering that `ui/fingraph` already has.
- **Adopt LangGraph for agents.** Deferred. Plain Python orchestration is enough for a fixed DAG with bounded debate rounds, and it keeps tests deterministic with `HeuristicClient`.
