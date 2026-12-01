# India-first, all-company FinGraph — prompt sequence

Status: ready-for-human

Paste the prompts into Claude Code one at a time, in order. Each one is sized
to be a single reviewable change. Don't start the next prompt until the current
one's tests pass and you have committed it.

## Where things stand (checked 2026-12-01)

- **FinGraph UI** (`ui/fingraph/`, vanilla JS plus `server.py`) is the only web UI. It is wired to the
  US SEC pipeline (`sandbox_engine`, LadybugDB, AAPL/MSFT/NVDA).
- **India Company Graph** (`india_graph/`) is a library. It includes NSE, BSE, MCA and Google
  Finance scrapers, a per-session NetworkX graph, provenance and grading, an all-NSE `directory.py`,
  and a Streamlit UI. Its FastAPI layer was deleted, and **nothing in `ui/fingraph` calls it**.
- India answers come from a deterministic template (`IndiaOrchestrator.answer`). No LLM is used,
  no analysis is done, and there is no price or technical data.
- The resolver handles only cached tickers ("MCA live lookup not yet wired"). The directory covers
  NSE only, and the BSE scrip list returns 403.
- **TradingAgents** (TauricResearch): the original Python version is a LangGraph pipeline. Analysts
  (market/technical, fundamentals, news, social sentiment) write reports. Bull and bear researchers
  debate them, a research manager decides, a trader proposes, and a three-way risk debate
  (aggressive, neutral, conservative) feeds a portfolio manager, who gives a final rating. Past
  decisions are reflected into memory. Current `main` is a TypeScript terminal assistant with
  Equity Research, Macro, Quant and Risk specialists that "researches and answers; does not
  trade". It routes data vendors by capability.

## What to borrow from TradingAgents, and what not to

| Borrow | Adapt for FinGraph | Do not borrow |
|---|---|---|
| Specialist analyst roles | Each analyst reads **only the evidence block** from retrieval. Provenance stays retrieval-assigned. | Analysts reading the raw web or inventing figures |
| Bull/bear debate and risk debate | Every debate turn is graded with `grade_answer()`. A GAP sentence is dropped or refused. | Ungraded free-text debate |
| Capability-routed data vendors | One `Source` seam (`india_graph/records.py`). Each vendor maps to a provenance tag. | Hard-coding one vendor |
| Reflection/memory | Saved, dated analysis reports per company (idempotent, atomic write) | Learning from P&L or simulated trades |
| Final "rating" | A **research view** with an evidence summary and a disclaimer | BUY/SELL calls. In India, personalised advice needs SEBI Research Analyst/RIA registration. Present the output as research, not advice. |

---

## Prompt 0: Clean baseline (do this first)

```
Read AGENTS.md. The working tree has a large uncommitted change set (india_graph/api deleted,
frontend/ deleted, india_graph/directory.py untracked, many staged files). Do not change code.
Run `git status`, then run the full offline suites:
  python -m unittest discover -s tests -p "test_*.py"
  python -m unittest discover -s sandbox_engine -p "test_*.py"
  PYTHONPATH=. python -m pytest tests/test_india_*.py -q
Report what passes and fails, and list any staged files that look like they should not be committed
(e.g. data/sandbox.lbug, benchmarks/results/.checkpoint_50.json, data/staging/*.jsonl, secrets).
Propose a .gitignore update and a commit plan grouped by area. Wait for my approval before committing.
```

## Prompt 1: Write the spec and ADR (no code)

```
Read AGENTS.md, INDIA_DESIGN.md, GLOSSARY.md and docs/adr/. Write .scratch/india-universal/spec.md
and a new ADR for: "FinGraph becomes India-first and covers every NSE/BSE-listed company, inside the
existing FinGraph UI (ui/fingraph), with a TradingAgents-style multi-agent research view."
Settle and record:
- india_graph stays a separate pipeline from sandbox_engine (no LadybugDB writes from india_graph in v1)
- Market model: Market = US | IN; Company identity IN = (CIN, NSE symbol, BSE code, ISIN)
- India session graph stays ephemeral, but add an optional on-disk per-company cache with TTL
  (metadata + parsed records only, atomic writes) so "all companies" is fast on repeat
- Provenance mapping per source (exchange/MCA = STATED, Yahoo/Google/news = EXTERNAL,
  computed ratios/indicators = DERIVED, OCR = INFERRED, analyst-agent conclusions = INFERRED only if hedged)
- "Research, not advice" policy (no BUY/SELL; a bullish/neutral/bearish research stance with a SEBI disclaimer)
- FY = Apr–Mar default, Q1FY26-style labels, INR with lakh/crore formatting, IST timestamps
Add new terms to GLOSSARY.md. List open questions for me at the end instead of guessing.
Then break the spec into issue files .scratch/india-universal/issues/NN-*.md that match the prompts below.
```

## Prompt 2: Serve India over HTTP from the FinGraph server

```
Read AGENTS.md (UI must not bypass domain boundaries) and ui/fingraph/server.py. The India FastAPI
layer was deleted. Expose india_graph through the existing FinGraph server instead, as a thin
adapter module ui/fingraph/india_api.py, with routes:
  GET  /api/india/companies/search?q=&limit=   (uses india_graph/directory.py)
  POST /api/india/session                      -> {session_id}
  POST /api/india/session/{id}/bind            {symbol} -> resolve CIN, bind
  POST /api/india/session/{id}/ask             {question} -> IndiaOrchestrator.answer()
  GET  /api/india/session/{id}/graph           nodes/edges for the graph view
  DELETE /api/india/session/{id}
Reuse SessionManager (TTL sweeper). Validate inputs (symbol regex, question length), apply the
existing auth/rate-limit patterns, never log secrets. No business logic in the handler.
Add tests in tests/test_india_api.py with mocked sources (no network). Run test_ssrf.py,
test_http_concurrency.py and tests/test_india_*.py.
```

## Prompt 3: Add a market switch (US | India) to the UI

```
Read ui/fingraph/studio/{index.html,app.js,company.js,store.js,api.js} and landing/markets.js.
Add a global Market toggle (US | India, default India, remembered in localStorage with try/catch)
to the studio header. When India is selected:
- company typeahead calls /api/india/companies/search (show symbol, name, exchange, ISIN)
- picking a company creates/binds an India session; chat calls /api/india/session/{id}/ask
- answers render with the existing provenance badges/VerdictBadge styles (STATED/DERIVED/…)
- graph view renders /api/india/session/{id}/graph using the existing graph.js
- show a "building graph from NSE/BSE/MCA…" progress state and per-source errors (blocked, empty)
- clearly label fixture data as SAMPLE DATA
Keep US behaviour unchanged. Do not merge the two pipelines' code paths in the backend.
Manually verify in the browser (python -m ui.fingraph --port 9100) and describe what you saw.
```

## Prompt 4: Cover every listed company (directory, BSE, resolver)

```
Goal: any NSE- or BSE-listed company can be picked, not just NIFTY 50.
Read india_graph/directory.py, resolver.py, scrapers/{nse,bse,mca}.py and their tests.
1. Directory: keep NSE EQUITY_L.csv; add NSE SME list and BSE scrip master (find a public
   endpoint/CSV that does not 403; if none, document it and leave a seam). Merge on ISIN, keep
   exchange + BSE scrip code per entry. Typeahead ranking: exact symbol > name prefix > fuzzy.
2. Resolver: wire the MCA live fallback that is currently "not yet wired": symbol -> ISIN ->
   company name -> CIN. If CIN can't be resolved, bind on ISIN with an explicit
   "CIN unresolved" flag rather than failing; never guess a CIN.
3. Remove the launch_scope=NIFTY_50 restriction everywhere it gates behaviour (keep the list
   only as the offline fallback).
4. Per-company fiscal calendar override (some Indian cos. use Dec FYE; banks/insurers fine with Mar).
SSRF: any new host must be added to SSRF_ALLOWED_HOSTS with a comment; run test_ssrf.py.
Tests: mocked CSVs with duplicates, ISIN merges, SME symbols, unresolved CIN.
```

## Prompt 5: Fundamentals and statements coverage

```
Read india_graph/sources.py, records.py, graph_writer.py, scrapers/nse.py, scrapers/bse.py.
Extend financial-results ingestion so a company graph holds, for the last 8 quarters and 5 FYs:
revenue, EBITDA, PAT, EPS, total assets, net worth, debt, cash-flow-from-ops (where filed),
standalone vs consolidated kept separate (never mix), period labelled Q1FY26 etc. from FiscalCalendar.
Prefer XBRL attachments from NSE/BSE results filings (deterministic parsing, zero LLM, like the
SEC parser rule). Add also: shareholding pattern (promoter / FII / DII / public, pledge %),
corporate actions (dividend, split, bonus, buyback), credit-rating announcements.
Then add a DERIVED ratios module (margins, YoY/QoQ growth, ROE, D/E, interest cover) that records
its inputs so evidence shows the arithmetic. Figures in INR; display helper for lakh/crore.
Tests with fixture XBRL; check consolidated/standalone separation and FY labelling.
```

## Prompt 6: Price and technical data

```
Add an India market-data Source (india_graph/sources.py seam) using Yahoo Finance via yfinance
(SYMBOL.NS, fallback SYMBOL.BO). Daily OHLCV for 2 years, cached to disk with TTL and atomic writes.
Provenance: prices = EXTERNAL. Indicators computed locally = DERIVED, with inputs recorded:
SMA50/200, EMA10, RSI14, MACD, Bollinger, ATR, 52-week high/low, drawdown, beta vs NIFTY 50 (^NSEI).
Add graph nodes PriceSeries/Indicator linked to the Company (company-isolated, CIN-stamped).
Add a price chart + indicator panel to the India company page in the UI (reuse existing chart code).
Respect timeouts and backoff with jitter; no network in tests (mock yfinance).
```

## Prompt 7: News and sentiment sources

```
Add an India news Source. Candidates: exchange announcements (already STATED) plus public RSS from
Indian business outlets and Google News RSS filtered by company name/symbol. Check each site's
terms/robots first and tell me which you chose and why before implementing. All news = EXTERNAL.
Store headline, outlet, published_at (IST), url, matched company; dedupe by URL hash; drop articles
that do not mention the bound company (company isolation - a story about a peer must not become
evidence for this issuer). Add a simple, deterministic sentiment score (lexicon based) as DERIVED,
not LLM. Add hosts to the SSRF allow-list. Tests: mocked feeds, isolation (peer-only article is
excluded), dedupe idempotency.
```

## Prompt 8: LLM synthesis for India answers

```
IndiaOrchestrator.answer() is template-only. Add an LLM synthesis path mirroring
sandbox_engine/coldstart_synthesis.py: the model receives only the evidence block from retrieve()
and may only cite its tags. Provenance stays retrieval-assigned. Run grade_answer() on the output;
any GAP sentence -> REFUSED; misattribution check on. Reuse the existing provider clients
(NVIDIA NIM / OpenAI-compatible / Anthropic / Gemini; HeuristicClient in tests). Keep the template
answer as the fallback when no key is configured. Prompt the model to use INR crore formatting and
Indian FY labels. Run tests/test_india_provenance.py, test_india_golden.py plus new synthesis tests.
```

## Prompt 9: Multi-agent research view (from TradingAgents)

```
Implement a TradingAgents-inspired research pipeline as a new module india_graph/agents/
(plain Python orchestration; do NOT add LangGraph unless you justify it to me first).
Roles, each a function over the SAME company-scoped evidence block:
  1. Fundamentals analyst   (financials + DERIVED ratios + shareholding)
  2. Technical analyst      (price + indicators)
  3. News/sentiment analyst (EXTERNAL news + sentiment)
  4. Filings/governance analyst (announcements, board meetings, pledges, ratings, auditor changes)
  5. Bull researcher and Bear researcher: N rounds of debate (config, default 2) over 1–4
  6. Research manager: summarises the debate into a stance (Bullish / Neutral / Bearish)
     with confidence and key evidence
  7. Risk panel (aggressive / neutral / conservative) lists risks and what would change the stance
Rules: every agent output goes through grade_answer(); ungrounded sentences are removed and listed
as GAP; numbers only from cited evidence; no BUY/SELL/target price; append the SEBI
"research, not investment advice" disclaimer. Stream progress over the existing SSE mechanism.
Deterministic tests with HeuristicClient: debate respects round limit, GAP removal, no
cross-company evidence, disclaimer present.
```

## Prompt 10: Research report UI

```
Add a "Research" tab on the India company page in ui/fingraph/studio that runs the pipeline from
Prompt 9 and shows, TradingAgents-style:
- a live agent timeline (each analyst/debater as a card with status, streamed via SSE)
- each analyst report with provenance badges and clickable citations to source (NSE/BSE URL + page)
- the bull vs bear debate in two columns, the research-manager stance, and the risk panel
- a GAP list ("what the corpus could not answer")
- export to Markdown/PDF, reusing ui/fingraph/studio/reports.js
Mobile-friendly, light/dark. Verify in the browser and describe the result.
```

## Prompt 11: Report memory and history

```
Persist each completed research report per company (data/india/reports/<CIN>/<ISO-date>.json,
atomic .tmp -> os.replace, idempotent on (CIN, date, config hash)). On a new run, show
"What changed since last report" by diffing stances, key metrics and new announcements; this diff
is DERIVED. This replaces TradingAgents' P&L-based reflection; do not add any trade/return-based
learning. Add a reports list in the UI per company. Tests for idempotency and the diff.
```

## Prompt 12: India peer comparison (with explicit cross-company scope)

```
Read the CompanyScope rules in AGENTS.md and ui/fingraph/compare/. Add India peer comparison:
the user picks 2–5 companies (or "sector peers" from the directory's industry field). Build one
isolated session graph per company; never merge them. Comparison rows cite each company's own
evidence; the misattribution check must flag a sentence that names company X but cites Y's
evidence. Same-basis rule: compare only like periods (same FY quarter) and same
consolidated/standalone basis, else show GAP. Wire it into the compare page with the Market switch.
Tests: anti-leak (company A terms must not appear in a B-only answer), basis mismatch -> GAP.
```

## Prompt 13: India golden queries and benchmarks

```
Extend tests/test_india_golden.py and benchmarks/ with an India suite covering ~30 queries over
offline fixtures for 5 companies across sectors (a bank, an IT co, an FMCG co, a PSU, an SME):
point lookups, QoQ/YoY derivations, FY-label correctness, shareholding, negative controls
(a figure that doesn't exist -> GAP), anti-leak between companies, a forward-looking unhedged
claim -> GAP, and the research pipeline's disclaimer and no-BUY/SELL check.
Report pass rate and latency. Do not weaken existing assertions to make anything pass.
```

## Prompt 14: Make India the default product, and update docs

```
Make India the default market on the landing page and studio (US stays available behind the
switch). Update the landing copy, the ticker strip (NIFTY 50, SENSEX, BANK NIFTY, INR) and
README.md Quick Start for the India flow. Update AGENTS.md: add india_graph to the pipeline
boundaries table and the India SSRF hosts, the research-not-advice rule, and India test
requirements. Remove the Streamlit UI (india_graph/ui.py) only if every feature it has exists in
ui/fingraph; otherwise list what's missing. Run the full offline test suites and report results.
```

---

### Things you need to decide (Prompt 1 will ask about them too)

1. **Scraping legality and stability**: NSE/BSE block bots and their terms restrict automated
   access. For a public deployment you may need a licensed data vendor. Keep the `Source` seam so
   you can swap one in.
2. **Advice boundary**: keep the output as "research stance + disclaimer". Showing BUY/SELL calls
   or target prices to Indian users without SEBI registration is a legal risk.
3. **Persistence**: on-demand ephemeral graphs per company (current design), or nightly
   pre-ingestion of all ~5,000 companies into LadybugDB. The prompts assume on-demand plus a TTL
   cache, because it is cheaper and already fits the design.
