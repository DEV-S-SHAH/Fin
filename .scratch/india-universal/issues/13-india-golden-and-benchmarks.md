# 13 — India golden queries and benchmarks

Status: ready-for-agent
Type: task
Prompt: 13
Blocked by: 09, 11, 12

Spec: `.scratch/india-universal/spec.md` · ADR: `docs/adr/0001-india-first-fingraph.md`

## What
Build a ~30-query offline suite over fixtures for 5 companies: a bank, an IT company, an FMCG company, a PSU and an SME. It extends `tests/test_india_golden.py` and `benchmarks/`.

## Covers
- Point lookups.
- QoQ/YoY DERIVED.
- FY-label correctness.
- Shareholding.
- Negative control (missing figure → GAP).
- Anti-leak between companies.
- Unhedged forward claim → GAP.
- Research disclaimer present and no BUY/SELL.
- INR crore figures grade SUPPORTED.

## Report
Pass rate and latency. **Never weaken existing assertions.**

## Comments
