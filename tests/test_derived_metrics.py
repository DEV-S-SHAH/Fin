"""DERIVED metrics: Decimal arithmetic over STATED facts on the company's own fiscal calendar."""

from __future__ import annotations

from decimal import Decimal

from ingestion.registry import FiscalCalendar
from sandbox_engine.derived_metrics import derive_metrics
from sandbox_engine.xbrl_companyfacts import normalize_company_facts
from tests.support.xbrl_fixture import REV, apple, entry, microsoft, payload

AAPL = FiscalCalendar(9, 30)


def derived(data=None, ticker="AAPL", calendar=AAPL):
    facts = normalize_company_facts(data or apple(), ticker=ticker, calendar=calendar)
    return {(r["canonical_name"], r["period_end"], r["period_code"]): r for r in derive_metrics(facts)}


def test_year_over_year_growth_is_exact_decimal_arithmetic():
    r = derived()[("revenue.yoy_growth", "2025-09-27", "FY")]
    # (416161000000 - 391035000000) / 391035000000 = 0.064255...
    assert r["value"] == Decimal("0.064255")
    assert (r["provenance_tag"], r["fact_origin"], r["unit"]) == ("DERIVED", "derived", "pure")
    assert "416161000000 − 391035000000" in r["reported_label"] and "391035000000" in r["reported_label"]


def test_growth_compares_the_same_fiscal_period_of_the_prior_year_not_the_prior_row():
    # FY2024 vs FY2023 uses fiscal years, even though SEC labels the FY2024 comparative fy=2025.
    got = derived()[("revenue.yoy_growth", "2024-09-28", "FY")]["value"]
    assert got == (Decimal(391035000000) / Decimal(383285000000) - 1).quantize(Decimal("0.000001"))


def test_a_quarter_grows_against_the_same_quarter_a_year_earlier():
    r = derived()[("revenue.yoy_growth", "2024-12-28", "3M")]
    assert r["value"] == (Decimal(124300000000) / Decimal(119575000000) - 1).quantize(Decimal("0.000001"))
    assert r["fiscal_period"] == "Q1" and r["fiscal_year"] == 2025


def test_sequential_change_runs_quarter_to_quarter_within_the_fiscal_year():
    r = derived()[("revenue.sequential_change", "2025-03-29", "3M")]
    assert r["value"] == Decimal(95359000000 - 124300000000)
    assert r["unit"] == "USD" and "Q2 FY2025 vs Q1 FY2025" in r["reported_label"]


def test_sequential_change_has_no_row_when_the_previous_quarter_was_never_reported():
    # Q1 FY2025 follows Q4 FY2024, which is never filed as a three-month flow.
    assert ("revenue.sequential_change", "2024-12-28", "3M") not in derived()


def test_margins_are_over_revenue_for_the_same_period():
    r = derived()[("gross_margin", "2024-09-28", "FY")]
    assert r["value"] == (Decimal(180683000000) / Decimal(391035000000)).quantize(Decimal("0.000001"))
    assert r["canonical_name"] == "gross_margin" and "gross_profit ÷ revenue" in r["reported_label"]


def test_balance_sheet_ratios_use_the_same_closing_date():
    r = derived()[("current_ratio", "2024-09-28", "instant")]
    assert r["value"] == (Decimal(152987000000) / Decimal(176392000000)).quantize(Decimal("0.000001"))


def test_a_zero_denominator_or_a_missing_operand_yields_no_row():
    data = payload(320193, {REV: {"USD": [entry(0, "2024-09-28", start="2023-10-01"),
                                          entry(5, "2025-09-27", start="2024-09-29")]},
                            "GrossProfit": {"USD": [entry(3, "2025-09-27", start="2024-09-29")]}})
    names = {k[0] for k in derived(data)}
    assert "revenue.yoy_growth" not in names      # prior year is 0
    assert "gross_margin" in names                # 3 / 5
    assert "net_margin" not in names              # no net income reported


def test_a_negative_base_is_computed_not_hidden():
    data = payload(320193, {REV: {"USD": [entry(-100, "2024-09-28", start="2023-10-01"),
                                          entry(50, "2025-09-27", start="2024-09-29")]}})
    assert derived(data)[("revenue.yoy_growth", "2025-09-27", "FY")]["value"] == Decimal("-1.5")


def test_no_float_rounding_leaks_into_the_inputs():
    # 0.1 + 0.2 style drift would show here; Decimal keeps the quotient exact.
    data = payload(320193, {REV: {"USD": [entry("0.3", "2024-09-28", start="2023-10-01", decimals=1),
                                          entry("0.9", "2025-09-27", start="2024-09-29", decimals=1)]}})
    assert derived(data)[("revenue.yoy_growth", "2025-09-27", "FY")]["value"] == Decimal("2")


def test_issuers_never_mix():
    facts = (normalize_company_facts(apple(), ticker="AAPL", calendar=AAPL)
             + normalize_company_facts(microsoft(), ticker="MSFT", calendar=FiscalCalendar(6, 30)))
    out = derive_metrics(facts)
    assert {r["cik"] for r in out} == {"0000320193", "0000789019"}
    for r in out:
        assert r["ticker"] == {"0000320193": "AAPL", "0000789019": "MSFT"}[r["cik"]]
    msft = [r for r in out if r["cik"] == "0000789019"]
    assert [r["canonical_name"] for r in msft] == ["revenue.yoy_growth"] and msft[0]["value"] == (
        Decimal(281724000000) / Decimal(245122000000) - 1).quantize(Decimal("0.000001"))


def test_derived_rows_are_stable_and_never_derive_from_derived():
    facts = normalize_company_facts(apple(), ticker="AAPL", calendar=AAPL)
    first = derive_metrics(facts)
    assert first == derive_metrics(list(reversed(facts)))
    assert derive_metrics(facts + first) == first
    assert len({r["id"] for r in first}) == len(first)
