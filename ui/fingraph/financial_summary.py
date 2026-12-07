"""One company's annual financial summary, read straight from its 10-K metrics.

The Studio's Reports drawer shows this instead of the old canned Cypher dumps:
those listed every raw metric row across every company (hundreds of rows, the
same figure repeated under several period labels, no units), and two of them
matched nothing in the live schema at all.

What this builds, deterministically and with no model:

* one issuer only (``ticker`` is required -- no cross-company rows);
* a handful of key line items per statement, by fiscal year, newest first;
* every value is ``STATED`` and carries the 10-K it came from; when several
  10-Ks state different values for the same line and year, the most recently
  filed one is shown and the others are listed as a conflict;
* margins and free cash flow are ``DERIVED``, with the arithmetic spelled out;
* a line the graph does not hold is ``GAP`` -- shown as missing, never filled.

The period is in the metric's ``period_code``/``period_end``/``fiscal_year``
and is rebuilt here as the label this module ranks (``FY2024``,
``FY-2024-09-28``, ``2025-09-27``, and quarter forms like ``3M-2025-12-27``);
older graphs carried it in the name (``Net Sales (FY2024)``) and still read.
Only annual labels are used; a dated label is mapped to
the fiscal year whose year end is nearest that date, using the company's own
fiscal year-end month, so 52/53-week years (Apple, NVIDIA) land correctly.

The same figure is often stored under several labels, and they are not equally
reliable: on balance-sheet lines the ``FY-<date>`` label holds the cash-flow
statement's *beginning*-of-year balance (MSFT cash "FY-2025-06-30" = the
June 2024 balance) -- consistently, in every 10-K -- so it is not used for
balance-sheet items at all; the plain ``<date>`` label matches the printed
column. Flow items (income, cash flow) prefer the explicit annual
``FY-<date>`` label, and ``FY<year>`` ranks below the best label either way.

Choosing among different values for one line and year, in order:
  1. the value the most distinct 10-Ks state (each 10-K reprints prior years,
     so a mis-parsed row in one filing -- TSLA's 2022 10-K stores net income
     as 31 -- is outvoted by the later filings that restate 12,587);
  2. then the more reliable label for that statement, as above;
  3. then the most recently filed 10-K (it carries any restatement).
The losing values are returned as conflicts, so the UI can flag them. A year
after the filing's own fiscal year, or more than six before it, is a parsing
artefact (``FY2066``) and is dropped.

Long-term debt is deliberately absent: the stored values are not the
balance-sheet total for any of the loaded issuers.
"""

from __future__ import annotations

import calendar
import datetime as dt
import re
from dataclasses import dataclass
from typing import Any, Iterable

__all__ = ["LINE_ITEMS", "fiscal_year_of_label", "summarize", "build_summary"]


@dataclass(frozen=True)
class LineItem:
    key: str
    label: str
    statement: str            # income | balance | cash_flow
    names: tuple[str, ...]    # canonical metric names, first match wins
    unit: str = "amount"      # amount | per_share


LINE_ITEMS: tuple[LineItem, ...] = (
    LineItem("revenue", "Revenue", "income", ("Net Sales",)),
    LineItem("gross_profit", "Gross profit", "income",
             ("Gross Margin", "Total gross margin", "Total gross profit")),
    LineItem("operating_income", "Operating income", "income", ("Operating Income",)),
    LineItem("net_income", "Net income", "income", ("Net Income",)),
    LineItem("eps_diluted", "Diluted EPS", "income",
             ("Diluted earnings per share",), unit="per_share"),
    LineItem("cash", "Cash and cash equivalents", "balance", ("Cash and Cash Equivalents",)),
    LineItem("total_assets", "Total assets", "balance", ("Total Assets",)),
    LineItem("total_liabilities", "Total liabilities", "balance", ("Total Liabilities",)),
    LineItem("equity", "Shareholders' equity", "balance",
             ("Total shareholders’ equity", "Total stockholders’ equity",
              "Total shareholders' equity", "Total stockholders' equity",
              "Stockholders’ equity")),
    LineItem("operating_cash_flow", "Operating cash flow", "cash_flow", ("Operating Cash Flow",)),
    LineItem("capex", "Capital expenditures", "cash_flow", ("Capital Expenditures",)),
)

#: Derived rows: (key, label, formula text, numerator key, denominator key).
_MARGINS = (
    ("gross_margin", "Gross margin", "Gross profit ÷ Revenue", "gross_profit", "revenue"),
    ("operating_margin", "Operating margin", "Operating income ÷ Revenue", "operating_income", "revenue"),
    ("net_margin", "Net margin", "Net income ÷ Revenue", "net_income", "revenue"),
)

_NAME_TO_ITEM = {name: item for item in LINE_ITEMS for name in item.names}
_SUFFIX = re.compile(r"^(?P<base>.*?)\s*\((?P<period>[^()]*)\)$")
_FY = re.compile(r"^FY(\d{4})$")
_DATED = re.compile(r"^(?:FY-)?(\d{4})-(\d{2})-(\d{2})$")

_QUERY = """
MATCH (c:Company {ticker: $ticker})-[:SUBMITTED]->(f:Filing)-[r:REPORTS_METRIC]->(m:MetricFact)
WHERE f.form_type = '10-K' AND m.fact_origin = 'table'
  AND m.statement_category IN ['income_statement', 'balance_sheet', 'cash_flow']
RETURN m.canonical_name AS name, r.value AS value, r.currency AS currency,
       f.id AS filing_id, f.fiscal_year AS filing_fy, f.filing_date AS filed,
       m.period_code AS code, m.period_end AS period_end, m.period_days AS days,
       m.fiscal_year AS fiscal_year
"""


def period_label(code: Any, end: Any, days: Any, fiscal_year: Any) -> str:
    """The period of a fact as a label this module reads: ``FY2025``, ``FY-2025-09-27``,
    ``2025-09-27`` or a quarter form (``3M-2025-12-27``), from the structured period columns.

    The period is not in the metric's name any more, so the label is rebuilt:
    a year header that printed no date is ``FY<year>``; an annual column with a
    banner is ``FY-<end>``; a point in time, and an annual column that carried no
    banner (zero days), is the bare date. ``""`` for a period this summary does
    not use.
    """
    stamp = end.isoformat() if isinstance(end, (dt.date, dt.datetime)) else str(end or "")
    stamp = "" if stamp.startswith("0001-01-01") else stamp[:10]
    code = str(code or "")
    if code in ("3M", "6M", "9M"):
        return f"{code}-{stamp}" if stamp else ""
    if code == "FY":
        if not stamp:
            return f"FY{int(fiscal_year)}" if isinstance(fiscal_year, int) and fiscal_year > 0 else ""
        return f"FY-{stamp}" if days else stamp
    return stamp if code == "instant" else ""


def _year_end(year: int, month: int) -> dt.date:
    return dt.date(year, month, calendar.monthrange(year, month)[1])


#: Label preference per statement: higher wins among same-day sources.
_LABEL_RANK = {
    "balance": {"date": 3, "fy": 2},   # no "fy_date": see the module docstring
    "income": {"fy_date": 3, "fy": 2, "date": 1},
    "cash_flow": {"fy_date": 3, "fy": 2, "date": 1},
}


def _label_kind(period: str) -> str:
    period = (period or "").strip()
    if _FY.match(period):
        return "fy"
    return "fy_date" if period.startswith("FY-") else "date"


def fiscal_year_of_label(period: str, fye_month: int | None) -> int | None:
    """The fiscal year an *annual* period label names, or ``None``.

    ``FY2024`` names it outright. A date (``2025-09-27`` or ``FY-2025-09-27``)
    is the period's end: it belongs to the fiscal year whose nominal year end
    (last day of ``fye_month``) is nearest, and must fall within three weeks of
    it -- anything else is a quarter or an odd column, not a fiscal year.
    Quarter labels (``3M-…``, ``6M-…``, ``9M-…``) return ``None``.
    """
    period = (period or "").strip()
    match = _FY.match(period)
    if match:
        return int(match.group(1))
    match = _DATED.match(period)
    if not match or not fye_month or not 1 <= fye_month <= 12:
        return None
    try:
        end = dt.date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None
    best = min((end.year - 1, end.year, end.year + 1),
               key=lambda y: abs((_year_end(y, fye_month) - end).days))
    if abs((_year_end(best, fye_month) - end).days) > 21:
        return None
    return best


def _iso(value: Any) -> str:
    return value.isoformat() if isinstance(value, (dt.date, dt.datetime)) else str(value or "")


def summarize(rows: Iterable[dict], fye_month: int | None, years: int = 4) -> dict:
    """Pure core of :func:`build_summary`: metric rows → summary payload.

    Each row: ``name``, ``value``, ``currency``, ``filing_id``, ``filing_fy``,
    ``filed`` (the filing date).
    """
    # (item key, fiscal year) -> {value: newest source for that value}
    found: dict[tuple[str, int], dict[float, dict]] = {}
    currencies: set[str] = set()
    for row in rows:
        base = str(row.get("name") or "")
        if "code" in row:
            period = period_label(row.get("code"), row.get("period_end"), row.get("days"), row.get("fiscal_year"))
        else:
            # A row from a graph built before the period moved out of the name.
            match = _SUFFIX.match(base)
            if not match:
                continue
            base, period = match.group("base"), match.group("period")
        if not period:
            continue
        item = _NAME_TO_ITEM.get(base)
        value = row.get("value")
        if item is None or not isinstance(value, (int, float)):
            continue
        fy = fiscal_year_of_label(period, fye_month)
        if fy is None:
            continue
        filing_fy = row.get("filing_fy")
        if isinstance(filing_fy, int) and not filing_fy - 6 <= fy <= filing_fy:
            continue
        if row.get("currency"):
            currencies.add(str(row["currency"]))
        source = {"filing_id": row.get("filing_id"), "form": "10-K",
                  "fiscal_year": row.get("filing_fy"), "filed": _iso(row.get("filed"))}
        label_rank = _LABEL_RANK[item.statement].get(_label_kind(period))
        if label_rank is None:
            continue
        by_value = found.setdefault((item.key, fy), {})
        entry = by_value.setdefault(float(value), {"filings": set(), "label": 0, "source": source})
        entry["filings"].add(source["filing_id"])
        entry["label"] = max(entry["label"], label_rank)
        if source["filed"] > entry["source"]["filed"]:
            entry["source"] = source

    all_years = sorted({fy for _, fy in found}, reverse=True)[:max(1, years)]

    def cell(key: str, fy: int) -> dict:
        by_value = found.get((key, fy))
        if not by_value:
            return {"provenance": "GAP"}
        # Most 10-Ks agreeing, then the most reliable label, then the newest
        # filing (see the module docstring for why each tie-break exists).
        ranked = sorted(
            by_value.items(),
            key=lambda kv: (len(kv[1]["filings"]), kv[1]["label"], kv[1]["source"]["filed"]),
            reverse=True,
        )
        value, best = ranked[0]
        out = {"value": value, "provenance": "STATED", "source": best["source"],
               "filings": len(best["filings"])}
        if len(ranked) > 1:
            out["conflicts"] = [{"value": v, "source": e["source"], "filings": len(e["filings"])}
                                for v, e in ranked[1:]]
        return out

    sections: dict[str, list] = {"income": [], "balance": [], "cash_flow": [], "ratios": []}
    cells: dict[str, dict[int, dict]] = {}
    for item in LINE_ITEMS:
        cells[item.key] = {fy: cell(item.key, fy) for fy in all_years}
        sections[item.statement].append({
            "key": item.key, "label": item.label, "unit": item.unit,
            "cells": [cells[item.key][fy] for fy in all_years],
        })

    def stated(key: str, fy: int) -> float | None:
        c = cells[key][fy]
        return c.get("value") if c.get("provenance") == "STATED" else None

    # Free cash flow: capex is printed negative by some filers and positive by
    # others, so the outflow is its absolute value either way.
    fcf = []
    for fy in all_years:
        ocf, capex = stated("operating_cash_flow", fy), stated("capex", fy)
        if ocf is None or capex is None:
            fcf.append({"provenance": "GAP"})
        else:
            fcf.append({"value": ocf - abs(capex), "provenance": "DERIVED",
                        "formula": f"{ocf:,.0f} − {abs(capex):,.0f}"})
    sections["cash_flow"].append({
        "key": "free_cash_flow", "label": "Free cash flow", "unit": "amount",
        "formula": "Operating cash flow − Capital expenditures", "cells": fcf,
    })

    for key, label, formula, num, den in _MARGINS:
        row_cells = []
        for fy in all_years:
            n, d = stated(num, fy), stated(den, fy)
            if n is None or not d:
                row_cells.append({"provenance": "GAP"})
            else:
                row_cells.append({"value": n / d * 100, "provenance": "DERIVED",
                                  "formula": f"{n:,.0f} ÷ {d:,.0f}"})
        sections["ratios"].append({"key": key, "label": label, "unit": "percent",
                                   "formula": formula, "cells": row_cells})

    sources: dict[str, dict] = {}
    for by_value in found.values():
        for entry in by_value.values():
            sources.setdefault(entry["source"]["filing_id"], entry["source"])

    return {
        "years": all_years,
        "currency": sorted(currencies)[0] if len(currencies) == 1 else None,
        "sections": [
            {"key": "income", "title": "Income statement", "rows": sections["income"]},
            {"key": "balance", "title": "Balance sheet", "rows": sections["balance"]},
            {"key": "cash_flow", "title": "Cash flow", "rows": sections["cash_flow"]},
            {"key": "ratios", "title": "Margins", "rows": sections["ratios"]},
        ],
        "sources": sorted(sources.values(), key=lambda s: s["filed"], reverse=True),
    }


def build_summary(kg: Any, ticker: str, years: int = 4) -> dict | None:
    """The summary for *ticker*, or ``None`` when the graph has no such company."""
    company = kg.execute(
        "MATCH (c:Company {ticker: $ticker}) RETURN c.name, c.fiscal_year_end_month",
        {"ticker": ticker},
    )
    if not company:
        return None
    name, fye_month = company[0][0], company[0][1]
    raw = kg.execute(_QUERY, {"ticker": ticker})
    keys = ("name", "value", "currency", "filing_id", "filing_fy", "filed",
            "code", "period_end", "days", "fiscal_year")
    rows = [dict(zip(keys, r)) if not isinstance(r, dict) else r for r in raw]
    out = summarize(rows, int(fye_month) if fye_month else None, years)
    out.update({"ticker": ticker, "company": name, "fiscal_year_end_month": fye_month})
    return out
