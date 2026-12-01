# 06 — Price history and technical indicators

Status: needs-info
Type: task
Prompt: 6
Blocked by: 04, 15

Spec: `.scratch/india-universal/spec.md` · ADR: `docs/adr/0001-india-first-fingraph.md`

## What
Add a Yahoo Finance market-data source (`SYMBOL.NS`, fallback `.BO`) providing 2 years of daily OHLCV, cached through the company cache (issue 15).

## Acceptance
- Prices are EXTERNAL.
- Locally computed indicators are DERIVED with inputs recorded: SMA50/200, EMA10, RSI14, MACD, Bollinger, ATR, 52-week high/low, drawdown, beta vs `^NSEI`.
- `PriceSeries` / `Indicator` nodes are linked to Company and stamped with the canonical key.
- Price chart + indicator panel on the India company page, reusing `vendor/chart.min.js`.
- Timeouts and backoff with jitter.

## Blocked on
- **Q9:** yfinance bypasses the guarded fetcher.
- **Q4:** grading of DERIVED-over-EXTERNAL.

## Tests
- Mocked yfinance; no network.
- Indicator values against hand-computed fixtures.
- `.BO` fallback.
- Isolation: a `^NSEI` series never becomes company evidence except as a beta input.

## Comments
