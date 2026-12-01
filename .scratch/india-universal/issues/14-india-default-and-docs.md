# 14 — Make India the default market; update docs and AGENTS.md

Status: ready-for-agent
Type: task
Prompt: 14
Blocked by: 10, 11, 12, 13

Spec: `.scratch/india-universal/spec.md` · ADR: `docs/adr/0001-india-first-fingraph.md`

## What
Make India the default on the landing page and in the studio. US stays behind the switch.

## Acceptance
- Landing copy and ticker strip show NIFTY 50, SENSEX, BANK NIFTY and INR.
- README Quick Start covers the India flow.
- AGENTS.md updates:
  - add `india_graph` to §3
  - add the India SSRF hosts to §8
  - add the research-not-advice rule
  - list the India research agents and synthesis as allowed LLM use in §5
  - add an India row set to the §7 test table
- Remove `india_graph/ui.py` (Streamlit) **only** at feature parity; otherwise list the gaps (Q11).
- Run the full offline suites and report the results honestly.

## Comments
