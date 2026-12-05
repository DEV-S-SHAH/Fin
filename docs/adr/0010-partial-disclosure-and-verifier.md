# ADR-0010: Partial disclosure, declared gaps and the deterministic verifier

- **Status:** Accepted (2026-12-05).
- **Amends:** AGENTS.md section 2 ("any `GAP` -> `REFUSED`") and the `provenance_verdict` contract.
- **Builds on:** ADR-0002 (hybrid answering), ADR-0009 (hybrid retrieval, evidence ledger).

## Context

Grading was already rule-based and hybrid answering already the default. What cost readers answers was the
refusal rule: one `GAP` sentence among nine `STATED` ones made the whole answer `REFUSED`, so a question about
two metrics where one was unreported returned nothing. Figures were also matched only at the precision the
answer showed, and dates were not checked at all.

## Decision

1. **Evidence Ledger.** `hybrid_retrieval.to_evidence` is the ledger: every filed fact, calculation, narrative
   excerpt and market quote gets `E1..En`, a `Source` and a code-assigned provenance. A missing metric, period or
   narrative (`Gap`) is now a ledger entry too (`kind="Gap"`, provenance `GAP`), so it can be cited.
2. **Declared gaps.** A sentence that cites only `GAP`-provenance ledger entries and states no ungrounded figure
   is a *declared* gap (`Verdict.declared`) only if it also says the thing is missing and carries no hedge or
   outside-corpus marker. A claim citing a `GAP` entry is a plain `GAP`. The model cannot set `declared`; it is
   derived from the cited entry's provenance and the sentence.
3. **Verdicts.** `PARTIAL` = at least one verified sentence plus declared gaps. `REFUSED` is unchanged for any
   violation (ungrounded figure or date, misattributed issuer, invented tag), any undeclared `GAP` sentence,
   and an answer with nothing verified. Full refusals for private or out-of-corpus questions are unchanged
   (`render_gap`).
4. **Verifier.** `grade_answer` accepts a figure within 0.1% (`FIGURE_TOLERANCE`) of a cited figure at any filing
   scale, never beyond four decimals; percentages are never rescaled and every percentage is checked; dates (ISO, "September 27, 2025", "Sept. 2025",
   9/27/2025) must appear in the cited entries or their source, on cited and uncited sentences alike; issuer names keep the
   existing misattribution rule. `verify_answer` strips ungrounded sentences and regrades, so one fabricated
   sentence no longer discards the verified ones; it repeats until stable. A REFUSED result is replaced by the GAP rendering, never shown. It runs on the model path and the cold-start path.
5. **Harness.** `eval_set` and `benchmarks/answer_eval.py` report citation traceability (target 100%), prose
   defects (target 0) and partial disclosures; untraceable citations and prose defects are contract breaches.

## Consequences

- The `PARTIAL` verdict is new on the wire; the studio renders it as a warning.
- Not done here: the KNOWN model path still builds its prompt through `Retriever`, not `HybridEngine`, so gap
  entries reach the model only once that path moves onto the engine (ADR-0009's separate decision).
- 0.1% tolerance means "416,000" is grounded by 416,161. That is the stated rounding policy, not a loophole to widen.
- Known limits: company names are checked by the misattribution rule against issuers present in the ledger, so a
  name for an issuer absent from the ledger is not caught. Prose checks are regex-based. `strip_ungrounded` rejoins
  sentences with a space, so list formatting is lost in a stripped answer.
