# ADR-0008: XBRL-first numbers, narrative-only HTML, CIK on every node

- **Status:** Accepted (2026-12-05).
- **Amends:** ADR-0007 (schema: `MetricFact` and the issuer-owned tables gain columns; `fact_origin` gains two values).

## Context

Figures were read from the filing's own HTML: statement tables and inline XBRL. Table scraping carries unit and column-header ambiguity (`391,035` "in millions"), and a filing's fiscal-year label is not reliable for the comparative columns it prints. SEC already publishes every tagged figure, exactly, at `data.sec.gov/api/xbrl/companyfacts`. Isolation rested on `ticker` alone; `Company.cik` was the only CIK in the graph.

## Decision

1. **Numbers from the Company Facts API** (`xbrl_companyfacts.py`): fetched through `sec_http.sec_get_with_backoff` (SSRF allow-list, a `SEC_USER_AGENT` that names the caller and a real contact address, exponential backoff with jitter, `Retry-After` honoured). Raw us-gaap tags map to the canonical metric dictionary in `xbrl_metrics.py`; the exact raw tag, unit, `decimals`, scale, period dates and accession are kept on the row. Values are absolute `Decimal`s converted once to the DOUBLE column.
2. **Fiscal calendar** comes from the company's `FiscalCalendar` applied to the period end, never from SEC's `fy`/`fp` (a FY2025 10-K labels its FY2024 comparative `fy=2025`). A period ending up to three days into a month belongs to the month that closed (52/53-week filers). An unregistered ticker gets the calendar its own 10-Ks imply; with none to infer, ingestion fails rather than assuming December.
3. **`DERIVED` metrics** (`derived_metrics.py`): YoY growth, sequential change, margins, ratios, computed with `Decimal` from STATED rows of one CIK on the same fiscal period, stored as `MetricFact` rows (`provenance_tag='DERIVED'`, `fact_origin='derived'`) with the arithmetic in `reported_label`. A zero denominator or missing operand produces no row.
4. **HTML is narrative** under `numbers="xbrl"`: prose chunks (already tagged by SEC item; tables are never chunked) and segment-table figures (a fact with a `HAS_SEGMENT`/`BROKEN_DOWN_BY` arc). Statement-table and inline-XBRL figures are not staged. If an issuer's facts cannot be fetched its numbers are a **gap**, reported in the run report; the HTML numbers are not used instead. `numbers="html"` stays the default until the benchmark has been run against a live server on an XBRL-first build.
5. **Links:** `REPORTS_METRIC` from the filing that reported the fact (accession, else form plus reporting period); `EXPLAINED_BY` (`method='xbrl-label-match'`) from a fact to MD&A and notes prose of the same CIK whose filing period ends when the fact's period ends.
6. **CIK stamped on every issuer-owned node** (`Filing`, `FiscalPeriod`, `MetricFact`, `NarrativeChunk`, `Section`, `Event`, `RiskFactor`, `CausalRelation`; `Company` already had it). `StageBuffer` refuses a row without a canonical 10-digit CIK, and refuses a key staged for two issuers (`CompanyIsolationError`).

## Consequences

- **Schema:** `cik` is appended to eight node tables and `fiscal_year`, `fiscal_period`, `accession_number` to `MetricFact` (appended, because COPY maps by position). An existing `.lbug` is rebuilt by `ensure_schema` (node drift); old rows have `cik = ''` until re-ingested. No rel table changed.
- **`Segment` is not stamped.** Its primary key is the bare member name, so one node serves every issuer that reports "Greater China". It is the one table where isolation rests on the arc (`MetricFact -> Segment`), not on a property. Fixing it means re-keying `Segment` by issuer: a separate decision.
- **Q4 is not derived.** SEC files no three-month Q4 fact, so Q1's sequential change has no row (and a Q4 YoY, none).
- **PDF is not parsed:** the PDF loader was removed in ADR-0007 and nothing here reintroduces it.
- Derived rows are linked to filings with `REPORTS_METRIC`, which says "this filing is where the operands come from"; the tag on the node is what says DERIVED.
