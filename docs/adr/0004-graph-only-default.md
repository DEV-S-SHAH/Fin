# ADR-0004: Graph-only answering is the default

- **Status:** Accepted (2026-12-01)
- **Supersedes:** the default in ADR-0002 (`hybrid`). ADR-0002's resolver, grader and modes stand.
- **Scope:** `sandbox_engine` answer path (`query_ui.ask_rag`).

## Context

Measured on `data/sandbox.lbug`: routing, the fact resolver, retrieval and evidence building take
0.1–0.5 s per question. The hosted model call (Nemotron Ultra 550B on NVIDIA's endpoint) took
23–53 s when it answered, and on 2026-12-01 a question sat on an open connection for over 500 s
with no reply. `RAG_TIMEOUT=900` with two retries put the worst case at 45 minutes. The answer's
latency was the endpoint's, not the system's.

## Decision

`RAG_ANSWER_MODE=resolver` is the default, and in that mode no model is called anywhere
(`_model_allowed()` gates `_model_client` and the follow-up model):

1. Quantitative questions: the fact resolver (ADR-0002), unchanged.
2. Anything else: `extractive_answer` lays out the retrieved evidence most relevant to the
   question: reported figures as a table (line item, period in words, value as printed;
   percentages shown as %), and narrative as quotes of each passage's most relevant sentence,
   every line cited with the tag retrieval assigned. Only traced evidence is used. Headings carry
   no full stop, so the grader reads them with the cited lines beneath them. The rule grader
   decides whether the answer stands. If nothing relevant survives, the reply is the GAP it was
   before. `readable_evidence` gives the Sources list the same reading of each line.

`hybrid` and `llm` still exist and behave as before; set `RAG_ANSWER_MODE=hybrid` for model prose.

The fact store also now drops any fact whose period ends after its own filing's period
(a filing cannot report the future). Tesla's FY2020 10-K had produced "Gross Margin (FY2066)" =
2,066, which the resolver stated as fact.

## Consequences

- Answers take 1–450 ms (measured: figures ~80–150 ms, quoted answers ~170–450 ms).
- Non-figure answers are quotations, not synthesis. They can only be as good as retrieval's ranking.
  Known weak spots: lines that share many words with the question but answer a different one
  (e.g. "portion of net sales in deferred revenue"), and narrative questions where no chunk is on
  topic.
- Concept questions outside the glossary ("how is the stock market doing") get the glossary's
  "no model available" reply instead of a model explanation.
