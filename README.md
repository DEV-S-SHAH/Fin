# FinGraph

**GraphRAG for SEC filings.** Turns 10-K, 10-Q, and 8-K filings into a queryable property graph. Ingestion is pure Python and deterministic (no API key, no network). The default question path is graph-only: a fact resolver answers from the graph in milliseconds without a model, and an LLM writes the prose only when you opt into it with `RAG_ANSWER_MODE`.

## What it answers

- **Figures from the graph** — point lookups, comparative periods and segment fan-out answered deterministically, with no model in the loop.
- **Company profiles** — "what is Snowflake?" or "is Rivian listed?" answered from the SEC registry and a business summary, without parsing a 10-K.
- **Any US filer** — a company outside the graph is fetched live; SEC XBRL supplies the stated figure and its accession, and arithmetic over two stated values is shown and tagged `DERIVED`.
- **Market data** — price and market cap come from Yahoo Finance and are tagged `EXTERNAL` / `QUALIFIED`.
- **Refusals** — a year the filer never reported, a private company or a metric the corpus lacks is a `GAP` / refusal, never a guess.

## Demo

https://github.com/user-attachments/assets/562b2311-8066-4879-899b-d8bc6858a6ed

Financial intelligence, connected.

## Quick Start

**Requires:** Python 3.13. No Node.js, no Docker, no database server.

```bash
git clone https://github.com/DEV-S-SHAH/Fin.git
cd Fin

# Backend
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

python setup.py                     # optional: store an NVIDIA key for model answers
python -m sandbox_engine --reset    # builds graph + runs 5 benchmarks (~45 s)

# FinGraph UI (landing + studio + auth) — the only web UI
python -m ui.fingraph --port 9100 --no-browser
# → http://127.0.0.1:9100  (studio at /app)
```

`./run_server.sh` does the last step for you (it `cd`s to the repository root, loads
`.env`, and serves ports 9100 and 9101).

Ingestion and the default graph-only answering need **no API key**. A key is only
read when you switch to model-written answers (`RAG_ANSWER_MODE=hybrid` or `llm`).
In the UI it is asked for on first use, sent to the local server's `/api/rag` and,
unless you untick "Remember on this device", kept in this browser so it is
re-applied on every visit.

**All five benchmarks should pass:**

```
[PASS] B1 graph shape and referential integrity
[PASS] B2 point lookup: Net Sales 3M-2026-07-26 on 10-Q FY2027
[PASS] B3 comparative-period separation
[PASS] B4 segment fan-out from 'Net Sales'
[PASS] B5 negative control: FY2019 absent
```

Those five run during `--reset`. The harder question suite runs against a live
server and scores against SEC XBRL ground truth pinned in
`benchmarks/hard_50_truth.json` — fiscal calendars, derived figures, live cold
starts, refusals and anti-leak:

```bash
python -m benchmarks.hard_50 --base http://127.0.0.1:9100 --min-pass 0.9
```

## Architecture

```
sandbox_engine/data/<company>/<year>/<form>/*.htm  →  30 committed filings (39 MB)
         │
         ▼  python -m sandbox_engine --reset
         │  pure Python, ~45 s, no network
         ▼
   Arrow → Parquet spill → LadybugDB
         │
         ▼  data/sandbox.lbug   ($FINGRAPH_DATA_DIR, default ./data)
         │
         ▼  python -m ui.fingraph --port 9100
    FinGraph UI: landing + studio + auth
```

## Database Backup & Restore

The authoritative LadybugDB lives at `data/sandbox.lbug` (`$FINGRAPH_DATA_DIR/sandbox.lbug`; set `FINGRAPH_DATA_DIR` to keep it on a persistent disk). It is **never deleted by `--reset`** — only staging, reports, and registry are cleared.

```bash
# Create a verified backup
python -m sandbox_engine --backup create
# → backups/20261004T100949Z-sandbox-<sha>/sandbox.lbug + manifest.json

# List backups
python -m sandbox_engine --backup list

# Verify a backup
python -m sandbox_engine --backup verify --backup-id <id>

# Restore (preserves existing DB, requires --confirm)
python -m sandbox_engine --backup restore --backup-id <id> --confirm
```

## Tests

```bash
# Whole suite (offline — no network, no key, no DB build)
python -m pytest tests/ -q
python -m pytest sandbox_engine/ -q          # parser/entity-resolver unit tests

# India Company Graph only (offline)
python -m pytest tests/test_india_*.py -q
```

`pytest` is what the pre-commit hook runs; it collects both the unittest classes
and the plain-function tests.

## India Company Graph

A localhost-first, India-only financial GraphRAG product that sits alongside
FinGraph's US SEC pipeline. It gathers NSE/BSE announcements + financials and
MCA company-master data into a just-in-time, per-session in-memory graph
(NetworkX), answers natural-language questions with provenance-tagged evidence
(STATED / DERIVED / INFERRED / EXTERNAL / GAP), then destroys the graph when
the session ends (30-min TTL). Nothing persists between sessions.

**Stack:** Python library (scrapers + NetworkX). Open source, no API key
required. Its standalone React UI and FastAPI server were removed; the
FinGraph UI above is the only supported web front end (a legacy Streamlit
script remains at `india_graph/ui.py`).

**Flow:**
1. Create a session
2. Bind a company (NSE/BSE ticker → MCA CIN via the resolver cache)
3. First question builds the graph just-in-time from NSE/BSE/MCA (offline
   sample fixtures are bundled for RELIANCE so the flow works with no network)
4. Ask questions — answers come back with evidence citations and a
   SUPPORTED / QUALIFIED / REFUSED verdict
5. Session graph is destroyed after 30 min of inactivity or on logout

**Security:** the SSRF allow-list covers only `nseindia.com` (plus its
`nsearchives`/`archives` hosts), `bseindia.com`, `mca.gov.in`, `sebi.gov.in`
and `google.com` (Google Finance quotes). No US SEC hosts. Graph construction
is deterministic (scraper → structured records → graph); the model only
phrases answers over retrieved, provenance-tagged evidence.

## Repository Layout

```
Fin/
├── sandbox_engine/       # SEC ingestion pipeline + query backend
│   ├── data/                 # 30 committed filings (39 MB) — ingestion input
│   └── static/               # vendored JS for the legacy graph explorer
├── ui/fingraph/          # The web UI (port 9100) — landing, studio, auth
├── india_graph/          # India Company Graph library (scrapers + graph)
│   ├── scrapers/             # NSE, BSE, MCA scrapers (SSRF-guarded)
│   ├── fixtures/             # Bundled offline sample data (RELIANCE)
│   ├── config.py             # SSRF allow-list, FYE March 31, TTL, NIFTY 50
│   ├── resolver.py           # Ticker -> CIN resolver (disk cache)
│   ├── directory.py          # NSE/BSE ticker directory
│   ├── service.py            # Session service behind the UI's India mode
│   ├── graph.py              # In-memory NetworkX session graph
│   ├── provenance.py         # build_evidence + grade_answer (5 tags, 3 verdicts)
│   ├── retrieval.py          # Deterministic keyword evidence retrieval
│   ├── session.py            # Session dict + TTL sweeper
│   └── orchestrator.py       # Scrape -> graph -> Q&A pipeline
├── graphrag/             # Domain-agnostic PDF GraphRAG package
├── ingestion/            # Generic multi-company ingestion pipeline
├── benchmarks/           # 5 ingest benchmarks + the hard-50 question harness
├── tools/                # Operator scripts (staging drain, SEC fetch/ingest)
├── tests/                # Test suite (fixtures under tests/fixtures/)
├── docs/                 # ADRs and agent workflow notes
├── .github/              # Nightly architecture-review workflow and publisher
├── data/                 # Runtime data: built DB, staging, registry (gitignored)
├── requirements.txt
├── setup.py
├── run_server.sh
└── .env.example
```

## Contributing

Contributions are welcome. Read [`CONTRIBUTING.md`](CONTRIBUTING.md) for the setup,
the invariants a change must preserve (provenance, company isolation, idempotency,
the 2.5 s fetch budget), the test matrix and the PR process. [`AGENTS.md`](AGENTS.md)
is the engineering constitution and takes precedence over both.

A read-only architecture review runs nightly
([workflow](.github/workflows/architecture-review.yml)) and refreshes a single
`architecture-review` issue with deepening candidates. Run it on demand with
`gh workflow run architecture-review.yml -f scope=<area>`.

## License

This project is licensed under the MIT License.
