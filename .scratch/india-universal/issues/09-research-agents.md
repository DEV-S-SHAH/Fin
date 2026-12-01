# 09 — Multi-agent research pipeline (india_graph/agents)

Status: needs-info
Type: task
Prompt: 9
Blocked by: 05, 06, 07, 08

Spec: `.scratch/india-universal/spec.md` · ADR: `docs/adr/0001-india-first-fingraph.md`

## What
Build the TradingAgents-style pipeline in plain Python (spec §10). No LangGraph without a written justification to the owner.

## Acceptance
- **Roles:**
  - analysts: fundamentals, technical, news/sentiment, filings/governance
  - bull ⇄ bear debate, N rounds (default 2)
  - research manager → research stance + confidence + key evidence ids
  - risk panel (aggressive / neutral / conservative)
- Every role works over the same company-scoped evidence block.
- Every output is graded. Ungrounded sentences are removed and recorded in the GAP list with their role. Agent text is never added to the evidence block.
- A deterministic research-not-advice filter, after grading, strips the spec §10 phrase list. A malformed stance → Neutral + GAP note.
- The research disclaimer is appended.
- Progress streams over the existing SSE mechanism.
- Round and token budgets are configurable. Timeout → partial report.
- AGENTS.md §5 follow-up is recorded for issue 14.

## Blocked on
- **Q2:** disclaimer wording and confidence display.
- **Q8:** budget.

## Tests (HeuristicClient, deterministic)
- The round limit is respected.
- GAP removal and listing.
- No cross-company evidence.
- The disclaimer is present.
- No BUY/SELL/HOLD/target phrase survives.
- A malformed stance fails closed.

## Comments
