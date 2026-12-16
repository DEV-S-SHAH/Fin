# AGENTS.md — FinGraph Engineering Constitution

**Read before acting. All agents must comply.**

---

## 1. PURPOSE & ARCHITECTURE

**FinGraph** — GraphRAG for Financial Insights. Retrieves, reasons over, and cites evidence from SEC filings. **Financial evidence integrity is a first-class requirement.**

**One pipeline, one graph (ADR-0007):** `sandbox_engine` — SEC-specific, deterministic, zero-LLM HTML parsing → Arrow/Parquet staging → HydraDB. US filers only (10-K, 10-Q, 8-K).

The canonical schema is five node tables (`Company`, `Filing`, `FiscalPeriod`, `MetricFact`, `NarrativeChunk`) plus the supporting `Segment`, `Section`, `Event`, `RiskFactor` and `CausalRelation`, all defined in `sandbox_engine/buffer.py`. `NarrativeChunk` carries the HNSW and BM25 indexes (`sandbox_engine/indexes.py`).

---

## 2. NON-NEGOTIABLE INVARIANTS

### Provenance
**Assigned by retrieval code, never by the model.**
- Five tags: `STATED` (direct from node), `DERIVED` (arithmetic shown), `INFERRED` (hedged + leans on STATED), `EXTERNAL` (outside corpus), `GAP` (corpus lacks answer — names what/where)
- Model may ONLY cite tags emitted by retrieval
- Grader reduces sentences to `SUPPORTED` / `QUALIFIED` / `PARTIAL` / `REFUSED` (ADR-0010). A *declared* `GAP` (a sentence citing only retrieval-issued `GAP` ledger entries) beside verified sentences → `PARTIAL`. Any other `GAP`, any violation (ungrounded figure/date, misattribution, invented tag), or nothing verified → `REFUSED`. Figures match within 0.1%.

### Deterministic SEC Ingestion
`parser.py` = zero-LLM, deterministic. LLMs allowed downstream (cold-start, synthesis) but **must not replace SEC parsing**.

### Idempotency
Writes must be idempotent at every layer:
- Cypher `MERGE` on `(id)` and `(from_id, to_id, rel_type)`
- Deduplication via `ConceptRegistry` and `drain_staging.py`
- Atomic checkpoints (`.tmp` → `os.replace`)
- Exponential backoff with jitter, respecting `Retry-After`

### Company Isolation
**Retrieval must scope to one issuer.** One graph holds multiple companies.
- Graph traversal anchors on seed tickers
- Cold-start overlays stitch via target ticker only
- `CompanyScope` (`sandbox_engine/scope.py`) enforces `is_single_company / is_cross_company / is_global`
- Misattribution check: sentence names issuer X but cites evidence from issuer Y → `GAP`
- Benchmarks forbid Apple terms in non-AAPL answers

### Fiscal Calendars
**Never assume universal fiscal year-end.** Use configured `FiscalCalendar`:
- AAPL → Sep 30, MSFT → Jun 30, TSLA → Dec 31

### Speed
Answer as fast as possible; there is no fixed time target. Live SEC fetches (`tier1_fetch.py`) keep their network limits so a stuck request cannot hang an answer.

### Graph storage
HydraDB stores the graph (`hydra_graph.py`); the server copies it into memory and queries that (`memory_graph.py`). Respect:
- `drain_staging.py` refuses while a server port (9000, 9100, 9101) is in use: a running server does not see new rows until restarted
- HydraDB keeps one relationship per (source, type, target); parallel arcs use numbered types
- Never query HydraDB live to answer a question: each round trip takes 0.2-2 s

### Graph + Retrieval
**Do not replace graph traversal with generic vector-only retrieval.** Architecture relies on:
- Graph neighborhood traversal (`traversal.py`, `graph_store.KnowledgeGraph.neighborhood()`)
- Company-aware traversal (seed protection when the edge budget bites; `tests/test_neighborhood_seed.py`)
- Issuer-scoped index search: `indexes.search_chunks(conn, CompanyScope, ...)` builds the candidate set from `Company -> Filing -> NarrativeChunk` first and only then ranks it with BM25 and HNSW (ADR-0005, ADR-0007)
- Provenance-aware evidence blocks (`build_evidence()`)

---

## 3. PIPELINE BOUNDARIES

| Pipeline | Owns |
|----------|------|
| `sandbox_engine` | SEC ingestion, routing (KNOWN/COLD_START/AMBIGUOUS), Tier-1 fetch, cold-start extraction, overlay graph, traversal, provenance, synthesis, query UI |
| `ingestion` | Multi-company orchestration, company registry, SEC acquisition, company-isolated retrieval |
| `ui` | Presentation, routing, API, auth, input validation, SSRF, rendering — **must not bypass domain boundaries** |

---

## 4. EVIDENCE & FINANCIAL DATA

**Financial claims must remain traceable to authoritative evidence.** If unavailable: represent the gap, don't invent certainty.

- Source hierarchy: SEC EDGAR (submissions + filing HTML) = PRIMARY; Company Registry = METADATA; Filing metadata = DERIVED
- Identity: Company = (ticker, CIK); Filing = CIK \| accession \| form_type
- Evidence lineage: every citable fact = `Evidence(tag, text, source, provenance, kind)` — provenance set by retrieval
- Citation: model may ONLY cite tags in evidence block; invented tags → `GAP` → `REFUSED`
- `grade_answer()` checks figures against **only cited evidence** (not whole block)
- Misattribution: sentence credits issuer X but cites evidence filed by Y → `GAP`
- Conflicts: longer description wins; populated fields not overwritten by blanks
- External: "news", "analyst", "consensus", "market share" → `EXTERNAL` → `QUALIFIED`
- Inferred: hedged + leans on prior STATED → `INFERRED`; unhedged forward claim → `GAP`

---

## 5. LLM BOUNDARIES

### ALLOWED
- Cold-start extraction (`coldstart_extract.py`)
- Answer synthesis (`coldstart_synthesis.py`, `answering.py`)
- Model access goes through `llm_client.py` only (OpenAI-compatible client: NVIDIA or local Ollama)

### FORBIDDEN
- Fabricate evidence
- Decide authoritative provenance
- Replace deterministic SEC parsing
- Bypass company isolation
- Override DB constraints
- Invent missing financial facts

---

## 6. DATABASE RULES

- Inspect schema before changes (`buffer.py` `NODE_TABLES`, `REL_TABLES`, `PRIMARY_KEYS` — `sandbox_engine/buffer.py` is the source of truth for table column names)
- No casual schema changes — understand downstream: parser → loader → traversal → provenance
- Node drift: `rebuild_node_table()`; rel drift: manual `DROP TABLE`
- Preserve: `INT64 fiscal_year`, `DATE filing_date` for correct queries

---

## 7. TESTING & QUALITY

**Before change:** inspect relevant tests, identify affected invariants.
**After change:** run smallest relevant suite; broader tests for architectural changes; benchmarks for retrieval/synthesis.

| Change Area | Required Tests |
|-------------|----------------|
| Ingestion/retrieval | `test_generic_ingestion.py`, `test_ingestion.py`, `test_router.py`, `test_canonical_load.py` |
| Schema / indexes / status | `test_canonical_schema.py`, `test_narrative_search.py`, `test_graph_status.py`, `test_load_budget.py` |
| Provenance | `test_provenance.py`, `test_provenance_ui.py` |
| Idempotency | `test_persistence_restart.py`, `test_drain_staging.py` |
| Routing | `test_router.py`, golden queries |
| Cold-start | `test_coldstart_extract.py`, `test_coldstart_stitch.py`, `test_coldstart_latency.py` |
| Graph traversal | `test_multi_hop_traversal.py`, `test_neighborhood_priority.py`, `test_neighborhood_seed.py` |
| Company isolation | `TestCompanyIsolation`, `test_narrative_search.py`, anti-leak benchmarks |
| Security | `test_ssrf.py`, `test_http_concurrency.py` |

**Benchmark-sensitive changes:** run relevant golden queries; preserve anti-leak, negative controls, minimum-hop requirements.
The benchmark is `python -m benchmarks.claude_parity` (52 questions across past, present and future; each has the answer Claude wrote for it in `benchmarks/claude_parity/questions.py`, with checks drawn from it; filed figures are pinned from SEC XBRL and live prices or filing dates are read at run time). Run it against a live server after any retrieval, routing or synthesis change. Do not edit a reference answer or its checks to make a run pass: fix the product, or say why the reference was wrong.

---

## 7a. UI DESIGN RULES

Every page (landing, auth, studio, answer, graph, provenance, compare, company) follows the **UI rules in `DESIGN.md`**. The ones agents most often break:
- **No eyebrow, kicker, overline or pill label above a heading.** The heading names its section.
- Mono uppercase is for data (tags, verdicts, tickers, figures), never to introduce a heading.
- 8px spacing grid, one accent (`#FF3C00`), hairline borders, no card inside a card.
- Landing figures come from the live graph (`/api/landing/snapshot`), never hardcoded. A missing value is shown as a gap.
- Do not change the palette, the provenance colours or the allow-listed asset set without review.

## 8. SECURITY & PERFORMANCE

### Security
- No hardcoded secrets — env-based (`NVIDIA_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `SEC_USER_AGENT`)
- Preserve SSRF protection (`FINGRAPH_SSRF_CONFIG` allow-list: `www.sec.gov`, `data.sec.gov`, Yahoo Finance)
- Validate external URLs before requests
- Auth boundaries, HMAC sessions, no secrets in logs
- **Security changes require `test_ssrf.py` + `test_http_concurrency.py`**

### Performance
- Answer as fast as possible
- Respect caching (checkpoints, disk cache, `_TTLCache`)
- Bound graph traversal (`max_hops`), context (`max_context_nodes/edges`)
- Seed-protection trimming preserved
- **Never optimize by weakening correctness or evidence integrity**

---

## 9. CHANGE DISCIPLINE

- Modify only necessary files — no unrelated refactoring
- Preserve existing behavior unless task requires change
- Inspect callers before changing interfaces (`grep` usages)
- Inspect tests before changing behavior
- Preserve backwards compatibility where practical
- Document breaking changes
- **No broad rewrites without explicit authorization**

---

## 10. AGENT OPERATING RULES

### Must
1. Read AGENTS.md before acting
2. Inspect implementation before proposing changes
3. Identify affected pipeline and invariants
4. Inspect tests
5. Make smallest correct change
6. Run relevant tests
7. Report what changed (files, functions, behavior)
8. Report test results honestly

### Must Not
- Invent architecture/requirements
- Bypass invariants (provenance, isolation, idempotency, fiscal, SLA)
- Fabricate evidence/citations
- Weaken or delete tests to pass
- Modify unrelated modules
- Silently rewrite architecture

---

## 11. STOP / ESCALATE

**Stop and escalate when:**
- Requirement conflicts with an architectural invariant
- Evidence integrity would be weakened
- Company isolation cannot be guaranteed
- Security control must be bypassed
- Unexpected DB schema change required (rel table drift, new node type)
- Breaking API change required without authorization
- Test failures cannot be explained
- Repository state is inconsistent/unexpected

**Do not guess through high-risk architectural decisions.**

---

## 12. PROJECT-SPECIFIC VS GLOBAL

**FinGraph-specific:** provenance contract, dual pipelines, company isolation, fiscal calendars, graph-storage constraints, SEC deterministic ingestion, anti-leak benchmarks.

**Generic (reusable):** read AGENTS.md first, inspect before change, smallest correct change, run tests, report honestly, stop on conflicts.

---

## 13. UNVERIFIED AREAS

Do not assume undocumented operational behavior. Verify deployment, backup/recovery, tenancy beyond Company node, or future vector-search before changing those areas.

---

## 14. COMPLETION CHECKLIST

- [ ] No rule contradicts implementation
- [ ] One pipeline, one canonical schema preserved
- [ ] Provenance explicit (retrieval-assigned)
- [ ] Company isolation explicit
- [ ] Graph-storage constraints explicit
- [ ] Testing requirements explicit
- [ ] Security requirements explicit
- [ ] No unsupported assumptions

---

## Agent skills

### Issue tracker

Issues are tracked as local markdown files under `.scratch/<feature>/`. See `docs/agents/issue-tracker.md`.

### Triage labels

Default five-role vocabulary (needs-triage, needs-info, ready-for-agent, ready-for-human, wontfix), recorded as `Status:` lines in issue files. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: root `GLOSSARY.md` + `docs/adr/`. See `docs/agents/domain.md`.

### Nightly architecture review

`.github/workflows/architecture-review.yml` runs the `improve-codebase-architecture` skill once a day at 22:30 UTC (04:00 IST) and publishes the findings to the single open issue labelled `architecture-review`. It is read-only — `plan` agent, `contents: read`, no commit and no pull request — and it replaces the issue body only when the candidate fingerprint changes. The two skills it loads (`improve-codebase-architecture`, `codebase-design`) are committed under `.agents/skills/` for that reason; the rest of `.agents/` stays local. Run it on demand with `gh workflow run architecture-review.yml -f scope=<area>`.

The issue is a set of candidates, not a plan: a candidate still needs review, an ADR check and the tests listed in section 7 before it is implemented.

---

**End of AGENTS.md**