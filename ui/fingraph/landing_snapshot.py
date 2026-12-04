"""A small, public, read-only snapshot of what the graph holds, for the landing page.

The landing illustrations show real figures instead of placeholders. This builds
exactly that and nothing more:

* graph size (node/edge counts per table);
* per issuer: name, fiscal year-end month, filing counts, newest 10-K, and three
  headline lines (revenue, net income, gross margin) for the last few years.

Every figure comes from ``financial_summary.build_summary`` -- the same
deterministic, single-issuer, provenance-tagged code the Studio's Reports drawer
uses -- so values stay ``STATED`` (printed in a 10-K) or ``DERIVED`` (a ratio),
carry the filing they came from, and a missing line stays ``None`` (a GAP),
never filled in. Issuers are built one at a time and never merged.

Deliberately narrow: no other line items, no filing text, no per-metric rows.
"""

from __future__ import annotations

from typing import Any, Callable

from .financial_summary import build_summary

__all__ = ["build_snapshot", "HEADLINE_KEYS", "MAX_YEARS"]

HEADLINE_KEYS = ("revenue", "net_income", "gross_margin")
MAX_YEARS = 4


def _series(summary: dict, key: str) -> dict | None:
    years = summary.get("years") or []
    for section in summary.get("sections") or []:
        for row in section.get("rows") or []:
            if row.get("key") != key:
                continue
            points = []
            for fy, cell in zip(years, row.get("cells") or []):
                cell = cell or {}
                src = cell.get("source") or {}
                points.append({
                    "fiscal_year": fy,
                    "value": cell.get("value"),
                    "provenance": cell.get("provenance", "GAP"),
                    "filing_id": src.get("filing_id"),
                    "filed": src.get("filed"),
                })
            return {"unit": row.get("unit", "amount"), "label": row.get("label", key),
                    "points": points[:MAX_YEARS]}
    return None


def build_snapshot(
    kg: Any,
    overview: list[dict[str, Any]],
    stats: dict[str, Any] | None = None,
    summarize: Callable[[Any, str], dict | None] = build_summary,
) -> dict[str, Any]:
    """The snapshot for the issuers in *overview* (``server.companies(kg)``)."""
    stats = stats or {}
    issuers = []
    for entry in overview:
        ticker = entry["ticker"]
        try:
            summary = summarize(kg, ticker)
        except Exception:  # one issuer failing must not hide the others
            summary = None
        latest_10k = next((p for p in entry.get("periods", []) if p.get("form") == "10-K"), None)
        issuers.append({
            "ticker": ticker,
            "name": entry.get("name") or ticker,
            "fiscal_year_end_month": (summary or {}).get("fiscal_year_end_month"),
            "filings": entry.get("filings", 0),
            "forms": entry.get("forms", []),
            "latest_10k": latest_10k,
            "currency": (summary or {}).get("currency", "USD"),
            "series": {k: _series(summary, k) for k in HEADLINE_KEYS} if summary else {},
        })
    return {
        "graph": {
            "nodes": stats.get("nodes"),
            "edges": stats.get("edges"),
            "tables": stats.get("table_counts", {}),
            "relationships": stats.get("rel_counts", {}),
        },
        "issuers": issuers,
        "value_note": "USD, as stated in each issuer's 10-K",
    }
