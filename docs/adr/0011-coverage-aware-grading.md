# ADR-0011: Coverage-aware grading, silent-subject disclosure and source-derived provenance summary

- **Status:** Accepted (2026-12-05).
- **Amends:** ADR-0010 (`PARTIAL`, declared gaps) and AGENTS.md section 2 (grader reductions).

## Context

The grader judged each sentence against the evidence it cited and nothing else. An answer that gave FY2025
revenue, dropped the FY2024 the question also asked for, and cited a real filing line was `SUPPORTED`. A risk or
relationship question the filings are silent on ("Does Apple depend on Foxconn?") was `SUPPORTED` by unrelated cited
text. The UI's "calculated" label was read from the *sentence* mix, so an answer whose cited sources were all
`STATED` could be labelled as calculated because one sentence showed arithmetic. A comparison question's
"ask each company separately" suggestions were built by deleting the other name and left fragments ("compare with 's?").

## Decision

1. **Coverage** (`sandbox_engine/coverage.py`, deterministic, no model). The question is read into requirements:
   fiscal years (ranges, "last three years"; "since 2020" is a bound, not a period), metrics (`xbrl_metrics` lexicon
   plus ratio words), metric x year pairs when the question names several of either, qualifiers (segment, region,
   quarter, GAAP basis), sub-questions, and the *subject* of a risk or relationship question. Each is **answered**
   (a verified sentence, or the evidence it cites, carries it), **disclosed** (a *declared* gap, ADR-0010, or a
   sentence that says the retrieved filings do not mention it and is true of the evidence) or **missing**.
2. **Verdict.** `grade_answer` attaches `GradedAnswer.coverage` when it is given a question. A missing requirement
   makes an otherwise `SUPPORTED`/`QUALIFIED` answer `PARTIAL`. It never produces `REFUSED`: nothing stated is
   wrong, something asked is absent. Refusal rules are unchanged.
3. **Silent subject.** For a risk or relationship question the subject (named things first, else topic words) must
   appear in a cited line, or the answer must say the filings do not mention it. A model sentence "The retrieved
   filings do not mention Foxconn." is graded a *declared* gap only if Foxconn is in none of the evidence; if it is,
   the sentence is an ordinary undeclared `GAP`. Provenance is still decided by code, not by the sentence.
4. **Provenance summary.** `summarise_sources` counts the tags on the cited `sources` records; every response carries
   it as `provenance_summary` (`tags`, `has_derived`, `all_stated`). The UI reads "calculated" from it, never from
   the sentence mix. Responses also carry `coverage` and `omissions`.
5. **Cross-company.** `_per_company_questions` removes the other company's name *with* its joiner and possessive, and
   rebuilds from the topic words when the result would still name another company, lost its own, or end in a dangling
   comparative. A `multi_company` response carries `per_company_questions`, which are also its follow-ups.

## Consequences

- `PARTIAL` is now also "incomplete". The studio lists the omissions under the provenance line.
- Known limits: matching is lexical; a metric outside the `xbrl_metrics` lexicon is not a requirement; sub-questions
  are judged by the share of their topic words the answer reaches; a year the question names that the answer
  describes without a year ("last year") is read as missing unless a cited line carries that fiscal year.
