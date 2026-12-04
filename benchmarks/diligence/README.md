# Due-diligence eval

Runs a question bank about one company through the engine and grades three things per answer:
**extraction** (was the evidence fit to answer from), **display** (is what the reader sees whole),
**fulfilment** (does it answer *this* question). The report ranks the engine areas that cost the most questions.

```
python -m benchmarks.diligence --bank benchmarks/diligence/banks/meta_100.md        # ask + grade
python -m benchmarks.diligence --bank <bank> --from-capture <x.capture.json>        # re-grade only
python -m benchmarks.diligence --bank <bank> --only 14,15 --no-pin                  # ask cold, no company pinned
```

Output: `benchmarks/results/diligence/<bank>.{md,summary.json,capture.json}`.
`benchmarks/results` is git-ignored, so results stay local. The first run of `meta_100`, before the engine work, fulfilled 5/100.

## A new company

Write a bank in the format of `banks/meta_100.md` (header lines `company:` / `ticker:`, then `A. Title — Questions a–b`,
`Documents: …`, `1. question`). The ticker is **pinned** as the session's subject, so questions say "its" / "the company"
instead of naming it; pass `--no-pin` to ask each question cold.

## Layout (one concern per module; only `runner` imports the engine)

| module | does |
|---|---|
| `bank.py` | parse a bank into `Question`s |
| `runner.py` | ask each question, keep the payload (errors are data) |
| `kinds.py` | what a question asks for: figure / trend / breakdown / forward / market / governance / narrative |
| `graders.py` | the three graders; every failure is a stable flag |
| `report.py` | flags → root causes → engine areas (`AREA`), section and kind tables |

The graders are heuristic. They catch routing, wrong-metric, off-topic, duplicate and missing-source failures; they
cannot tell a *correct* narrative quote from a plausible one. Read a sample of answers as well as the score.
