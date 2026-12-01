# Spec: India-first, all-listed-company FinGraph with a multi-agent research view

Status: needs-triage (open questions in §13)
Decision record: `docs/adr/0001-india-first-fingraph.md`
Prompt sequence: `.scratch/india-universal/prompts.md` (issue NN = prompt NN; issue 15, company cache, has no prompt and carries a suggested one)

## 1. Goal

A user opens FinGraph (`ui/fingraph`) with the market set to **India** by default and picks **any** NSE- or BSE-listed company. They can then:

1. ask natural-language questions answered from that company's own evidence, with provenance badges and citations to NSE/BSE/MCA URLs (and page numbers for documents);
2. see the company's graph, fundamentals, shareholding, corporate actions, price chart and indicators;
3. run a **research view**: specialist analysts, a bull/bear debate, a research-manager **stance** and a risk panel, all graded against the evidence and ending in a SEBI disclaimer;
4. revisit saved research reports and see what changed since the last one;
5. compare 2–5 Indian companies under an explicit cross-company scope.

US behaviour (`sandbox_engine`, AAPL/MSFT/NVDA, LadybugDB) stays available behind the market switch and does not change.

## 2. Non-goals (v1)

- Writing India data into LadybugDB, or any cross-market (US↔IN) query.
- BUY/SELL/HOLD calls, target prices, stop-losses, position sizing, portfolio advice, simulated trading, or P&L-based "reflection".
- Nightly pre-ingestion of every company.
- Annual-report and SEBI-order PDF ingestion beyond the existing "6 most recent attachments" rule.
- Reviving FastAPI or the React `frontend/`.
- Licensed data-vendor integration. The `Source` seam keeps that possible later.

## 3. Pipeline boundaries

| Layer | Owns | Must not |
|---|---|---|
| `india_graph` | Directory, resolver, Sources → typed records, `GraphWriter`, session graph, company cache, retrieval, provenance, grading, synthesis, research agents, report memory | Open/read/write `.lbug` files; import `sandbox_engine` write paths (`buffer`, `loader`, `drain_staging`, `store`) |
| `ui/fingraph/india_api.py` | HTTP routing, input validation, auth/rate-limit reuse, JSON/SSE shaping | Hold business logic; call scrapers directly; assign provenance |
| `ui/fingraph/studio` | Market switch, India typeahead, chat, graph, charts, research tab, reports | Merge the US and IN code paths |
| `sandbox_engine` | Unchanged | Know about India |

`india_graph/provenance.py` may keep mirroring `sandbox_engine/provenance.py`. The *semantics* (five tags, three verdicts, GAP → REFUSED, misattribution → GAP) must stay identical. A shared pure-function module is allowed later only if it does not drag in LadybugDB imports.

## 4. Market model and company identity

```
Market = "US" | "IN"

US: CompanyId = (ticker, CIK)                      # unchanged
IN: IndiaCompanyId = (cin, nse_symbol, bse_code, isin, cin_unresolved: bool)
```

- **Canonical key (IN):** `cin` when resolved. Otherwise `ISIN:<isin>` with `cin_unresolved = true`. This key names the session graph, cache directory and report directory, and it is stamped on every node by `GraphWriter`. Records still never carry a CIN.
- **Aliases:** `nse_symbol`, `bse_code`, `isin`. A company can be NSE-only, BSE-only or dual-listed. ISIN is required for every listed equity.
- **Resolution order (issue 04):** directory hit (symbol / BSE code / ISIN) → resolver cache → MCA live lookup by company name → CIN. If MCA is unavailable or ambiguous, bind on ISIN with `cin_unresolved`. **Never guess.** The UI shows "CIN unresolved" next to the company name, and the MCA master facts are absent (GAP if asked).
- **Directory:** NSE `EQUITY_L.csv` + NSE SME list + BSE scrip master, merged on ISIN. Each entry keeps its exchange(s), symbol(s), BSE code, name, industry and series. Typeahead ranking: exact symbol/code > name prefix > fuzzy. `NIFTY_50` stays only as the offline fallback and stops gating behaviour.
- **Market on the wire:** India routes live under `/api/india/...`. The US routes are unchanged. The studio stores the selected market in `localStorage`, wrapped in try/catch, with default `IN`.

## 5. Session graph and company cache

**Session graph (unchanged contract):** in-memory NetworkX, one company per graph, built JIT on bind or first ask, destroyed after `SESSION_TTL_SECONDS` (30 min of inactivity) or on DELETE. `SessionManager` keeps running the sweeper.

**Company cache (new, optional):**

- Location: `data/india/cache/<canonical-key>/`, with `metadata.json` (directory entry, identity, `fetched_at` per source, schema version) plus `records/<source>.json` (serialised typed records from one Source).
- **Contains:** identity/metadata plus parsed records only. That covers Announcement, BoardMeeting, ResultFiling, Metric, financial statements, shareholding, corporate actions, PriceBar, NewsItem, and DocumentChunk text with page and `ocr` flag.
- **Never contains:** session graphs, provenance tags, answers, research outputs (those belong to report memory, §10), user questions or identifiers, raw HTML/JSON/PDF bytes, cookies or headers, or fixture/SAMPLE data.
- **Writes:** atomic (`.tmp` in the same dir → `os.replace`), one file per source. The cache is idempotent (re-writing the same records is a no-op diff) and writes only after a successful fetch. A blocked or empty fetch never overwrites good cached records.
- **Reads:** a record set within its source's TTL is replayed through `GraphWriter`, the same code path as live data, so provenance is assigned on read by `provenance_for_source`. A schema-version mismatch, corrupt JSON or wrong key counts as a miss.
- **TTL per source class** (proposed defaults, see open question Q3): exchange filings/announcements 6 h; MCA master 7 d; directory 24 h; prices 1 d (refresh after 16:00 IST on trading days); news 30 min; document chunks 30 d (immutable by URL).
- **Isolation:** a cache directory holds exactly one company's records. On replay, the session's canonical key is stamped, not anything read from the file.
- **Switch:** `FINGRAPH_INDIA_CACHE=on|off` (default per Q3) and `FINGRAPH_INDIA_CACHE_DIR`.

## 6. Provenance mapping

Provenance is assigned by retrieval code (`provenance_for_source`, `provenance_for_node`), never by a model and never read from cache.

| Origin / kind | Tag | Notes |
|---|---|---|
| NSE, BSE, MCA, SEBI records and text-layer document pages | STATED | Existing `_PRIMARY_SOURCES` |
| Yahoo Finance, Google Finance (quotes, prices, statements) | EXTERNAL | Existing `_EXTERNAL_SOURCES` |
| News / RSS headlines and articles | EXTERNAL | New source names must be added to the external set explicitly. Unknown names already fail closed to EXTERNAL. |
| Ratios, YoY/QoQ growth, technical indicators, beta, drawdown, lexicon sentiment, report diffs | DERIVED | Node records `formula` and `inputs` (evidence ids + values) so evidence shows the arithmetic. See Q4 for DERIVED-over-EXTERNAL grading. |
| OCR document pages | INFERRED | Existing behaviour. Answers citing them grade QUALIFIED. |
| Analyst/debate/manager/risk sentences | from `grade_answer()` | INFERRED only if hedged and citing STATED/DERIVED evidence. Unhedged forward-looking or uncited → GAP → removed and listed. Agent text is never added to the evidence block. |
| SAMPLE fixture data | as its source, plus a `fixture` flag | UI labels it SAMPLE DATA, and it is never cached |

Grading rules carried over unchanged: figures are checked only against **cited** evidence; any GAP → REFUSED; a sentence naming issuer X but citing issuer Y's evidence → GAP; "news / analyst / consensus / market share" phrasing → EXTERNAL → QUALIFIED.

**Grader extension (issue 05/08):** `normalise_number` / figure matching must accept Indian formats. That means `1,23,456.7`, a `₹` prefix, and `Cr` / `crore` / `L` / `lakh` / `lakh crore` suffixes, converted to rupees before comparison. Otherwise correctly formatted INR answers would grade as unsupported.

## 7. Indian conventions

- **Fiscal year:** `FiscalCalendar` (`ingestion/registry.py` semantics) with India default FYE = 31 Mar. The FY is named by the calendar year it ends in (existing `graph_writer` rule: quarter ending 2026-09-30 → FY2027). Per-company override comes from config (issue 04, Q6).
- **Labels:** `Q1FY26` = Apr–Jun 2025, `Q2FY26` = Jul–Sep 2025, `Q3FY26` = Oct–Dec 2025, `Q4FY26` = Jan–Mar 2026, `H1FY26`, `9MFY26`, `FY26`. For non-March FYE, quarters count from the company's FY start. Labels are derived from period end dates by code, never by the LLM. Storage keeps `INT64 fiscal_year` and `DATE period_end`.
- **Currency:** amounts are stored as floats in rupees with an `original_unit` field (filings report in ₹ lakh or ₹ crore; normalise at parse time). Display helper `format_inr(x)`: Indian grouping. ≥ 1 crore → `₹X,XX,XXX.X Cr`, ≥ 1 lakh → `₹X.X L`, otherwise `₹X,XXX`. Per-share values are always shown in plain ₹ (e.g. EPS `₹45.30`). See Q12 for very large values.
- **Time:** all timestamps are ISO 8601 with offset. Display is IST (`Asia/Kolkata`, `DD Mon YYYY, HH:MM IST`). Filing/period dates are `DATE` with no time zone. Market hours: 09:15–15:30 IST.
- **Standalone vs consolidated:** these are always separate series and are never mixed in one ratio or comparison. A mismatch → GAP.

## 8. Data coverage (per company graph)

| Area | Content | Source | Tag | Issue |
|---|---|---|---|---|
| Identity / master | CIN, name, status, incorporation, registered office, listing | Directory, MCA | STATED | 04 |
| Disclosures | Announcements, board meetings, outcomes, documents (page chunks) | NSE, BSE | STATED / INFERRED (OCR) | existing |
| Financials | 8 quarters + 5 FYs: revenue, EBITDA, PAT, EPS, total assets, net worth, debt, CFO; standalone/consolidated | NSE/BSE results, XBRL preferred (zero-LLM) | STATED | 05 |
| Shareholding | Promoter / FII / DII / public %, pledge % | NSE/BSE | STATED | 05 |
| Corporate actions / ratings | Dividend, split, bonus, buyback; credit-rating announcements | NSE/BSE | STATED | 05 |
| Ratios | Margins, YoY/QoQ, ROE, D/E, interest cover | computed | DERIVED | 05 |
| Price | 2 y daily OHLCV, `.NS` then `.BO` | Yahoo Finance | EXTERNAL | 06 |
| Indicators | SMA50/200, EMA10, RSI14, MACD, Bollinger, ATR, 52-w hi/lo, drawdown, beta vs `^NSEI` | computed | DERIVED | 06 |
| News | Headline, outlet, published_at (IST), url; must mention the bound company | RSS (to be chosen in 07) | EXTERNAL | 07 |
| Sentiment | Lexicon score per item / aggregate | computed | DERIVED | 07 |

XBRL parsing follows the SEC rule: deterministic and zero-LLM. LLMs never replace exchange parsing.

## 9. Answering (chat)

`IndiaOrchestrator.answer()` gains an LLM synthesis path (issue 08) that mirrors `sandbox_engine/coldstart_synthesis.py`. The model sees only the `retrieve()` evidence block, may cite only its tags, and is prompted for INR crore and Q/FY labels. Its output then goes through `grade_answer()` (misattribution check on). If no provider key is configured, the existing deterministic template stays as the fallback. Providers: the existing NVIDIA NIM / OpenAI-compatible / Anthropic / Gemini clients, with `HeuristicClient` in tests.

## 10. Research view (TradingAgents-style)

Module `india_graph/agents/`, plain Python orchestration (no LangGraph without a written justification). Every role works over the **same company-scoped evidence block** for one canonical key.

```
                ┌ Fundamentals analyst   (financials, DERIVED ratios, shareholding)
evidence ──────►├ Technical analyst      (price EXTERNAL, indicators DERIVED)
 block          ├ News/sentiment analyst (news EXTERNAL, sentiment DERIVED)
                └ Filings/governance     (announcements, board meetings, pledges, ratings, auditor changes)
                          │  graded reports (GAP sentences removed + listed)
                          ▼
           Bull researcher ⇄ Bear researcher   (N rounds, default 2, config-bounded)
                          ▼
           Research manager → stance {Bullish|Neutral|Bearish}, confidence {Low|Medium|High}, key evidence ids
                          ▼
           Risk panel (aggressive / neutral / conservative): risks + "what would change the stance"
                          ▼
           Research report = sections + GAP list + disclaimer  → report memory (§11)
```

Rules:

- Every agent output goes through `grade_answer()`. Ungrounded sentences are removed from the visible text and listed in the report's **GAP list** with the role that produced them.
- Numbers may come only from cited evidence. Agents may read earlier agents' reports as context but cite only `E#` tags.
- **Research-not-advice filter** (deterministic, code-level, applied after grading):
  - Reject or strip `buy`, `sell`, `hold`, `accumulate`, `reduce`, `target price`, `price target`, `stop[- ]loss`, `entry/exit point`, `allocate`, `position size` and any "you should (buy|invest|…)" construction.
  - If the manager's stance field is not one of the three stance values, the run fails closed to `Neutral` with a GAP note.
  - Tests assert that no such phrase survives.
- **Disclaimer** is appended to every research output, export and saved report (wording pending Q2):
  > This is automated research generated from public disclosures and third-party data. It is not investment advice or a recommendation to buy, sell or hold any security. FinGraph is not registered with SEBI as an Investment Adviser or Research Analyst. Consult a SEBI-registered adviser before making investment decisions.
- Progress streams over the existing FinGraph SSE mechanism as one event per role start/finish, plus a final report.
- Budget: rounds and max tokens per role are configurable. A run aborts cleanly on timeout and keeps the partial report with GAPs (Q8).

## 11. Report memory

`data/india/reports/<canonical-key>/<ISO-date>-<config-hash>.json`. Writes are atomic and idempotent on `(key, date, config hash)`. On a new run, "What changed since last report" diffs stance, key metrics and new announcements. The diff is DERIVED, with both reports as inputs. There is no trade or return-based learning. The UI lists past reports per company.

## 12. Cross-company (peer comparison)

The user picks 2–5 companies or "sector peers" (directory industry). The system builds **one isolated session graph per company** and never merges them. Each comparison row cites its own company's evidence, and misattribution → GAP. Same-basis rule: like periods (same FY quarter label) and same consolidated/standalone basis, otherwise GAP. This is the India analogue of `CompanyScope.is_cross_company`. Single-company sessions still refuse cross-company questions.

## 13. Open questions (for the owner, not guessed)

1. **Scraping legality / public deployment.** NSE/BSE terms restrict automated access and both block bots. Is v1 local/personal use only, or do we need a licensed vendor before any public deployment?
2. **Disclaimer and stance.** Is the §10 disclaimer wording acceptable, or does it need legal review? Should the confidence level be shown at all, since it reads close to a rating? Should logged-out users see stances?
3. **Company cache.** Default `on` or `off`? Are the §5 TTLs acceptable? Should it be shared across users in a deployed server (it holds only public data), and does it need a size cap / LRU purge?
4. **DERIVED over EXTERNAL inputs** (e.g. RSI from Yahoo prices, sentiment from news). Proposal: tag DERIVED, but a sentence citing it grades no better than **QUALIFIED**, the same as its weakest input. Accept? This changes `grade_answer()` semantics for India only.
5. **CIN-unresolved companies.** Allow the full research view, or only chat? If a company's CIN changes (e.g. the L/U listing prefix flips), should reports/cache migrate from the old key or start fresh?
6. **Fiscal-year overrides.** Should the source be a hand-maintained table, inference from result-filing period end dates, or both (inference proposes, table confirms)?
7. **BSE coverage.** The BSE scrip master and BSE JSON APIs currently return 403. Is it acceptable in v1 for BSE-only companies to be searchable but carry thinner data (MCA + Yahoo `.BO` + whatever BSE allows)?
8. **LLM cost and latency.** Which provider/model is the default for synthesis and agents? What is the per-run budget (4 analysts + 2×2 debate turns + manager + 3 risk ≈ 12 calls)? What is the latency target for a chat answer and for a research run? (The 2.5 s Tier-1 SLA is SEC-only.)
9. **yfinance and SSRF.** yfinance makes its own HTTP calls, outside the guarded fetcher. Accept it as a vetted-library exception, with Yahoo hosts documented in the allow-list, or call Yahoo endpoints through the guarded fetcher?
10. **News sources.** Prompt 7 asks for a robots/terms review before choosing. Is Google News RSS acceptable, given its terms on automated use?
11. **Streamlit UI** (`india_graph/ui.py`). Delete it once parity is reached (issue 14), or keep it as a dev tool?
12. **INR display for very large values.** Should Reliance-scale revenue show `₹9,64,693 Cr` (always crore, Indian grouping) or `₹9.6 lakh Cr`? The spec assumes the former.
13. **Baseline first?** Prompt 0 (clean baseline, `.gitignore`, grouped commits) has not been done. The index still holds a large staged change set. Should issues 02+ wait for it?
