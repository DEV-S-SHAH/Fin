# 05 — Fundamentals, shareholding, corporate actions and DERIVED ratios

Status: ready-for-agent
Type: task
Prompt: 5
Blocked by: 04

Spec: `.scratch/india-universal/spec.md` · ADR: `docs/adr/0001-india-first-fingraph.md`

## What
Each company graph holds 8 quarters + 5 FYs of revenue, EBITDA, PAT, EPS, total assets, net worth, debt and CFO, plus shareholding (promoter / FII / DII / public, pledge %), corporate actions and credit-rating announcements (spec §8).

## Acceptance
- XBRL from NSE/BSE result filings is preferred and parsed deterministically with zero LLM.
- Standalone and consolidated are separate series and are never mixed.
- Amounts are normalised to rupees with `original_unit`.
- Period labels (`Q1FY26`…) come from `FiscalCalendar` by code.
- New `india_graph/ratios.py`: margins, YoY/QoQ, ROE, D/E, interest cover. These are DERIVED nodes recording `formula` and `inputs` (evidence ids and values), so the evidence block shows the arithmetic.
- `format_inr()` display helper (Indian grouping, L/Cr).
- **Grader:** `normalise_number` / figure matching accepts `₹`, `1,23,456`, `Cr`/`crore`/`L`/`lakh`/`lakh crore` (spec §6).

## Tests
- Fixture XBRL.
- Consolidated/standalone separation.
- FY labelling, including a non-March FYE and the quarter ending 2026-09-30 → Q2FY27.
- INR formatting and grader parity, e.g. `₹1,234.5 Cr` matches 12,345,000,000.
- Ratios show their inputs.
- `test_india_provenance.py`.

## Comments
