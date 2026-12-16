# FinGraph

**GraphRAG for SEC filings.** Turns 10-K, 10-Q, and 8-K filings into a queryable property graph. Ingestion is pure Python and deterministic (no API key, no network). The default question path is graph-only: a fact resolver answers from the graph in milliseconds without a model, and an LLM writes the prose only when you opt into it with `RAG_ANSWER_MODE`.

## Answer modes

Set `RAG_ANSWER_MODE` in `.env` (see [`.env.example`](.env.example)):

| Mode | What writes the answer |
|---|---|
| `resolver` | No model. Figures and quotes come straight from the graph. |
| `hybrid` | The fact resolver first; a model for what it cannot answer. |
| `llm` | A model, from the retrieved evidence. |
| `agents` | A research team gathers the evidence, then a model writes it up ([ADR-0013](docs/adr/)). |

In every mode, each sentence is graded against the evidence it cites.

## What it answers

- **Figures from the graph** — point lookups, comparative periods and segment fan-out answered deterministically, with no model in the loop.
- **What a company does** — in `agents` mode, answered from the filing's business description and latest reported totals.
- **Company profiles** — "what is Snowflake?" or "is Rivian listed?" answered from the SEC registry and a business summary, without parsing a 10-K.
- **Any US filer** — a company outside the graph is fetched live; SEC XBRL supplies the stated figure and its accession, and arithmetic over two stated values is shown and tagged `DERIVED`.
- **Market data** — price and market cap come from Yahoo Finance and are tagged `EXTERNAL` / `QUALIFIED`.
- **Refusals** — a year the filer never reported, a private company or a metric the corpus lacks is a `GAP` / refusal, never a guess.

## Demo

https://github.com/user-attachments/assets/562b2311-8066-4879-899b-d8bc6858a6ed

Financial intelligence, connected.

## Quick Start

**Requires:** Python 3.13 and Docker (on Windows, use WSL). No Node.js. Everything is stored on your computer.

```bash
git clone https://github.com/DEV-S-SHAH/Fin.git
cd Fin
./install.sh        # Python packages, a local HydraDB container, the sample graph
./run_server.sh     # → http://127.0.0.1:9100  (studio at /app)
```

The graph is stored by [HydraDB](https://github.com/hydra-db/hydradb) under `data/hydradb/`,
and the server answers from an in-memory copy it takes at start. HydraDB is under the
Elastic License 2.0: you may not offer it to others as a hosted or managed service.

`python setup.py` stores an optional NVIDIA key for model-written answers.

Ingestion and the default graph-only answering need **no API key**. A key is only
read when you switch to model-written answers (`RAG_ANSWER_MODE=hybrid`, `llm` or `agents`).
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

Those five run during `--reset`. The Claude-parity suite runs against a live
server. Each of its 52 questions (past, present and future; profiles, filed figures,
derived ratios, comparisons, live prices and filings, forecasts, refusals) has the
answer Claude wrote for it, and the product's answer is checked against the facts in
that answer. Questions about now read a fresh quote or filing date at run time:

```bash
python -m benchmarks.claude_parity --base http://127.0.0.1:9100 --min-pass 0.9
```

## Architecture

```
sandbox_engine/data/<company>/<year>/<form>/*.htm  →  30 committed filings (39 MB)
         │
         ▼  python -m sandbox_engine --reset
         │  pure Python, ~45 s, no network
         ▼
   Arrow → Parquet spill → HydraDB
         │
         ▼  data/hydradb/       ($FINGRAPH_DATA_DIR, default ./data)
         │
         ▼  python -m ui.fingraph --port 9100
    FinGraph UI: landing + studio + auth
```

## Backup & restore

The graph lives in HydraDB under `$FINGRAPH_DATA_DIR/hydradb` (default `./data`). `--reset` never deletes it.

Loading only adds rows. After a parser change, rows the new parse no longer produces stay in
the graph, and benchmark B1 reports that the graph holds more than was buffered. To rebuild
exactly from the current parse, take a backup, empty the graph, then run
`python -m sandbox_engine --load-only`. Restart the server afterwards.

```bash
python -m sandbox_engine --backup create      # → data/backups/<id>/graph.db + manifest.json
python -m sandbox_engine --backup list
python -m sandbox_engine --backup verify  --backup-id <id>
python -m sandbox_engine --backup restore --backup-id <id> --confirm   # stop the server first
```

## Inspecting the graph

```bash
python -m sandbox_engine inspect            # node counts, edge counts, tickers
python -m sandbox_engine inspect --json     # the same, machine-readable
curl http://127.0.0.1:9100/api/status       # the same, from a running server
```

## Tests

```bash
# Whole suite (offline — no network, no key, no DB build)
python -m pytest tests/ -q
```

`pytest` is what the pre-commit hook runs; it collects both the unittest classes
and the plain-function tests.

## Repository Layout

```
Fin/
├── sandbox_engine/       # SEC ingestion pipeline + query backend
│   ├── agents/               # research team for the `agents` answer mode
│   ├── data/                 # 30 committed filings (39 MB) — ingestion input
│   └── static/               # vendored JS for the legacy graph explorer
├── ui/fingraph/          # The web UI (port 9100) — landing, studio, auth
├── ingestion/            # Company registry (fiscal calendars) and SEC acquisition
├── benchmarks/           # 5 ingest benchmarks + the Claude-parity question harness
├── tools/                # Operator scripts (staging drain, event-code repair)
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
the test matrix and the PR process. [`AGENTS.md`](AGENTS.md)
is the engineering constitution and takes precedence over both.

A read-only architecture review runs nightly
([workflow](.github/workflows/architecture-review.yml)) and refreshes a single
`architecture-review` issue with deepening candidates. Run it on demand with
`gh workflow run architecture-review.yml -f scope=<area>`.

## License

This project is licensed under the MIT License.
