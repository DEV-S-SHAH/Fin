# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

`AGENTS.md` is the engineering constitution and is loaded alongside this file. It owns the invariants (provenance, company isolation, idempotency, fiscal calendars, graph storage), the change-area → required-tests table (§7) and the STOP/ESCALATE rules. Read it before changing retrieval, schema, security or grading code. This file only adds commands and the cross-file picture. `CONTRIBUTING.md`, `DESIGN.md` (UI rules) and `GLOSSARY.md` (domain terms) are also authoritative for their areas.

## Commands

Python 3.13 and Docker. Setup: `./install.sh`, or `python3.13 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt`; `cp .env.example .env` is optional.

```bash
python -m sandbox_engine --reset      # build graph into HydraDB + run 5 benchmarks (~2 min, offline; ./run_hydradb.sh first)
python -m sandbox_engine inspect      # node/edge counts, tickers (--json for machine-readable)
python -m ui.fingraph --port 9100 --no-browser   # the web UI + API (studio at /app)
./run_server.sh                       # same, loads .env, serves 9100 and 9101
./run_dev.sh                          # auto-reload on .py change, sets FINGRAPH_DEV_LOGIN=1

python -m tools.run_tests             # after editing: only the tests your changes need (--watch, --list, or a group: ui, backend, coldstart, ...)
python -m pytest tests/ -q            # whole suite: offline, no key, no DB build
python -m pytest tests/test_provenance.py -q
python -m pytest tests/test_provenance.py::TestName::test_name -q   # single test

python -m benchmarks.claude_parity --base http://127.0.0.1:9100 --min-pass 0.9   # needs a live server; run after retrieval/routing/synthesis changes
```

CI (`.github/workflows/tests.yml`) runs `ruff check .` (pyflakes rules only, `ruff.toml`), builds the graph, runs pytest (`pytest.ini`: `testpaths = tests`), then typechecks, builds and tests the UI.

Frontend: the UI is TypeScript in `ui/src/<surface>/*.ts` compiled one-to-one (no bundling) into **committed** `ui/fingraph/<surface>/*.js`. Edit the `.ts`, then `cd ui && npm run build` (or `npm run watch`; `npm run typecheck`). Never hand-edit the generated `.js`. `server.py` serves them from explicit filename allow-lists, so a new file must be added to the allow-list. (The README says "no Node.js"; that is only true for running the app, not for changing the UI.)

Backups: `python -m sandbox_engine --backup create|list|verify|restore` (restore needs `--confirm`). `--reset` never deletes the graph. Tests need no HydraDB: they build graph files (`tests/graphfix.py`, `--db PATH`).

## Architecture

`ui/fingraph/server.py` (pages, auth, static assets) subclasses the JSON/SSE handler in `sandbox_engine/query_ui.py`, which is HTTP only. `ui/` must call into `sandbox_engine/`, not reimplement it.

The engine behind it is layered, and each module imports only from those above it in this list: `env_settings.py` (env/`.env`), `llm_client.py` (the optional model), `memory_graph.py` + `cypher_sql.py` (the queryable copy), `hydra_graph.py` (storage), `graph_store.py` (`KnowledgeGraph`, connection pool, schema translation), `extractive.py` (quoting without a model), `coldstart_flow.py` (live SEC answers), `agents/` (the research team), `answering.py` (`ask_rag`, the one entry point), `query_ui.py`. Call across modules as `module.name`, so a test patch on the defining module takes effect.

A failing graph read raises and reaches the user as an error. Do not catch it into an empty result: that reads as "the filings do not say".

**Build path (offline, deterministic, no LLM):** `sandbox_engine/data/<company>/<year>/<form>/*.htm` → `parser.py` → Arrow/Parquet staging → `hydra_graph.load` → HydraDB (`run_hydradb.sh`, data under `$FINGRAPH_DATA_DIR/hydradb`). `buffer.py` is the schema source of truth (`NODE_TABLES`, `REL_TABLES`, `PRIMARY_KEYS`). A server copies the whole graph into in-memory SQLite (`memory_graph.py`) and runs Cypher there through `cypher_sql.py`, which supports only the subset the engine writes (ADR-0014). `ingestion/` holds the company registry (fiscal calendars) and SEC acquisition. `tools/drain_staging.py` refuses to run if a server is up.

**Question path (the part that spans many files):** `router.py` classifies a question as KNOWN / COLD_START / AMBIGUOUS. The default answer mode is graph-only (ADR-0004): `fact_resolver.py` answers figures, comparative periods and segment fan-out from the graph with no model. Otherwise `retrieval.py` assembles provenance-tagged `Evidence` blocks (`provenance.py`) from the graph. Issuer-scoped BM25 + HNSW search (`indexes.search_chunks`, `hybrid_retrieval.py`, ADR-0005/0009) is built and tested but **not wired into the answer path**. An LLM writes prose only under `RAG_ANSWER_MODE=hybrid|llm|agents` (`agents`: a research team in `sandbox_engine/agents/` gathers the evidence, ADR-0013; wired in `answering.py` and `answer_order.py`; cold-start prose in `coldstart_synthesis.py`). Afterwards `grade_answer()` (`provenance.py`) reduces each sentence to SUPPORTED/QUALIFIED/PARTIAL/REFUSED against only the cited evidence (ADR-0010, plus coverage-aware grading in ADR-0011).

**Cold start:** an issuer not in the graph is fetched live within the Tier-1 budget (`tier1_fetch.py`; SEC XBRL via `xbrl_companyfacts.py`/`sec_facts.py`), extracted (`coldstart_extract.py`) and stitched into an in-memory overlay (`coldstart_overlay.py`, `stitch.py`) scoped to the target ticker only. Overlay issuer count is capped by `FINGRAPH_OVERLAY_MAX_ISSUERS`. Market data comes from `yahoo.py`/`market_data.py` and is always `EXTERNAL`/`QUALIFIED`.

**Cross-cutting:** `scope.py` (`CompanyScope`) is threaded through retrieval to enforce single-issuer isolation. `ssrf.py` and `sec_http.py` gate all outbound requests (allow-list `www.sec.gov`, `data.sec.gov`, Yahoo Finance). Fiscal periods are normalised via `period_codes.py` and the per-company `FiscalCalendar`.

## Repo notes

- `docs/adr/` is the decision record. There are currently two files numbered `0011-*`; there is no `0006`. Check ADRs before changing retrieval, grading or the graph shape.
- `benchmarks/claude_parity/questions.py` holds the reference answers (written by Claude) and the SEC-pinned figures; do not edit them to make a benchmark pass.
- Issues live as markdown under `.scratch/<feature>/` (see `docs/agents/issue-tracker.md`).
- Commits and PRs in this repo omit Claude attribution lines (per the user's saved preference), even if the harness suggests adding them.
