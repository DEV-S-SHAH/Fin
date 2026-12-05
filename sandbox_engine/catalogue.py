"""What the graph holds: issuers, filings, and which tickers are loaded.

The UI asks these questions; it must not know the schema they are answered
from. Every Cypher string that names a node table or column for the UI lives
here, so a schema change (``buffer.py`` is the source of truth) touches one
module. Queries are written in the blueprint vocabulary and translated per
database by ``KnowledgeGraph.execute``.

Each function takes anything with ``execute(cypher, params) -> rows``, and
degrades (empty / ``None``) rather than raising: a graph with no ``SUBMITTED``
edges is empty, not broken.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from typing import Any, Optional, Protocol

__all__ = ["companies", "loaded_tickers", "recent_filings", "scope_to_company"]

log = logging.getLogger(__name__)


class _Graph(Protocol):
    def execute(self, cypher: str, params: dict | None = None) -> list[Any]: ...


def companies(kg: _Graph) -> list[dict[str, Any]]:
    """Summarise the issuers that have filings, newest filing first.

    One query returns every filing row -- a graph with three issuers holds a few
    dozen -- and the aggregation happens here.
    """
    try:
        rows = kg.execute(
            "MATCH (c:Company)-[:SUBMITTED]->(f:Filing) "
            "RETURN c.ticker, c.legal_name, f.form_type, "
            "f.fiscal_year, f.fiscal_period, f.period_end_date "
            "ORDER BY c.ticker, f.fiscal_year DESC, f.fiscal_period DESC"
        )
    except Exception as exc:
        log.warning("company overview unavailable: %s", exc)
        return []

    by_ticker: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
    for ticker, name, form, fy, fp, period_end in rows:
        key = str(ticker or "").strip().upper()
        if not key:
            continue
        entry = by_ticker.setdefault(
            key, {"ticker": key, "name": str(name or key), "filings": 0, "forms": [], "periods": []})
        entry["filings"] += 1
        form_s = str(form or "?")
        if form_s not in entry["forms"]:
            entry["forms"].append(form_s)
        entry["periods"].append(
            {"form": form_s, "fiscal_year": fy, "period": fp,
             "period_end": str(period_end) if period_end else None})

    for entry in by_ticker.values():
        # Year-descending already, unless a null year sorted first.
        entry["periods"].sort(
            key=lambda p: (str(p.get("fiscal_year") or ""), str(p.get("period_end") or "")),
            reverse=True)
        entry["latest"] = entry["periods"][0] if entry["periods"] else None
        entry["forms"].sort()
    return list(by_ticker.values())


def loaded_tickers(kg: _Graph) -> Optional[frozenset[str]]:
    """Tickers with a Company node, or ``None`` when the graph cannot say."""
    try:
        rows = kg.execute("MATCH (c:Company) RETURN c.ticker")
    except Exception as exc:
        log.warning("catalog status unavailable: %s", exc)
        return None
    return frozenset(str(row[0]).strip().upper() for row in rows if row and row[0])


def recent_filings(kg: _Graph, ticker: str, limit: int = 10) -> Optional[list[dict[str, Any]]]:
    """The issuer's newest filings, or ``None`` when the graph cannot say."""
    try:
        rows = kg.execute(
            "MATCH (c:Company {ticker: $ticker})-[:SUBMITTED]->(f:Filing) "
            "RETURN f.form_type, f.fiscal_year, f.fiscal_period, f.period_end_date "
            f"ORDER BY f.fiscal_year DESC, f.fiscal_period DESC LIMIT {int(limit)}",
            {"ticker": ticker},
        )
    except Exception as exc:
        log.warning("filings unavailable for %s: %s", ticker, exc)
        return None
    return [{"form": form, "fiscal_year": fy, "period": fp, "period_end": pe}
            for form, fy, fp, pe in rows]


_ALL_FILINGS = "MATCH (c:Company)-[:SUBMITTED]->(f:Filing)"


def scope_to_company(cypher: str, ticker: Optional[str]) -> tuple[str, dict[str, Any]]:
    """Pin a canned report to one issuer: ``(cypher, params)``."""
    if not ticker:
        return cypher, {}
    return (cypher.replace(_ALL_FILINGS, "MATCH (c:Company {ticker: $ticker})-[:SUBMITTED]->(f:Filing)"),
            {"ticker": ticker})
