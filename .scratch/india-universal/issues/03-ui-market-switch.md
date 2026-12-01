# 03 — Market switch (US | India) in the studio

Status: ready-for-agent
Type: task
Prompt: 3
Blocked by: 02

Spec: `.scratch/india-universal/spec.md` · ADR: `docs/adr/0001-india-first-fingraph.md`

## What
Add a global **Market** toggle in the studio header. Default `IN`. Remember it in `localStorage`, with every access wrapped in try/catch.

## Acceptance
- India typeahead calls `/api/india/companies/search` and shows symbol, BSE code, name, exchange(s) and ISIN.
- Picking a company creates and binds a session. Chat goes to `/ask`. Answers use the existing provenance badges / verdict styles.
- The graph tab renders `/graph` with the existing `graph.js`.
- Shows a "Building graph from NSE/BSE/MCA…" state plus per-source status (ok / blocked / empty).
- Fixture data is visibly labelled **SAMPLE DATA**. `cin_unresolved` shows as "CIN unresolved".
- Dates and times render in IST. Amounts render through a shared `formatINR` (spec §7).
- US flow is unchanged. There are no shared backend code paths between markets.

## Verify
Run `python -m ui.fingraph --port 9100` and describe what you saw, in both markets, light and dark, at phone width.

## Comments
