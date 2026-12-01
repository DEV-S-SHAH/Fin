# Contributing to FinGraph

FinGraph is GraphRAG for Financial Insights — it turns SEC filings (and, separately, Indian exchange filings) into a queryable property graph with provenance-tagged evidence. Contributions are welcome. Read this guide before opening a pull request.

> **Note:** [`AGENTS.md`](AGENTS.md) is the authoritative engineering constitution. Where this document and AGENTS.md overlap, AGENTS.md takes precedence.

---

## Table of Contents

1. [Quick Start](#quick-start)
2. [What Lives Where](#what-lives-where)
3. [Non-Negotiable Invariants](#non-negotiable-invariants)
4. [How to Contribute](#how-to-contribute)
5. [Coding Standards](#coding-standards)
6. [Testing](#testing)
7. [Security](#security)
8. [Pull Request Process](#pull-request-process)
9. [Code of Conduct](#code-of-conduct)

---

## Quick Start

**Requires:** Python 3.13, no Node.js, no Docker, no database server.

```bash
git clone https://github.com/DEV-S-SHAH/Fin.git
cd Fin

python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env            # optional: add an NVIDIA key for model answers
python -m sandbox_engine --reset    # builds the graph from committed filings (~45 s)

python -m ui.fingraph --port 9100 --no-browser
# → http://127.0.0.1:9100  (studio at /app)
```

- Ingestion and the default graph-only answering need **no API key and no network**.
- `SEC_USER_AGENT` is worth setting (for example `FinGraph dev you@example.com`) when
  you exercise the live EDGAR path; SEC rejects requests without a contact.
- `.env` is gitignored. Never commit a real key.

---

## What Lives Where

| Path | Owns |
|------|------|
| `sandbox_engine/` | SEC-specific, deterministic HTML parsing → Arrow/Parquet → LadybugDB; traversal, provenance, graph-only answering. `sandbox_engine/data/` holds the committed filings (the ingestion input). |
| `ui/fingraph/` | The single web UI (port 9100): landing, studio, auth, compare, graph and provenance views. Presentation and routing only — it must not bypass domain boundaries. |
| `india_graph/` | India-only, per-session in-memory graph (NSE/BSE/MCA scrapers + NetworkX), destroyed after the TTL. |
| `graphrag/` | Domain-agnostic PDF ingestion, chunking, LLM triple extraction, general QA. |
| `ingestion/` | Generic multi-company ingestion pipeline and company registry. |
| `tests/` | The test suite and its fixtures. |
| `benchmarks/` | Load-test, 50-query and answer-quality harnesses (output in `benchmarks/results/` is generated). |
| `tools/` | Operator scripts (staging drain, SEC fetch/ingest, fixture generator). |
| `data/` | **Runtime data, gitignored**: the built `sandbox.lbug`, staging spill, concept registry and checkpoints. Rebuild with `python -m sandbox_engine --reset`. |

`graphrag` and `sandbox_engine` are **two distinct pipelines** that happen to share LadybugDB. Do not treat them as interchangeable.

---

## Non-Negotiable Invariants

These come from AGENTS.md. A change that weakens one needs explicit maintainer sign-off, not a workaround.

- **Provenance** is assigned by retrieval code, never by the model. Five tags: `STATED`, `DERIVED`, `INFERRED`, `EXTERNAL`, `GAP`. The model may only cite tags that appear in the evidence block; any `GAP` makes the answer `REFUSED`.
- **Company isolation**: retrieval scopes to one issuer. A sentence that credits issuer X but cites evidence filed by Y is a `GAP`.
- **Fiscal calendars**: never assume a universal fiscal year-end — AAPL → Sep 30, MSFT → Jun 30, TSLA → Dec 31.
- **Idempotency**: writes are idempotent at every layer (`MERGE` on `(id)` and `(from_id, to_id, rel_type)`, `ConceptRegistry`, `.tmp → os.replace` checkpoints).
- **Tier-1 SLA**: the runtime SEC fetch has a 2.5 s hard budget (`MAX_TOTAL_BUDGET_SECONDS`). Do not raise timeouts without review.
- **LadybugDB**: single writer, exclusive write lock. No `ALTER TABLE ADD COLUMN` — node drift means rename/recreate/copy/drop; relationship drift is a `SchemaDriftError`. `ensure_schema()` introspects every table because `CREATE IF NOT EXISTS` accepts drifted tables silently.
- **Graph, not just vectors**: keep graph neighbourhood traversal and company-aware seed protection; do not replace it with vector-only retrieval.

---

## How to Contribute

### 1. Pick or file an issue

Issues and specs are markdown files in `.scratch/<feature-slug>/` — see
[`docs/agents/issue-tracker.md`](docs/agents/issue-tracker.md) for the layout and
[`docs/agents/triage-labels.md`](docs/agents/triage-labels.md) for the `Status:`
vocabulary. Discuss scope in an issue before a large change.

### 2. Create a branch

```bash
git checkout -b feature/your-feature-name
```

### 3. Make the change

- Make the smallest correct change; no unrelated refactoring.
- Preserve existing behaviour unless the task requires change.
- Inspect callers before changing an interface (`grep` usages).
- Inspect tests before changing behaviour.
- Do not commit `.env`, `data/` or `benchmarks/results/` — they are gitignored.

### 4. Run the tests

```bash
# Whole suite (offline — no network, no key, no DB build)
python -m pytest tests/ -q
python -m pytest sandbox_engine/ -q

# Fast subset while iterating, e.g.
python -m pytest tests/test_router.py tests/test_provenance.py -q
```

### 5. Commit

Use a conventional prefix and say what changed and why:

```
feat(sandbox_engine): resolve reported figures without a model
fix(ui): keep the studio graph from dropping cited edges
docs: explain the data/ layout
test: cover cold-start latency budget
```

`pre-commit` is optional (`pip install pre-commit && pre-commit install`); it runs
ruff and pytest. You can run the same checks by hand:

```bash
python -m pytest tests/ -q
pip install ruff && ruff check sandbox_engine/ tests/
```

### 6. Open a pull request

- Describe what changed and why.
- Include before/after evidence (screenshots for UI work, test output for logic).
- State whether it is a one-way or two-way door change.

---

## Coding Standards

### Language-specific rules

- **Python**: type hints on public functions; docstrings for modules and public classes; f-strings for formatting.
- **JavaScript**: ES modules (`import`/`export`); `d3` for graph visualization; no `var`; null-guard every DOM lookup (`$()` can return null).
- **CSS**: use the design-system tokens (`var(--primary)`, `var(--dur)`, …); no hardcoded colours where a token exists.

### Adding a company to the SEC corpus

The document tree *is* the scope — the resolver never names a company:

```
sandbox_engine/data/<company>/<year>/<form>/*.htm     # form ∈ 10k, 10q, 8k
```

Drop the filing in, then rebuild (`python -m sandbox_engine --reset`). The folder
labels the form; the parser reads company, ticker and fiscal year from the filing.
Add a benchmark or test that names the new issuer's own figures, and never answer
one issuer's question with another issuer's evidence.

### Database changes

Read `sandbox_engine/buffer.py` (`NODE_TABLES`, `REL_TABLES`, `PRIMARY_KEYS`) before
touching the schema — it is the source of truth for table columns. Understand the
downstream chain (parser → loader → traversal → provenance) and expect to update
`test_persistence_restart.py`. Unexpected node or relationship drift is a
stop-and-escalate item.

### AGENTS.md overrides

`AGENTS.md` is the repo's engineering constitution. Read it before acting. It
overrides this document where they overlap.

---

## Testing

| Change area | Required tests |
|-------------|---------------|
| Ingestion/retrieval | `test_generic_ingestion.py`, `test_ingestion.py`, `test_router.py` |
| Provenance | `test_provenance.py`, `test_provenance_ui.py` |
| Idempotency | `test_persistence_restart.py`, `test_drain_staging.py` |
| Routing | `test_router.py`, golden queries |
| Cold-start | `test_coldstart_extract.py`, `test_coldstart_stitch.py`, `test_coldstart_latency.py` |
| Graph traversal | `test_multi_hop_traversal.py`, `test_neighborhood_priority.py` |
| Company isolation | `TestCompanyIsolation` in `test_generic_ingestion.py`, anti-leak checks in `test_benchmark_runner.py` |
| Security | `test_ssrf.py`, `test_http_concurrency.py` |
| Benchmarks | `python -m sandbox_engine --reset` → all five pass; `--verify-only` re-runs them without ingesting |

### Before you submit

1. Inspect the relevant tests and identify the invariants they pin.
2. Make the change.
3. Run the smallest relevant suite; run the whole suite for architectural changes.
4. Benchmark-sensitive changes: run the golden queries; keep anti-leak, negative controls and minimum-hop requirements intact.
5. Report test results honestly — including anything you could not run.

---

## Security

- **No hardcoded secrets** — use environment variables (`NVIDIA_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `SEC_USER_AGENT`).
- Preserve SSRF protection: the SEC allow-list (`www.sec.gov`, `data.sec.gov`, Yahoo Finance) and the India allow-list (`nseindia.com` and its archive hosts, `bseindia.com`, `mca.gov.in`, `sebi.gov.in`, `google.com`). Validate any external URL before requesting it.
- Keep auth boundaries and HMAC sessions intact; no secrets in logs.
- Security changes require `test_ssrf.py` and `test_http_concurrency.py` to pass.

---

## Pull Request Process

1. Open a draft PR early if you want feedback on direction.
2. Run the tests locally — there is no hosted CI, so the PR description should show what you ran and the result.
3. Request review from a maintainer.
4. Address review feedback; keep unrelated changes out of the branch.
5. A maintainer merges after approval.

---

## Code of Conduct

Be respectful, inclusive, and constructive. Harassment of any kind is not tolerated.

This project is released under the MIT License (see [`README.md`](README.md)).
