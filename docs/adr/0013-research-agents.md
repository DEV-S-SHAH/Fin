# ADR-0013: A research-agent team as an opt-in answer mode

Status: Proposed (branch `agents/research-team`, 2026-12-08)

## Decision

`RAG_ANSWER_MODE=agents` adds the architecture of
[TradingAgents](https://github.com/TauricResearch/TradingAgents) v1 (Apache-2.0) to the answer path:
a main agent that plans, four specialists (Equity Research, Macro Strategy, Quant Research, Risk
Analysis) that work in parallel in their own contexts, Markdown skills, and data tools. The code and
instructions in `sandbox_engine/agents/` are FinGraph's own, in Python. The default stays
`resolver` (ADR-0004) and the UI is unchanged.

The older TradingAgents pipeline (analysts, bull/bear debate, trader, risk debate, Buy/Hold/Sell)
was not chosen.

## How it keeps the invariants

- The structured answerers still go first, exactly as in `hybrid`. The team replaces only the single
  retrieval pass that feeds the model.
- One evidence ledger per question issues every tag. Agents cite tags and cannot create them.
- No tool takes a company. A run is bound to the issuer the router chose.
- Market data is `EXTERNAL`. `grade_answer` now grades any sentence citing an `EXTERNAL` line as
  `EXTERNAL`, so the verdict is at best `QUALIFIED` however the model words it.
- The final answer goes through the same writer, `verify_answer` and GAP rendering as before.
  Specialist reports are notes for the writer, never evidence.
- A model failure is an error with no verdict. A graph read failure raises.

## Limits

- Cold-start issuers are answered by the existing cold-start path, not by the team.
- Any failed model call, a specialist's included, ends the run with an error.
- The 240-second research budget is checked between model turns, so one slow turn can pass it.
  Closing the page does not stop a run already started.
- A period named only in the question is left to the agents' own searches; API filters are enforced.
- There is no calculator or visible plan: arithmetic is shown in sentences and re-checked by the grader.
- Not ported: memory and recorded decisions, plan mode, conversation compaction, user-defined agents,
  and the portfolio, valuation and screening compute tools.
- A run makes many model calls, so it takes far longer than a graph answer. It has no part in the
  Tier-1 SLA.
- `python -m benchmarks.hard_50` has not been run in this mode.
