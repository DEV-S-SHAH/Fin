"""XBRL-first numbers: the SEC Company Facts API as the source of ``MetricFact`` rows.

A filing's numbers are tagged by the filer and published by SEC at
``data.sec.gov/api/xbrl/companyfacts``. Reading them there is exact where
scraping a statement table is not, so this module turns one company's payload
into canonical ``MetricFact`` rows and leaves the HTML parser to prose.

* **Canonical metrics.** A raw us-gaap tag maps to a metric key through the
  dictionary in :mod:`sandbox_engine.xbrl_metrics`. The row keeps the exact raw
  tag, unit, scale, decimals and period dates, plus the accession that reported
  it, so the figure is checkable against SEC.
* **Fiscal calendar.** The fiscal year and quarter come from the company's own
  :class:`~ingestion.registry.FiscalCalendar` applied to the period end, never
  from SEC's ``fy``/``fp``: those describe the *filing* (a FY2025 10-K also
  reports FY2024 and FY2023 comparatives under ``fy=2025``).
* **Scale.** Values are absolute (SEC publishes ``391035000000``, not ``391,035``).
  ``scale`` is the power of ten the filer rounded to, read from ``decimals``.
* **Company isolation.** The payload's own CIK must equal the CIK asked for, and
  every row is stamped with it.
* **Idempotency.** A row's id hashes ``(cik, tag, unit, start, end)``. A period
  reported again (every comparative column) collapses to the latest filing, so
  re-ingesting yields the same ids and the loader inserts nothing new.

Pure functions plus an injectable fetcher: no test touches the network.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from collections import Counter
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from .parser import stable_id
from .xbrl_metrics import METRICS

__all__ = [
    "COMPANY_FACTS_URL",
    "CompanyIsolationError",
    "FACT_ORIGIN",
    "TAG_TO_METRIC",
    "calendar_from_fiscal_year_end",
    "canonical_cik",
    "fetch_company_facts",
    "fiscal_position",
    "normalize_company_facts",
    "resolve_calendar",
    "scale_of",
    "to_absolute",
]

log = logging.getLogger("sandbox_engine.xbrl_companyfacts")

COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
#: ``MetricFact.fact_origin`` of a row read from the Company Facts API.
FACT_ORIGIN = "xbrl-api"
#: Forms whose facts are kept (US filers: 10-K, 10-Q and their amendments).
_FORMS = frozenset({"10-K", "10-K/A", "10-Q", "10-Q/A"})

#: Raw us-gaap tag -> canonical metric key. One tag belongs to one metric.
TAG_TO_METRIC: dict[str, str] = {tag: m.key for m in METRICS.values() for tag in m.tags}

_CASH_FLOW = frozenset({"ocf", "capex", "buybacks", "dividends", "sbc", "depreciation"})


class CompanyIsolationError(ValueError):
    """A payload, row or registry entry names a different issuer than the one being ingested."""


def canonical_cik(value: Any) -> str:
    """Ten-digit zero-padded CIK, or ``ValueError``."""
    text = str(value).strip()
    if not text.isdigit() or int(text) == 0 or len(text) > 10:
        raise ValueError(f"not a CIK: {value!r}")
    return text.zfill(10)


# ---------------------------------------------------------------------------
# Fetch
# ---------------------------------------------------------------------------

def fetch_company_facts(
    cik: Any, *, get: Callable[[str, float], bytes] | None = None, timeout: float = 60.0
) -> dict[str, Any]:
    """The Company Facts payload for *cik*.

    Goes through :func:`sandbox_engine.sec_http.sec_get_with_backoff`: SSRF
    allow-list, a compliant User-Agent and exponential backoff with jitter.
    Numbers are parsed as ``Decimal`` so a 12-digit figure never passes through
    a float. Raises :class:`CompanyIsolationError` when the document is for a
    different CIK than the one requested.
    """
    from . import sec_http

    wanted = canonical_cik(cik)
    fetch = get or sec_http.sec_get_with_backoff
    payload = json.loads(fetch(COMPANY_FACTS_URL.format(cik=wanted), timeout), parse_float=Decimal)
    if not isinstance(payload, dict) or canonical_cik(payload.get("cik", "")) != wanted:
        raise CompanyIsolationError(
            f"Company Facts for CIK {wanted} came back for {payload.get('cik') if isinstance(payload, dict) else '?'}"
        )
    return payload


# ---------------------------------------------------------------------------
# Fiscal calendar
# ---------------------------------------------------------------------------

def calendar_from_fiscal_year_end(fiscal_year_end: str) -> Any:
    """``FiscalCalendar`` for SEC's ``fiscalYearEnd`` ("MMDD", as in the submissions document).

    52/53-week filers close on the weekend nearest a month end, while SEC lists one
    day of it (``1228``, ``0103``). A day in the last week snaps to the month's last
    day, and a day in the first three to the previous month's, so a year that closed
    a few days either side of the listed date still lands in its own fiscal year.
    """
    import calendar as _cal

    from ingestion.registry import FiscalCalendar

    text = str(fiscal_year_end or "").strip()
    if len(text) != 4 or not text.isdigit() or not 1 <= int(text[:2]) <= 12 or int(text[2:]) < 1:
        raise ValueError(f"not a fiscalYearEnd (MMDD): {fiscal_year_end!r}")
    month, day = int(text[:2]), int(text[2:])
    last = _cal.monthrange(2024, month)[1]            # a leap year: Feb is 29
    if day > last:
        raise ValueError(f"not a fiscalYearEnd (MMDD): {fiscal_year_end!r}")
    if day <= 3:
        month, day = (month - 2) % 12 + 1, _cal.monthrange(2024, (month - 2) % 12 + 1)[1]
    elif day >= 25:
        day = last
    return FiscalCalendar(year_end_month=month, year_end_day=day)


def resolve_calendar(ticker: str, cik: str, payload: dict[str, Any], fiscal_year_end: str | None = None) -> Any:
    """The company's ``FiscalCalendar``: registry first, then SEC's ``fiscalYearEnd``, else its own 10-K period ends.

    A ticker in the registry must carry the same CIK (isolation). An unknown
    ticker gets the calendar its own annual reports imply -- the most common
    ``(month, day)`` of its full-year period ends -- never a default December.
    """
    from ingestion.registry import FiscalCalendar, get_registry

    known = get_registry().get(ticker)
    if known is not None:
        if known.cik != cik:
            raise CompanyIsolationError(f"{ticker} is registered under CIK {known.cik}, not {cik}")
        return known.fiscal_calendar
    if fiscal_year_end:
        return calendar_from_fiscal_year_end(fiscal_year_end)
    ends: Counter[tuple[int, int]] = Counter()
    for node in (payload.get("facts", {}).get("us-gaap", {})).values():
        for entries in node.get("units", {}).values():
            for e in entries:
                if e.get("form") == "10-K" and e.get("fp") == "FY" and e.get("start") and e.get("end"):
                    end = dt.date.fromisoformat(e["end"])
                    if 350 <= (end - dt.date.fromisoformat(e["start"])).days <= 380:
                        ends[(end.month, end.day)] += 1
    if not ends:
        raise ValueError(f"no fiscal calendar for {ticker}: not registered and no annual period in its facts")
    month, day = ends.most_common(1)[0][0]
    return FiscalCalendar(year_end_month=month, year_end_day=day)


def fiscal_position(end: dt.date, calendar: Any) -> tuple[int, int]:
    """``(fiscal_year, fiscal_quarter)`` of a period ending *end*.

    52/53-week filers close on the weekend nearest month end, so a period can
    end up to three days into the next month (a Dec-31 filer's 52-week year ending
    2026-01-03). Those belong to the month that just closed.
    """
    effective = end if end.day > 3 else end.replace(day=1) - dt.timedelta(days=1)
    return calendar.fiscal_year_for_date(effective), calendar.fiscal_quarter_for_date(effective)


# ---------------------------------------------------------------------------
# Scale
# ---------------------------------------------------------------------------

def to_absolute(value: Any, scale: int = 0) -> Decimal:
    """*value* as filed times ``10**scale``: ``391,035`` in millions is ``391035000000``."""
    return Decimal(str(value)).scaleb(int(scale))


def scale_of(value: Decimal, decimals: Any) -> int:
    """The power of ten the filer rounded *value* to, from its ``decimals``.

    ``decimals=-6`` is millions, ``-3`` thousands, ``0`` or positive whole
    units. A figure that is not a multiple of what its ``decimals`` claims
    (``1234`` with ``-3``) gets the largest scale it does satisfy, so the
    column never asserts a precision the number lacks.
    """
    try:
        scale = max(0, -int(decimals))
    except (TypeError, ValueError):  # missing or "INF"
        return 0
    while scale and value % (Decimal(10) ** scale) != 0:
        scale -= 1
    return scale


# ---------------------------------------------------------------------------
# Payload -> MetricFact rows
# ---------------------------------------------------------------------------

def _decimals(raw: Any) -> int | None:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _period_code(days: int) -> str:
    for code, low, high in (("FY", 340, 380), ("3M", 80, 100), ("6M", 170, 195), ("9M", 260, 285)):
        if low <= days <= high:
            return code
    return ""


def _statement(key: str, instant: bool) -> str:
    return "cash_flow" if key in _CASH_FLOW else "balance_sheet" if instant else "income_statement"


def normalize_company_facts(
    payload: dict[str, Any], *, ticker: str, calendar: Any | None = None, expected_cik: Any | None = None,
    fiscal_year_end: str | None = None,
) -> list[dict[str, Any]]:
    """Canonical ``MetricFact`` rows for one company's Company Facts payload.

    Only tags in the canonical dictionary and only 10-K/10-Q facts are kept.
    A duration that is not a recognisable quarter, half, nine months or year is
    dropped rather than labelled. Rows are sorted, so the output is the same on
    every run. When *expected_cik* is given the payload must be that issuer's, whoever
    fetched it (:class:`CompanyIsolationError` otherwise).
    """
    cik = canonical_cik(payload.get("cik", ""))
    if expected_cik is not None and canonical_cik(expected_cik) != cik:
        raise CompanyIsolationError(f"facts for CIK {cik} offered for {ticker.upper()} (CIK {canonical_cik(expected_cik)})")
    ticker = ticker.upper()
    calendar = calendar or resolve_calendar(ticker, cik, payload, fiscal_year_end)

    best: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for tag, node in (payload.get("facts", {}).get("us-gaap", {})).items():
        key = TAG_TO_METRIC.get(tag)
        if key is None:
            continue
        for unit, entries in (node.get("units") or {}).items():
            for e in entries:
                if e.get("form") not in _FORMS or e.get("val") is None or not e.get("end") or not e.get("accn"):
                    continue
                ident = (tag, unit, e.get("start") or "", e["end"])
                held = best.get(ident)
                if held is None or (e["filed"], e["accn"]) > (held["filed"], held["accn"]):
                    best[ident] = {**e, "_key": key}

    rows: list[dict[str, Any]] = []
    for (tag, unit, start, end), e in sorted(best.items()):
        try:
            value = Decimal(str(e["val"]))
            end_date = dt.date.fromisoformat(end)
            days = (end_date - dt.date.fromisoformat(start)).days if start else 0
        except (InvalidOperation, ValueError):
            log.warning("skipping malformed %s fact ending %s for CIK %s", tag, end, cik)
            continue
        code = _period_code(days) if start else "instant"
        if not code:
            continue
        fiscal_year, quarter = fiscal_position(end_date, calendar)
        rows.append({
            "id": stable_id("xbrlfact", cik, tag, unit, start, end),
            "cik": cik, "ticker": ticker,
            "canonical_name": e["_key"],
            "statement_category": _statement(e["_key"], not start),
            "raw_tag": f"us-gaap:{tag}",
            "value": value, "unit": unit,
            "scale": scale_of(value, e.get("decimals")), "decimals": _decimals(e.get("decimals")),
            "period_code": code, "period_start": start, "period_end": end, "period_days": days,
            # Year to date: a year, six or nine months, or a first quarter (which is itself the YTD).
            "period_cumulative": 1 if code in ("FY", "6M", "9M") or (code == "3M" and quarter == 1) else 0,
            "reported_label": "", "form_type": e["form"], "context_ref": "",
            "fact_origin": FACT_ORIGIN, "provenance_tag": "STATED",
            "fiscal_year": fiscal_year,
            "fiscal_period": "FY" if code == "FY" else f"Q{quarter}" if code in ("3M", "instant") else code,
            "accession_number": e["accn"], "filed": e["filed"],
        })
    return rows
