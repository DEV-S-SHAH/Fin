# 12 — India peer comparison with explicit cross-company scope

Status: ready-for-agent
Type: task
Prompt: 12
Blocked by: 03, 05

Spec: `.scratch/india-universal/spec.md` · ADR: `docs/adr/0001-india-first-fingraph.md`

## What
Add India peer comparison: 2–5 companies, or sector peers from the directory industry field (spec §12).

## Acceptance
- One isolated session graph per company. Graphs are never merged.
- Each row cites its own company's evidence. Misattribution → GAP.
- Same-basis rule: same FY label and same standalone/consolidated basis, otherwise GAP.
- Wired into `ui/fingraph/compare/` behind the Market switch.
- Single-company sessions still refuse cross-company questions.

## Tests
- Anti-leak: A's terms never appear in a B-only answer.
- Basis mismatch → GAP.
- Period mismatch → GAP.
- `TestCompanyIsolation`-style cases.

## Comments
