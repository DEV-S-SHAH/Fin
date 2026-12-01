# ADR-0003: Direct answers for questions that need no graph, and reader-ready answer formatting

- **Status:** Accepted (2026-12-01)
- **Scope:** `sandbox_engine` (US / SEC) and the `ui/fingraph` studio. `india_graph` and `graphrag` are untouched.
- **Builds on:** ADR-0002 (hybrid answering).

## Context

Every question went through the company router. A question that named no issuer could only end
one way: "Please specify a valid company name or stock ticker". That covered three kinds of
question that never needed the graph:

- conversation: "hi", "thanks", "what can you do?";
- the catalogue: "which companies are covered?";
- finance concepts: "what is EBITDA?", "10-K vs 10-Q", "how is operating margin calculated?".

Some concept questions were worse than refused. The router reads a bare upper-case word as a
ticker, so "What does FCF mean?" cold-started First Commonwealth Financial, "What is revenue
recognition under ASC 606?" cold-started the ticker ASC, and "What is the P/E ratio?" and
"What is a 20-F?" offered pick lists of companies matching "E" and "F".

Answers from the fact resolver were correct but hard to read: "Apple Inc (AAPL)'s total net sales
for the fiscal year ended September 27, 2025 was 416,161 USD [E1]". That is $416.2 billion,
but nothing said the figure was in millions. "Compare MSFT's operating margin to its prior year"
answered the current margin and ignored the comparison. "How did revenue change from fiscal 2025
to fiscal 2026?" was declined because only the first year was parsed. Nothing showed the reader
which filing a cited figure came from.

## Decision

1. **A direct route (`GENERAL`), decided before the router** (`general_answer.classify_direct`,
   deterministic, no LLM). A question is answered directly only when it is shaped like a
   greeting, a capabilities or catalogue question, or a definition ("what is/are…", "define…",
   "explain…", "how is … calculated", "difference between…"), **and** nothing in it points at an
   issuer, a period or a filed figure: no capitalised name, possessive, ticker, cashtag, year,
   dollar amount or "its/their/latest". Everything else goes to the router exactly as before.
   A bare term ("net sales?") and past tense ("What were net sales?") still get "which company?".
   After the router, a definition question that named no company and is not in the glossary
   (`classify_fallback`) is also answered directly. A pick list from the router is never
   overridden.
2. **Provenance stays code-assigned.** Every sentence of a direct answer is `EXTERNAL`, so
   `provenance_verdict` reduces it to `QUALIFIED`: a definition can never be shown as a
   `SUPPORTED` filing fact. Concepts come from a curated glossary (49 entries) with a formula and
   a note on where the item lives in a filing. A configured model is asked only for concepts the
   glossary lacks. It is told to stay general, its prose is still tagged `EXTERNAL` by code, and
   an answer that names a corpus issuer is refused (the misattribution rule, with nothing cited).
   Conversation and the catalogue make no claim and carry no verdict, never a default `REFUSED`.
3. **Resolver formatting.** The scale is proven, never guessed: a `RawFact` in the same filing
   whose value is the metric's value × 10^scale shows the figure is in millions. The answer then
   reads "$416,161 million ($416.2 billion)". The grader already accepts a rounded restatement of
   a cited figure. Without that proof the value is stated as printed. Per-share figures read
   "$4.90". Two named fiscal years with a change cue are two periods, and "prior year" adds the
   year before. A margin against the prior year shows both margins and the change in percentage
   points, all as re-verified `DERIVED` arithmetic. The rule grader still gates every resolver
   answer.
4. **Sources.** Every graph payload carries `sources`: one record per cited tag, built from the
   `EvidenceRef`s retrieval issued and never from model text. Each record holds the evidence line
   as the quote, the filing citation, and an SEC EDGAR link: the filing index when the accession
   number is real, otherwise the issuer's filing list for that form. The studio renders the
   records under the answer.
5. **Model-path format.** The answer prompt asks for a direct one- or two-sentence answer, then
   bullets that are complete cited sentences. It forbids headings, tables and bare bold labels,
   because the grader judges each sentence and an uncited heading would be graded `GAP`. It also
   forbids adding a unit or currency the evidence does not state.

## Results

- 29 direct questions recognised before routing. 20 company-phrased questions, including
  possessives, tickers, cashtags, years, "their" and bare line items, never answered directly
  (`tests/test_general_answer.py`).
- `benchmarks/answer_eval.py` on the same 62 questions: resolver 33 answered, 31 correct, the same
  2 eval-set defects as ADR-0002, 33/33 graded `SUPPORTED`. The per-question table is unchanged.
- New resolver answers, both graded `SUPPORTED`: MSFT revenue FY2025→FY2026
  (+50,115, +17.8%) and MSFT operating margin vs the prior year (45.6% → 46.8%, +1.2 pp).

## Alternatives considered

- **An LLM intent classifier.** Rejected. Routing must be deterministic and cheap, it must work
  with no model, and a misclassification here would answer a company question from a glossary.
- **Extending `EntityRoute` with `GENERAL`.** Rejected. The router's outcomes are about *which
  issuer*, and a question with no issuer is decided before the router runs. `GENERAL` is a wire
  route name, not a router state.
- **Answering every no-issuer question with the model.** Rejected as the default. It costs a call,
  needs a key (the configured NVIDIA key currently returns 403), and gives a different answer each
  time. The glossary answers the common terms identically and instantly.

## Consequences

- Concept questions are answered in under 1 ms with no model. "Which companies are covered" reads
  the company table.
- The glossary is curated text. A wrong definition would be served with confidence, so every entry
  carries the general-knowledge disclosure, and changes to it are content changes that need review.
- Follow-up questions without a company ("what is their EPS?") still ask for one. There is no
  conversation memory on this route.
