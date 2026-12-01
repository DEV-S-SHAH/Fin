# 02 — Serve india_graph over HTTP from the FinGraph server

Status: ready-for-agent
Type: task
Prompt: 2
Blocked by: 01

Spec: `.scratch/india-universal/spec.md` · ADR: `docs/adr/0001-india-first-fingraph.md`

## What
Add a thin adapter `ui/fingraph/india_api.py`, dispatched from `server.py`, that exposes `india_graph` without FastAPI.

Routes:
- `GET /api/india/companies/search?q=&limit=`
- `POST /api/india/session`
- `POST /api/india/session/{id}/bind`
- `POST /api/india/session/{id}/ask`
- `GET /api/india/session/{id}/graph`
- `DELETE /api/india/session/{id}`

## Acceptance
- Handlers only validate, call `india_graph` and shape JSON. They contain no scraping, provenance or grading logic (spec §3).
- Uses one module-level `SessionManager` (TTL sweeper) and reuses the server's auth/rate-limit patterns.
- Validation: symbol `^[A-Z0-9&.\-]{1,20}$` or 6-digit BSE code or ISIN `^IN[A-Z0-9]{10}$`; question ≤ 1,000 chars; `limit` ≤ server cap. Bad input → 400 with no stack trace.
- The bind response includes `canonical_key`, `cin_unresolved`, `fixture` (bool) and the identity tuple (spec §4).
- No secrets, questions or session ids at INFO in logs.
- US routes are byte-for-byte unchanged.

## Tests
New `tests/test_india_api.py` with mocked sources and no network. Also run `test_ssrf.py`, `test_http_concurrency.py` and `tests/test_india_*.py`.

## Comments
