# 10 — Research tab on the India company page

Status: ready-for-agent
Type: task
Prompt: 10
Blocked by: 03, 09

Spec: `.scratch/india-universal/spec.md` · ADR: `docs/adr/0001-india-first-fingraph.md`

## What
Add a **Research** tab in `ui/fingraph/studio` that runs issue 09's pipeline.

## Acceptance
- A live agent timeline: one card per role with its status, fed by SSE.
- Analyst reports with provenance badges and clickable citations (NSE/BSE URL + page).
- Bull vs bear in two columns, the stance card (no BUY/SELL wording anywhere in the UI), the risk panel and the GAP list ("what the corpus could not answer").
- The disclaimer is always visible and included in exports.
- Markdown/PDF export reuses `studio/reports.js`.
- Mobile-friendly, light and dark.

## Verify
Run it in the browser and describe the result.

## Comments
