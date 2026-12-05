"""``DERIVED`` metrics: arithmetic over two STATED facts, shown, never guessed.

Year-over-year growth, sequential change, margins and ratios are computed here
from the ``MetricFact`` rows of :mod:`sandbox_engine.xbrl_companyfacts` with
``decimal.Decimal`` (no float touches an input), and returned as rows of the
same shape: ``provenance_tag='DERIVED'``, ``fact_origin='derived'``, and the
arithmetic itself in ``reported_label`` so a reader can redo it. Provenance is
assigned here, by code (AGENTS.md section 2).

Rules that keep a derived figure honest:

* Both operands are from one issuer (one CIK) and one unit.
* Periods are matched by **fiscal** position on the company's own calendar
  (FY2025 against FY2024), and only when the durations agree.
* A zero denominator, or an operand that is missing, yields no row. A gap is
  represented by absence, not by 0 or infinity.
* The stored ``value`` is the exact Decimal quotient rounded to ``PLACES``
  decimal places, then converted once to the DOUBLE column.
"""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Any, Iterable

from .parser import stable_id

__all__ = ["DERIVED_ORIGIN", "PLACES", "RATIOS", "derive_metrics"]

DERIVED_ORIGIN = "derived"
#: Decimal places kept on a derived ratio or growth rate.
PLACES = 6

#: ``name -> (numerator metric, denominator metric)``. Margins are over revenue;
#: ratios are between two balance-sheet instants.
RATIOS: dict[str, tuple[str, str]] = {
    "gross_margin": ("gross_profit", "revenue"),
    "operating_margin": ("operating_income", "revenue"),
    "net_margin": ("net_income", "revenue"),
    "current_ratio": ("assets_current", "liabilities_current"),
    "debt_to_equity": ("long_term_debt", "equity"),
}

_QUANT = Decimal(1).scaleb(-PLACES)


def _num(row: dict[str, Any]) -> Decimal:
    return Decimal(str(row["value"]))


def _fmt(x: Decimal) -> str:
    return format(x.normalize(), "f")


def _row(base: dict[str, Any], name: str, value: Decimal, unit: str, label: str, *,
         period: dict[str, Any], ident: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "id": stable_id("derived", base["cik"], name, *ident),
        "cik": base["cik"], "ticker": base["ticker"],
        "canonical_name": name, "statement_category": "derived",
        "raw_tag": "", "value": value.quantize(_QUANT, rounding=ROUND_HALF_EVEN), "unit": unit,
        "scale": 0, "decimals": PLACES,
        "period_code": period["period_code"], "period_start": period["period_start"],
        "period_end": period["period_end"], "period_days": period["period_days"],
        "period_cumulative": period["period_cumulative"],
        "reported_label": label, "form_type": period["form_type"], "context_ref": "",
        "fact_origin": DERIVED_ORIGIN, "provenance_tag": "DERIVED",
        "fiscal_year": period["fiscal_year"], "fiscal_period": period["fiscal_period"],
        "accession_number": period["accession_number"],
    }


def derive_metrics(facts: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Derived rows for *facts* (STATED rows of one or more issuers), sorted by id.

    Issuers never mix: every pairing is made inside one CIK.
    """
    by_cik: dict[str, list[dict[str, Any]]] = {}
    for f in facts:
        if f.get("provenance_tag") == "STATED" and f.get("fact_origin") == "xbrl-api":
            by_cik.setdefault(f["cik"], []).append(f)
    out: list[dict[str, Any]] = []
    with localcontext() as ctx:
        ctx.prec = 40
        for cik_facts in by_cik.values():
            out += _growth(cik_facts) + _ratios(cik_facts)
    return sorted(out, key=lambda r: r["id"])


def _index(facts: list[dict[str, Any]]) -> dict[tuple[str, str, str, int, str], dict[str, Any]]:
    """``(metric, unit, period_code, fiscal_year, fiscal_period) -> fact``."""
    return {(f["canonical_name"], f["unit"], f["period_code"], f["fiscal_year"], f["fiscal_period"]): f
            for f in facts}


def _growth(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """YoY (same fiscal period, prior year) and sequential (previous quarter) change."""
    idx = _index(facts)
    rows: list[dict[str, Any]] = []
    for (metric, unit, code, fy, fp), cur in sorted(idx.items()):
        prior_year = idx.get((metric, unit, code, fy - 1, fp))
        if prior_year is not None and _num(prior_year) != 0:
            a, b = _num(cur), _num(prior_year)
            rows.append(_row(cur, f"{metric}.yoy_growth", (a - b) / b, "pure",
                             f"({_fmt(a)} − {_fmt(b)}) ÷ {_fmt(b)}  [{metric} {fp} FY{fy} vs FY{fy - 1}]",
                             period=cur, ident=(code, fy, fp)))
        if code in ("3M", "instant") and fp.startswith("Q"):
            q = int(fp[1])
            pfy, pfp = (fy, f"Q{q - 1}") if q > 1 else (fy - 1, "Q4")
            prev = idx.get((metric, unit, code, pfy, pfp))
            # Q1's predecessor is Q4: a balance-sheet instant exists, a 3-month flow is never filed.
            # Absent means no row.
            if prev is not None:
                a, b = _num(cur), _num(prev)
                rows.append(_row(cur, f"{metric}.sequential_change", a - b, unit,
                                 f"{_fmt(a)} − {_fmt(b)}  [{metric} {fp} FY{fy} vs {pfp} FY{pfy}]",
                                 period=cur, ident=(code, fy, fp)))
    return rows


def _ratios(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Margins and balance-sheet ratios for periods where both operands share one fiscal period."""
    idx = _index(facts)
    rows: list[dict[str, Any]] = []
    for name, (top, bottom) in RATIOS.items():
        for (metric, unit, code, fy, fp), num in sorted(idx.items()):
            if metric != top:
                continue
            den = idx.get((bottom, unit, code, fy, fp))
            if den is None or _num(den) == 0 or num["period_end"] != den["period_end"] \
                    or num["period_days"] != den["period_days"]:
                continue
            a, b = _num(num), _num(den)
            rows.append(_row(num, name, a / b, "pure", f"{_fmt(a)} ÷ {_fmt(b)}  [{top} ÷ {bottom}, {fp} FY{fy}]",
                             period=num, ident=(code, fy, fp)))
    return rows
