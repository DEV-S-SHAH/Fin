# 15 — Optional on-disk company cache with per-source TTL

Status: needs-info
Type: task
Prompt: none (suggested prompt below)
Blocked by: 04

Spec: `.scratch/india-universal/spec.md` · ADR: `docs/adr/0001-india-first-fingraph.md`

## What
Implement the company cache from spec §5 so that "all companies" is fast on repeat visits. No prompt in `prompts.md` covers this. Run it after prompt 4 and before prompt 6.

## Acceptance
- Layout: `data/india/cache/<canonical-key>/metadata.json` + `records/<source>.json`. The schema is versioned.
- **Stores** metadata and parsed records only.
- **Never stores** graphs, provenance tags, answers, questions, raw payloads, headers/cookies or SAMPLE data.
- Writes are atomic (`.tmp` in the same dir → `os.replace`), happen only after a successful fetch, and a blocked or empty fetch never overwrites good records.
- Replay goes through `GraphWriter`, so provenance is assigned on read. The canonical key is stamped from the session, not the file.
- Per-source TTLs come from config. Corrupt data or a version mismatch counts as a miss.
- Switches: `FINGRAPH_INDIA_CACHE`, `FINGRAPH_INDIA_CACHE_DIR`.

## Blocked on
Q3: default on/off, TTL values, sharing and size cap.

## Tests
- Hit/miss/expiry per source.
- Atomic write (simulated crash).
- Idempotent rewrite.
- Blocked fetch keeps old records.
- Fixture data is never cached.
- A tampered `cin` in the file is ignored.
- Provenance on replay equals provenance live.

## Suggested prompt
```
Read AGENTS.md, docs/adr/0001-india-first-fingraph.md and spec §5. Add an optional on-disk company
cache in india_graph/cache.py: per canonical key, metadata + parsed Source records only, per-source
TTL, atomic .tmp -> os.replace writes, schema version, replay through GraphWriter so provenance is
assigned on read. Never cache graphs, provenance tags, answers, raw payloads or SAMPLE data. Wire it
into IndiaOrchestrator.build_for_cin behind FINGRAPH_INDIA_CACHE. Tests per issue 15; run
tests/test_india_*.py.
```

## Comments
