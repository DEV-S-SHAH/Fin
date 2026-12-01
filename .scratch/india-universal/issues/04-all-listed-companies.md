# 04 — Cover every NSE/BSE-listed company (directory, resolver, FY overrides)

Status: ready-for-agent
Type: task
Prompt: 4
Blocked by: 01

Spec: `.scratch/india-universal/spec.md` · ADR: `docs/adr/0001-india-first-fingraph.md`

## What
Make any NSE- or BSE-listed company selectable (spec §4).

## Acceptance
1. **Company directory:**
   - Sources: NSE `EQUITY_L.csv` + NSE SME list + BSE scrip master. If the BSE scrip master still returns 403, document it and leave a seam (Q7).
   - Merge on ISIN, keeping exchange(s), NSE symbol, BSE code, industry and series.
   - Ranking: exact symbol/code > name prefix > fuzzy.
   - Atomic cache writes (already the pattern in `directory.py`).
2. **Resolver:** wire the MCA live fallback: symbol → ISIN → name → CIN. If the CIN is unresolved, bind on `ISIN:<isin>` with `cin_unresolved=True`. **Never guess a CIN.**
3. **Identity:** introduce `IndiaCompanyId` and the canonical key. `GraphWriter` stamps the canonical key.
4. **NIFTY 50:** remove `launch_scope=NIFTY_50` gating everywhere. Keep the list only as the offline fallback.
5. **FY overrides:** add a per-company `FiscalCalendar` override (default 31 Mar). The source of overrides is pending Q6. Start with a config table.
6. **SSRF:** every new host goes in `SSRF_ALLOWED_HOSTS` with a comment.

## Tests
- Mocked CSVs with duplicates, ISIN merges, SME symbols, BSE-only entries and unresolved CIN.
- Ranking order.
- `test_ssrf.py` and `tests/test_india_resolver.py`.

## Invariants
Company isolation and the never-guess-a-CIN rule.

## Comments
