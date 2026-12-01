# 07 — News source and lexicon sentiment

Status: needs-info
Type: research → task
Prompt: 7
Blocked by: 04, 15

Spec: `.scratch/india-universal/spec.md` · ADR: `docs/adr/0001-india-first-fingraph.md`

## What
Add an India news source. Review each candidate's robots.txt and terms, and **report the chosen outlets and the reasons to the owner before implementing** (Q10).

## Acceptance
- News is EXTERNAL, and each new source name is added explicitly to the external set.
- Store headline, outlet, `published_at` (IST), url and matched company. Dedupe by URL hash (idempotent).
- Drop items that do not name the bound company. A peer-only story is never evidence (company isolation).
- Deterministic lexicon sentiment is DERIVED with inputs recorded. No LLM.
- Hosts are added to the SSRF allow-list with comments.

## Tests
- Mocked feeds.
- A peer-only article is excluded.
- Dedupe idempotency.
- Sentiment determinism.
- `test_ssrf.py`.

## Comments
