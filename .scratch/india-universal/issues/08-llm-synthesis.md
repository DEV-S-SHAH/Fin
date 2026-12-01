# 08 — LLM synthesis for India answers

Status: needs-info
Type: task
Prompt: 8
Blocked by: 05

Spec: `.scratch/india-universal/spec.md` · ADR: `docs/adr/0001-india-first-fingraph.md`

## What
Add an LLM path in `IndiaOrchestrator.answer()` that mirrors `sandbox_engine/coldstart_synthesis.py` (spec §9).

## Acceptance
- The model receives only the `retrieve()` evidence block and may cite only its tags. Provenance stays retrieval-assigned.
- `grade_answer()` runs on the output: any GAP → REFUSED, and the misattribution check is on.
- Reuses the existing provider clients. `HeuristicClient` is used in tests.
- The template answer stays as the fallback when no key is configured.
- The prompt asks for INR crore formatting and FY labels. The grader (issue 05) verifies the figures.

## Blocked on
- **Q8:** default provider and latency budget.

## Tests
- `test_india_provenance.py` and `test_india_golden.py`.
- New `tests/test_india_synthesis.py`: invented tag → REFUSED, peer evidence → GAP, fallback with no key.

## Comments
