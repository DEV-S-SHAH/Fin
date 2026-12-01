# ADR-0002: Hybrid answering on the known route, and faithful no-model extraction

- **Status:** Accepted (2026-12-01)
- **Scope:** `sandbox_engine` (US / SEC). `india_graph` and `graphrag` are untouched.
- **Evidence:** `benchmarks/answer_eval.py` → `benchmarks/results/answer_eval.{md,json}`

## Context

The known route answered every question the same way: retrieve a subgraph, serialise up to
60k characters of evidence, and ask a model to find the answer. An in-process evaluation over
the 62 questions in `qa_eval.QUESTIONS` turned up four defects before any model was involved:

1. **Retrieval recall was 18/52.** `translate_for_engine` renamed `Filing.period_end_date`
   to `filing_date`, so every fiscal-year filter compared the *filing* date with the
   fiscal-year range. Every annual report was filed after its year ended, so every annual
   figure dropped out of the evidence.
2. **Company isolation leaked.** Segment nodes (keyed by name, shared across issuers) and
   8-K disclosure events were retrieved unscoped. 48 of 50 known-route questions carried
   another issuer's evidence (2,220 lines in total).
3. **Every answer that showed arithmetic was REFUSED.** `grade_answer` listed a DERIVED
   sentence's computed figures as `ungrounded_figures`, and `provenance_verdict` refuses
   on any violation. That contradicts the contract: STATED/DERIVED means SUPPORTED.
4. **No-model cold start fabricated evidence.** With no client, `ColdStartExtractor`
   returned a fixed Apple/TSMC/Foxconn payload for *any* ticker, and the synthesizer
   returned canned analyst prose. That meant 0% verbatim quotes and 48 Apple-term leaks
   across three non-Apple issuers.

## Decision

1. **Fix the four defects at their source** (smallest change each):
   - keep `period_end_date` native when the table has it (`_PREFER_NATIVE`);
   - scope segments and events to the issuer's own filings; `build_evidence(scope_ticker=)`
     resolves shared segment names to the scoped issuer's filing;
   - DERIVED is *verified*. The grader re-computes each shown figure from the sentence's
     cited figures (sum, difference, product, ratio, percent, percent change, or the sum of
     up to four). A figure that does not reproduce is GAP. Verified DERIVED figures are not
     violations;
   - no client means deterministic extraction (`coldstart_rules.py`), not the fixture.
     `verify_quotes=True` on the live paths rejects any relationship whose quote is not a
     verbatim span of the filing. The no-model synthesis lists cited evidence only.
2. **Answer quantitative questions from the graph (`fact_resolver.py`).** The resolver parses
   issuer, concept, period and operation, then reads the issuer's own `REPORTS_METRIC` /
   `HAS_SEGMENT` edges. Periods come from the issuer's `FiscalCalendar`, or, when none is
   registered, from its own 10-K. Operations are lookup, ratio, comparison, period change,
   and largest component. The largest component requires an exact, unique breakdown,
   corroborated by the prior-year column when one is filed. Evidence is built by
   `build_evidence`, so provenance is still assigned by retrieval code. The answer is
   emitted **only if the rule grader returns STATED/DERIVED for every sentence**; otherwise
   the resolver declines.
3. **`RAG_ANSWER_MODE=hybrid` is the default.** The resolver answers what it can prove, and the
   model path answers the rest, unchanged. `llm` restores the old behaviour. `resolver` runs
   with no model at all.

## Results (same 62 questions, same DB)

| | Before | After |
|---|---:|---:|
| Ground truth in the model's evidence (known route) | 18/52 overall | 38/41 known-route positives |
| Correct answers with no model | 0 | 31 (33 answered, all SUPPORTED) |
| Foreign-issuer evidence lines | 2,220 | 0 |
| Answers showing arithmetic that can be SUPPORTED | none | verified ones |
| No-model extraction: verbatim quotes / Apple leaks (non-AAPL) | 0% / 48 | 100% / 0 |

The two resolver "wrong" answers are eval-set defects, not resolver errors. "NVIDIA's net
sales for fiscal year 2024" is in NVDA's FY2026 10-K as a comparative column (60,922). TSLA
was ingested after the eval set was written, so its FY2025 revenue (94,827) is in the corpus.
Both negative controls need new premises.

## Alternatives considered

- **Model-only with a better prompt.** Rejected as the only path. With 15k characters of
  evidence per question, the model still has to choose between duplicate period lines, and
  every answer costs a model call. When no model is reachable, as in this evaluation, it
  answers nothing at all.
- **Vector retrieval.** Rejected by AGENTS.md §2, and it would not have fixed any of the
  four defects.
- **LLM extraction with verification as the only cold-start path.** Kept for when a client
  is configured. It cannot be the default, because without a key it has no output.

## Consequences

- Quantitative questions on known issuers take ~80 ms with no model, and are SUPPORTED or
  declined, never confidently wrong by construction (grader-gated).
- Rule extraction has lower recall than a good model (31 relationships across four 10-Ks),
  but everything it emits is quotable.
- Open: corpus-level questions with no issuer ("which form types are present") still route
  AMBIGUOUS, by design (no default ticker). A global catalogue answerer would need its own
  scope rule.
