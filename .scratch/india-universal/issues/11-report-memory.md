# 11 — Research report memory and diff

Status: ready-for-agent
Type: task
Prompt: 11
Blocked by: 09

Spec: `.scratch/india-universal/spec.md` · ADR: `docs/adr/0001-india-first-fingraph.md`

## What
Persist each completed research report (spec §11).

## Acceptance
- Path: `data/india/reports/<canonical-key>/<ISO-date>-<config-hash>.json`.
- Writes are atomic (`.tmp` → `os.replace`) and idempotent on `(key, date, config hash)`.
- "What changed since last report" diffs stance, key metrics and new announcements, and is DERIVED with both reports as inputs.
- No trade or return-based learning.
- Per-company report list in the UI.

## Open
Q5: whether reports migrate across a CIN change.

## Tests
- Idempotent rewrite.
- Crash mid-write leaves no partial file.
- Diff correctness.
- Reports for company A are never listed under B.

## Comments
