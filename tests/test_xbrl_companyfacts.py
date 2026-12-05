"""Company Facts -> MetricFact rows: fiscal-year alignment, scale normalisation, idempotence, isolation."""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal

import pytest

from ingestion.registry import FiscalCalendar
from sandbox_engine import xbrl_companyfacts as cf
from tests.support.xbrl_fixture import REV, apple, entry, microsoft, payload

AAPL = FiscalCalendar(9, 30)
MSFT = FiscalCalendar(6, 30)
TSLA = FiscalCalendar(12, 31)


def rows_of(data, ticker, calendar):
    return cf.normalize_company_facts(data, ticker=ticker, calendar=calendar)


def find(rows, metric, period_end, code=None):
    got = [r for r in rows if r["canonical_name"] == metric and r["period_end"] == period_end
           and (code is None or r["period_code"] == code)]
    assert len(got) == 1, got
    return got[0]


# -- fiscal year-end alignment ------------------------------------------------

def test_a_comparative_column_keeps_its_own_fiscal_year_not_the_filings():
    """SEC labels FY2024 revenue fy=2025 when the FY2025 10-K reprints it."""
    r = find(rows_of(apple(), "AAPL", AAPL), "revenue", "2024-09-28", "FY")
    assert (r["fiscal_year"], r["fiscal_period"]) == (2024, "FY")


@pytest.mark.parametrize("calendar, end, expected", [
    (AAPL, "2025-09-27", (2025, 4)),   # 52-week year closing before Sep 30
    (AAPL, "2024-12-28", (2025, 1)),   # Apple's FY2025 starts in October 2024
    (AAPL, "2025-03-29", (2025, 2)),
    (AAPL, "2025-06-28", (2025, 3)),
    (MSFT, "2025-06-30", (2025, 4)),
    (MSFT, "2024-09-30", (2025, 1)),   # Microsoft's FY2025 starts in July 2024
    (MSFT, "2024-12-31", (2025, 2)),
    (TSLA, "2025-12-31", (2025, 4)),
    (TSLA, "2025-03-31", (2025, 1)),
    (TSLA, "2026-01-03", (2025, 4)),   # a 53-week year that closes just after New Year
    (AAPL, "2026-01-03", (2026, 1)),
])
def test_each_company_uses_its_own_year_end(calendar, end, expected):
    assert cf.fiscal_position(dt.date.fromisoformat(end), calendar) == expected


def test_the_same_calendar_quarter_is_a_different_fiscal_quarter_per_company():
    sep30 = dt.date(2024, 9, 30)
    assert cf.fiscal_position(sep30, AAPL) == (2024, 4)
    assert cf.fiscal_position(sep30, MSFT) == (2025, 1)
    assert cf.fiscal_position(sep30, TSLA) == (2024, 3)


def test_quarters_and_year_to_date_periods_are_labelled_by_the_filers_fiscal_calendar():
    rows = rows_of(apple(), "AAPL", AAPL)
    assert find(rows, "revenue", "2024-12-28")["fiscal_period"] == "Q1"
    q2 = find(rows, "revenue", "2025-03-29", "3M")
    h1 = find(rows, "revenue", "2025-03-29", "6M")
    assert (q2["fiscal_year"], q2["fiscal_period"], q2["period_cumulative"]) == (2025, "Q2", 0)
    assert (h1["fiscal_year"], h1["fiscal_period"], h1["period_cumulative"]) == (2025, "6M", 1)
    assert find(rows, "revenue", "2024-12-28")["period_cumulative"] == 1  # Q1 is also year to date


def test_balance_sheet_instants_take_the_quarter_they_close():
    r = find(rows_of(apple(), "AAPL", AAPL), "assets_current", "2024-09-28")
    assert (r["period_code"], r["period_start"], r["fiscal_year"], r["fiscal_period"]) == ("instant", "", 2024, "Q4")


def test_the_registry_calendar_is_used_when_none_is_passed():
    rows = cf.normalize_company_facts(microsoft(), ticker="msft")
    assert find(rows, "revenue", "2024-09-30")["fiscal_year"] == 2025


def test_an_unregistered_ticker_gets_the_calendar_its_own_10ks_imply():
    data = payload(1234567, {REV: {"USD": [
        entry(10, "2024-01-31", start="2023-02-01", fy=2023), entry(12, "2025-01-31", start="2024-02-01", fy=2024),
    ]}})
    cal = cf.resolve_calendar("ZZZZ", "0001234567", data)
    assert (cal.year_end_month, cal.year_end_day) == (1, 31)
    rows = cf.normalize_company_facts(data, ticker="ZZZZ")
    assert {r["fiscal_year"] for r in rows} == {2024, 2025}  # named by the year it ends in


def test_no_calendar_is_guessed_when_there_is_nothing_to_infer_it_from():
    with pytest.raises(ValueError, match="no fiscal calendar"):
        cf.resolve_calendar("ZZZZ", "0001234567", payload(1234567, {}))


# -- scale normalisation ------------------------------------------------------

def test_values_are_absolute_and_scale_records_the_filers_rounding():
    millions = find(rows_of(apple(), "AAPL", AAPL), "revenue", "2024-09-28", "FY")
    assert millions["value"] == Decimal("391035000000")
    assert (millions["scale"], millions["decimals"], millions["unit"]) == (6, -6, "USD")


@pytest.mark.parametrize("value, decimals, scale", [
    (391035000000, -6, 6), (391035000, -3, 3), (391035, 0, 0), (391035, None, 0), (391035, "INF", 0),
    (1234, -3, 0),            # not a multiple of 10**3: claiming thousands would invent precision
    (12000, -6, 3), (0, -6, 6),
])
def test_scale_comes_from_decimals_and_never_overstates_precision(value, decimals, scale):
    assert cf.scale_of(Decimal(value), decimals) == scale


def test_a_millions_filer_and_a_thousands_filer_agree_on_the_absolute_figure():
    assert cf.to_absolute("391035", 6) == cf.to_absolute("391035000", 3) == Decimal("391035000000")
    assert cf.to_absolute(Decimal("6.08"), 0) == Decimal("6.08")


def test_per_share_values_are_not_rounded_through_a_float():
    eps = find(rows_of(apple(), "AAPL", AAPL), "eps", "2024-09-28")
    assert eps["value"] == Decimal("6.08") and eps["unit"] == "USD/shares" and eps["scale"] == 0


def test_json_numbers_are_parsed_as_decimal_so_big_figures_survive():
    raw = json.dumps({"cik": 320193}).encode()
    seen = {}

    def get(url, timeout):
        seen["url"] = url
        return raw.replace(b"}", b', "x": 0.1}')

    out = cf.fetch_company_facts(320193, get=get)
    assert out["x"] == Decimal("0.1") and seen["url"].endswith("/companyfacts/CIK0000320193.json")


# -- provenance metadata ------------------------------------------------------

def test_the_exact_raw_tag_unit_scale_and_period_dates_are_kept():
    r = find(rows_of(apple(), "AAPL", AAPL), "revenue", "2025-09-27", "FY")
    assert r["raw_tag"] == f"us-gaap:{REV}"
    assert (r["period_start"], r["period_end"], r["period_days"]) == ("2024-09-29", "2025-09-27", 363)
    assert (r["accession_number"], r["provenance_tag"], r["fact_origin"]) == ("0000320193-25-000079", "STATED", "xbrl-api")


def test_only_canonical_tags_and_filed_forms_survive():
    data = apple()
    data["facts"]["us-gaap"]["GrossProfit"]["units"]["USD"].append(
        entry(1, "2025-06-30", start="2025-04-01", form="8-K", accn="x-1", filed="2025-07-01"))
    rows = rows_of(data, "AAPL", AAPL)
    assert not [r for r in rows if "SomeCustomTag" in r["raw_tag"]]
    assert {r["form_type"] for r in rows} == {"10-K", "10-Q"}
    assert {r["canonical_name"] for r in rows} >= {"revenue", "gross_profit", "assets_current", "eps"}


def test_an_odd_duration_is_dropped_rather_than_mislabelled():
    data = payload(320193, {REV: {"USD": [entry(5, "2025-03-29", start="2025-02-01")]}})
    assert rows_of(data, "AAPL", AAPL) == []


# -- idempotence --------------------------------------------------------------

def test_a_period_reported_in_two_filings_is_one_row_from_the_latest_filing():
    rows = rows_of(apple(), "AAPL", AAPL)
    r = find(rows, "revenue", "2024-09-28", "FY")
    assert r["accession_number"] == "0000320193-25-000079"
    assert len({row["id"] for row in rows}) == len(rows)


def test_a_restated_value_replaces_the_original():
    data = apple()
    data["facts"]["us-gaap"][REV]["units"]["USD"].append(
        entry(391999000000, "2024-09-28", start="2023-10-01", accn="0000320193-26-000001", filed="2026-01-15", fy=2026))
    r = find(rows_of(data, "AAPL", AAPL), "revenue", "2024-09-28", "FY")
    assert r["value"] == Decimal("391999000000")


def test_normalising_twice_gives_identical_rows_in_identical_order():
    assert rows_of(apple(), "AAPL", AAPL) == rows_of(apple(), "AAPL", AAPL)
    shuffled = apple()
    shuffled["facts"]["us-gaap"][REV]["units"]["USD"].reverse()
    assert [r["id"] for r in rows_of(shuffled, "AAPL", AAPL)] == [r["id"] for r in rows_of(apple(), "AAPL", AAPL)]


# -- company isolation --------------------------------------------------------

def test_every_row_is_stamped_with_the_canonical_cik():
    assert {r["cik"] for r in rows_of(apple(), "AAPL", AAPL)} == {"0000320193"}
    assert {r["cik"] for r in rows_of(microsoft(), "MSFT", MSFT)} == {"0000789019"}


def test_two_issuers_never_share_a_fact_id():
    a, m = rows_of(apple(), "AAPL", AAPL), rows_of(microsoft(), "MSFT", MSFT)
    assert not {r["id"] for r in a} & {r["id"] for r in m}


def test_a_payload_for_another_issuer_is_refused():
    with pytest.raises(cf.CompanyIsolationError):
        cf.fetch_company_facts(789019, get=lambda url, timeout: json.dumps({"cik": 320193}).encode())


def test_a_ticker_registered_under_another_cik_is_refused():
    with pytest.raises(cf.CompanyIsolationError):
        cf.normalize_company_facts(microsoft(), ticker="AAPL")


@pytest.mark.parametrize("bad", ["", "abc", "0", "12345678901", None])
def test_canonical_cik_rejects_non_ciks(bad):
    with pytest.raises(ValueError):
        cf.canonical_cik(bad)


def test_canonical_cik_pads_to_ten_digits():
    assert cf.canonical_cik(320193) == cf.canonical_cik("320193") == "0000320193"
