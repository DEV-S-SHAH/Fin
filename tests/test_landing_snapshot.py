"""The landing page's public snapshot: narrow, per-issuer, GAPs stay gaps."""
from ui.fingraph.landing_snapshot import HEADLINE_KEYS, MAX_YEARS, build_snapshot


def _summary(ticker):
    cell = lambda v: {"value": v, "provenance": "STATED", "source": {"filing_id": f"{ticker}-1", "filed": "2025-10-31"}}
    return {
        "ticker": ticker, "fiscal_year_end_month": 9, "currency": "USD", "years": [2025, 2024],
        "sections": [
            {"key": "income", "rows": [
                {"key": "revenue", "label": "Revenue", "unit": "amount", "cells": [cell(200.0), cell(100.0)]},
                {"key": "net_income", "label": "Net income", "unit": "amount", "cells": [cell(20.0), None]},
                {"key": "eps_diluted", "label": "EPS", "unit": "per_share", "cells": [cell(1.0), cell(1.0)]},
            ]},
            {"key": "ratios", "rows": [{"key": "gross_margin", "label": "Gross margin", "unit": "percent", "cells": [None, None]}]},
        ],
    }


def test_snapshot_is_narrow_and_per_issuer():
    seen = []
    def fake(kg, ticker):
        seen.append(ticker)
        return _summary(ticker)
    overview = [{"ticker": "AAA", "name": "A", "filings": 2, "forms": ["10-K"],
                 "periods": [{"form": "10-K", "fiscal_year": 2025, "period_end": "2025-09-27"}]},
                {"ticker": "BBB", "name": "B", "filings": 1, "forms": ["10-K"], "periods": []}]
    snap = build_snapshot(None, overview, {"nodes": 5, "edges": 4}, fake)
    assert seen == ["AAA", "BBB"]                      # one issuer at a time
    assert [i["ticker"] for i in snap["issuers"]] == ["AAA", "BBB"]
    for issuer in snap["issuers"]:
        assert set(issuer["series"]) == set(HEADLINE_KEYS)   # nothing beyond the headline lines
        assert len(issuer["series"]["revenue"]["points"]) <= MAX_YEARS
    assert snap["issuers"][0]["latest_10k"]["fiscal_year"] == 2025
    assert snap["graph"]["nodes"] == 5


def test_missing_values_stay_gaps():
    snap = build_snapshot(None, [{"ticker": "AAA", "name": "A"}], {}, lambda kg, t: _summary(t))
    ni = snap["issuers"][0]["series"]["net_income"]["points"]
    assert ni[1]["value"] is None and ni[1]["provenance"] == "GAP"


def test_one_failing_issuer_does_not_hide_others():
    def flaky(kg, t):
        if t == "AAA":
            raise RuntimeError("boom")
        return _summary(t)
    snap = build_snapshot(None, [{"ticker": "AAA", "name": "A"}, {"ticker": "BBB", "name": "B"}], {}, flaky)
    assert snap["issuers"][0]["series"] == {} and snap["issuers"][1]["series"]["revenue"]
