# ADR-0011: One fact structure, parented facts, linked prose, clean filings

- **Status:** Accepted (2026-12-05).
- **Amends:** ADR-0007 (period no longer in `canonical_name`), ADR-0008 (inline-XBRL naming, `REPORTS_METRIC` for every fact, `EXPLAINED_BY` for HTML-ingested facts).

## Decision

1. **Every `MetricFact` has a parent `Filing`.** Inline-XBRL facts get a `REPORTS_METRIC` arc (they had none: 12,408 orphans). A fact no filing can be named for is not staged and is counted in `BufferReport.facts_without_filing`. Benchmark B1 checks all origins. Inline-XBRL fact ids are now scoped to the filing (two issuers reporting EPS 4.87 shared one node), and a tagged value that is not a number (registrant name, nil) is not a `MetricFact`.
2. **Names and periods.** A table fact's `canonical_name` is the line item ("Net Sales"); the period lives in `period_code`, `period_end` and `fiscal_year` (the latter is how a year-only header such as `FY2025` is still recoverable). A consolidated `us-gaap` inline-XBRL fact whose tag a metric in `xbrl_metrics` claims is named by that metric's key (`revenue`), as the Company Facts API rows already were; dimensional facts and unclaimed tags keep their local tag name so a segment slice is never named `revenue`. `raw_tag` always keeps `us-gaap:Tag`.
3. **One period vocabulary** (`period_codes.py`): `3M 6M 9M FY instant other`, never blank. Bands are shared with `xbrl_companyfacts`.
4. **`EXPLAINED_BY` for every fact** (`explain.explained_by_filing_rows`): a fact links to MD&A and notes passages of its own filing (any item of an 8-K), only if the fact is for the filing's own period, by topic (`topic-match`: the metric's phrases) or by its own label (`label-match`). Comparative-period facts are not linked to this filing's prose.
5. **Filing hygiene.** Character references are decoded in chunks, headings and section paths. A chunk under 80 characters that is cover-page text (before the first item heading) or merely repeats an item heading is not indexed; short prose inside an item is kept. An 8-K's `period_end_date` is its event date (cover `dei` tag, else the "Date of Report" line), its `fiscal_period` is `EVENT` (the cover's `FY` is unconditional), its `fiscal_year` is the issuer's fiscal year containing the event, and `reporting_lag_in_days` is event to filing. A missing filing date is empty, not the fiscal year-end.

## Consequences

- **Rebuild required** (`python -m sandbox_engine --reset`). 8-K filing ids change (they hash `fiscal_year`/`fiscal_period`); all inline-XBRL fact ids change.
- Readers of the name suffix were moved to the columns: benchmarks (`period_key_of`), `fact_resolver`, `financial_summary`. Output of the resolver and summary on AAPL, MSFT and NVDA was diffed before and after the rebuild and is identical. Legacy-name graphs still read.
- Paths that enumerate `REPORTS_METRIC` skip `fact_origin = 'xbrl'` (canned reports, legacy retrieval, graph view, resolver) so inline-XBRL facts, which are in absolute units, do not mix with statement figures in millions.
- Chunk ids shift (dropped chunks renumber positions). Retrieval paths that break score ties by chunk id may order tied passages differently.
