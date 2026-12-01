# India Company Graph — Consolidated Design

**Status:** All design decisions settled (Rounds 1–5 complete). Partly superseded by `docs/adr/0001-india-first-fingraph.md` (2026-12-01): India now ships inside `ui/fingraph` (no FastAPI/React), covers every NSE/BSE-listed company (NIFTY 50 is only the offline fallback), sits beside the US market behind a switch, and adds an optional on-disk company cache.  
**Relationship to FinGraph:** Fresh India-first product that reuses FinGraph's *patterns* (provenance tags, company isolation, graph traversal, fiscal calendars) but with its own India data model and ephemeral DB. No existing India/NSE/BSE/MCA/SEBI integration exists in FinGraph — this is a new build.

---

## 1. Product Strategy (Round 1)

| Decision | Value |
|---|---|
| New product vs extend FinGraph | Fresh India-first product reusing FinGraph patterns |
| Data persistence | Ephemeral per-session graph; JIT build; destroyed on session end / TTL |
| Source priority | NSE + BSE → MCA (CIN) → SEBI / gov PDFs |
| Canonical company ID | MCA CIN; NSE/BSE symbol + ISIN as aliases |
| Primary UX | Chat / natural-language Q&A over the graph |
| Scope | India only, single region (no US+India multi-region yet) |

---

## 2. Graph & Storage (Round 2)

| Decision | Value |
|---|---|
| Graph store | In-memory graph (NetworkX) per session |
| NSE/BSE scraping | Scrape NSE/BSE directly as primary; Yahoo Finance / screener.in as fallback |
| Ticker → CIN resolver | Built once at setup from MCA master + exchange directories; cached; refreshed weekly; MCA live as fallback |
| LLM role | LLM synthesizes answers from graph-gathered evidence with provenance tags; graph construction is deterministic (scraper → structured records → graph) |
| Graph lifetime | Destroyed after session TTL (30 min inactivity) or explicit logout — not after every question |
| Fiscal calendar | Default FYE = March 31; per-company override; INT64 fiscal_year + DATE filing_date |

---

## 3. Q&A Model & Isolation (Round 3)

| Decision | Value |
|---|---|
| Provenance per source | NSE/BSE announcements & financials = STATED; MCA master = STATED; Yahoo Finance/screener = EXTERNAL; calculated ratios = DERIVED; unhedged forward claims = GAP |
| Company isolation | One company (one CIN) per session graph; cross-company questions → GAP / refused |
| JIT build trigger | Lazily on the user's first question |
| Company resolution flow | User picks a company first → system resolves to CIN → Q&A over that company's graph |
| Chat UI | TypeScript + React + Vite frontend + FastAPI backend (localhost:5173 frontend, localhost:8000 API) |
| Initial scraping targets | NSE corporate announcements + financial results; BSE announcements; MCA master via CIN. Skip annual reports & SEBI PDFs (Phase 2). |

---

## 4. Scraper & Session Implementation (Round 4)

| Decision | Value |
|---|---|
| Scraper architecture | One scraper module per exchange (NSE, BSE, MCA) with a shared interface (fetch_company, fetch_announcements, fetch_financials, normalize) |
| NSE anti-bot | Rotate User-Agents + jittered delays + respect Retry-After + single jittered retry on 429 |
| Ticker→CIN build | Build once at setup, cache as local lookup, refresh weekly; MCA live fallback for unresolved |
| Session management | In-memory dict keyed by session ID with last-accessed timestamp; background sweeper destroys after TTL |
| Synthesis + grading | Reuse FinGraph's build_evidence() + grade_answer() pattern; GAP → REFUSED; misattribution → GAP |
| Tech stack | Python backend (FastAPI + scrapers + NetworkX graph) + TypeScript frontend (React + Vite + Tailwind) |

---

## 5. Deployment, Security, Tests, Launch (Round 5)

| Decision | Value |
|---|---|
| Deployment | Backend: FastAPI on localhost:8000 (`uvicorn india_graph.api.main:app --reload --port 8000`). Frontend: React/Vite on localhost:5173 (`npm run dev`). Move to Railway/Render later. |
| Persistence boundary | Per-session graph = ephemeral (nothing persists between sessions); ticker→CIN resolver cache = small persistent file (metadata only, refreshed weekly) |
| Security | SSRF allow-list (nseindia.com, bseindia.com, mca.gov.in, sebi.gov.in only); env-based secrets; per-IP rate limiting |
| Testing | Mocked scraper unit tests + golden-queries test suite on every deploy; provenance/grading tests added later |
| Launch scope | NIFTY 50 on day one |
| Graph destruction | After 30 min inactivity (background sweeper) or explicit logout |

---

## 6. Data Flow

```
TypeScript frontend (localhost:5173)
    │
    ▼ (REST JSON API)
FastAPI backend (localhost:8000)
    │
    ▼
User picks company (ticker/name) → POST /api/session/{id}/bind
    │
    ▼
Resolve ticker → CIN (cached resolver; MCA fallback)
    │
    ▼ (first question triggers JIT build)
POST /api/session/{id}/ask → scrape NSE/BSE announcements + financials + MCA master
    │
    ▼
Normalize to common records → in-memory NetworkX graph (one company, one session)
    │
    ▼
Deterministic answer from graph evidence, tagged STATED / DERIVED / INFERRED / EXTERNAL / GAP
    │
    ▼
grade_answer() checks figures against cited evidence only; GAP → REFUSED; misattribution → GAP
    │
    ▼
Frontend renders answer + citations + verdict badge + graph visualization
    │
    ▼ (30 min inactivity or logout / DELETE /api/session/{id})
Session graph destroyed; nothing persists
```

---

## 7. Files Created

Backend (`india_graph/`):
- `config.py` — SSRF allow-list, FYE defaults, TTL, NIFTY 50 list
- `resolver.py` — ticker → CIN resolver (cached)
- `graph.py` — in-memory NetworkX session graph builder
- `session.py` — session dict + TTL sweeper
- `provenance.py` — build_evidence + grade_answer (adapted from FinGraph)
- `orchestrator.py` — scrape → graph build pipeline
- `api/__init__.py`, `api/main.py`, `api/routes.py` — FastAPI REST backend
- `ui.py` — Streamlit prototype (kept for reference)

Frontend (`frontend/`):
- `package.json`, `vite.config.ts`, `tsconfig.json`, `tailwind.config.js`, `postcss.config.js`, `index.html`
- `src/main.tsx`, `src/App.tsx`, `src/index.css`
- `src/types/index.ts` — TypeScript types
- `src/services/api.ts` — API client
- `src/components/` — VerdictBadge, CitationItem, EvidencePanel, CompanySelector, Message, Chat, GraphView

Tests (`tests/`):
- `test_india_config.py`, `test_india_resolver.py`, `test_india_graph.py`, `test_india_provenance.py`, `test_india_scrapers.py`, `test_india_golden.py`, `test_india_api.py`

---

**Next step:** Start the backend (`uvicorn india_graph.api.main:app --reload --port 8000`) and frontend (`cd frontend && npm run dev`), then test the full flow end-to-end.

---

## 8. Phase 2: Board Meetings, Results, Yahoo Finance, Exchange Documents (2026-12)

| Decision | Value |
|---|---|
| Source seam | Each origin is a Source (`india_graph/sources.py`) yielding typed records (`records.py`); `GraphWriter` (`graph_writer.py`) is the only record→graph mapping |
| New NSE data | `corporate-announcements` (replaces the insider-trading `corporates-pit` feed), `corporate-board-meetings`, `corporates-financial-results` |
| Yahoo Finance | Own source (no longer a hidden NSE fallback): quote + quarterly income statement, always EXTERNAL |
| Provenance by source | One table in `provenance.py`: NSE/BSE/MCA/SEBI = STATED, Yahoo/Google Finance = EXTERNAL, unknown named source fails closed to EXTERNAL |
| Fiscal year | Result filings get INT fiscal year from the configured FYE (default March 31: quarter ending 2026-09-30 → FY2027) |
| Documents | Most recent 6 announcement/board-meeting attachments per build → `DocumentIngester` (https, allow-list, no redirects, 25 MB cap, `%PDF` check) → page-cited `DocumentChunk` nodes |
| Parser | LiteParse (`pip install liteparse`), local. OCR via LiteParse's `ocria-nano` once pulled (`lit models pull ocria-nano`), else Tesseract; `FINGRAPH_OCR_BACKEND` forces one. Without LiteParse, documents are skipped. |
| OCR provenance | Text-layer pages = source tag (STATED); OCR pages = INFERRED → answers citing them grade QUALIFIED |
| SSRF | Added `nsearchives.nseindia.com`, `archives.nseindia.com` (NSE attachment hosts) |
| Not yet | XBRL figure extraction from result filings; BSE board meetings (BSE JSON API blocked) |

