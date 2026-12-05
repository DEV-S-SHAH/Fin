"""Financial questions about any US filer, answered from SEC XBRL.

A company outside the graph used to answer "What were Amazon's total revenues?"
with a GAP: cold start reads only Item 1 (Business), and revenue lives in the
financial statements. SEC publishes every figure a filer has tagged in its
10-Ks through ``data.sec.gov/api/xbrl/companyconcept`` -- free, primary, and on
the SSRF allow-list -- so the figure is read from there instead.

* One small request per concept (tens of KB, not the multi-MB ``companyfacts``),
  issued in parallel and bounded by :data:`FETCH_TIMEOUT`.
* A reported value is ``STATED`` and cites the 10-K accession it came from.
  Growth, margins and free cash flow are arithmetic over two stated values; the
  sentence shows the arithmetic and the grader tags it ``DERIVED``.
* A fiscal year is whatever the filer's own 10-K says it is (``fy`` and the
  period ``end``): Microsoft's ends in June, Walmart's in January. No calendar
  is assumed.
* A year the filer has not reported, or a metric this module does not know, is
  a ``GAP`` / ``None`` -- never a guess.

Pure functions plus an injectable fetcher: no test touches the network.
"""

from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Optional

from .provenance import EXTERNAL, STATED, Evidence, Source

__all__ = [
    "AnnualFact",
    "FactAsk",
    "FactsAnswer",
    "annual_series",
    "answer_fact_question",
    "fetch_concept",
    "fetch_yahoo_series",
    "is_fact_question",
    "parse_fact_question",
    "unexplained_terms",
]

log = logging.getLogger(__name__)

#: Per-request ceiling. All of a question's concepts are fetched side by side,
#: so the worst case is one timeout, not one per concept.
FETCH_TIMEOUT = 2.0

_CONCEPT_URL = "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/us-gaap/{tag}.json"


# Metrics and question parsing live in their own modules; re-exported here so
# callers keep importing them from ``sec_facts``.
from .fact_ask import FactAsk, is_fact_question, parse_fact_question, unexplained_terms  # noqa: E402
from .xbrl_metrics import METRICS, Metric  # noqa: E402,F401


# ---------------------------------------------------------------------------
# SEC data
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AnnualFact:
    tag: str
    fy: int
    end: str
    value: float
    unit: str
    accn: str
    filed: str
    form: str
    #: Set for a value computed from other reported values (never reported itself).
    derived: str = ""


def _days(start: str, end: str) -> int:
    try:
        return (date.fromisoformat(end) - date.fromisoformat(start)).days
    except ValueError:
        return -1


def annual_series(concept: Optional[dict[str, Any]]) -> list[AnnualFact]:
    """One value per fiscal year from a ``companyconcept`` payload, oldest first.

    Only 10-K, full-year values count: a quarter, a year-to-date figure or a
    10-Q is dropped. The fiscal-year label is the one the filer's own 10-K for
    that period carries, so a June or January year end is never re-labelled.
    """
    if not concept:
        return []
    tag = str(concept.get("tag") or "")
    rows: list[tuple[dict[str, Any], str]] = []
    for unit, entries in (concept.get("units") or {}).items():
        for r in entries or []:
            if r.get("form") != "10-K" or r.get("fp") != "FY" or r.get("val") is None:
                continue
            if r.get("start") and not 340 <= _days(r["start"], r["end"]) <= 380:
                continue
            rows.append((r, unit))
    if not rows:
        return []

    # The fiscal year of a period is the fy of the 10-K whose own period it is.
    own_end: dict[str, str] = {}
    for r, _ in rows:
        own_end[r["accn"]] = max(own_end.get(r["accn"], ""), r["end"])
    fy_of_end = {own_end[r["accn"]]: int(r["fy"]) for r, _ in rows if r["end"] == own_end[r["accn"]]}

    # Two different values for one period in one filing are not a restatement:
    # they are parts (share classes, say) the concept API does not label.
    # Stating either would be a guess.
    seen_vals: dict[tuple[str, str], set[float]] = {}
    for r, _unit in rows:
        seen_vals.setdefault((r["accn"], r["end"]), set()).add(float(r["val"]))
    ambiguous = {k for k, v in seen_vals.items() if len(v) > 1}
    best: dict[str, tuple[dict[str, Any], str]] = {}
    for r, unit in rows:
        if r["end"] not in fy_of_end or (r["accn"], r["end"]) in ambiguous:
            continue
        cur = best.get(r["end"])
        if cur is None or r["filed"] > cur[0]["filed"]:
            best[r["end"]] = (r, unit)
    return [
        AnnualFact(tag, fy_of_end[end], end, float(r["val"]), unit, r["accn"], r["filed"], r["form"])
        for end, (r, unit) in sorted(best.items())
    ]


def fetch_concept(cik: str, tag: str) -> Optional[dict[str, Any]]:
    """One concept's ``units`` document, or ``None`` (unknown concept, SEC down).

    Served from the issuer's single Company Facts document (one request inside the
    Tier-1 budget, kept in an LRU overlay: :mod:`coldstart_overlay`) rather than one
    request per tag. A CIK SEC's directory does not list falls back to the
    ``companyconcept`` endpoint.
    """
    from . import sec_http
    from .coldstart_overlay import concept_for_cik

    handled, concept = concept_for_cik(cik, tag)
    if handled:
        return concept

    url = _CONCEPT_URL.format(cik=str(cik).zfill(10), tag=tag)
    try:
        data = json.loads(sec_http.sec_get(url, FETCH_TIMEOUT))
    except Exception as exc:
        log.info("SEC concept %s unavailable for CIK %s: %s", tag, cik, exc)
        return None
    return data if isinstance(data, dict) else None


YAHOO_FORM = "Yahoo Finance"

#: Yahoo fundamentals-timeseries type for each metric (annual, no crumb needed).
_YAHOO_TYPES = {
    "revenue": "annualTotalRevenue", "net_income": "annualNetIncome",
    "operating_income": "annualOperatingIncome", "gross_profit": "annualGrossProfit",
    "assets": "annualTotalAssets", "liabilities": "annualTotalLiabilitiesNetMinorityInterest",
    "equity": "annualStockholdersEquity", "cash": "annualCashAndCashEquivalents",
    "ocf": "annualOperatingCashFlow", "capex": "annualCapitalExpenditure",
    "rnd": "annualResearchAndDevelopment", "eps": "annualDilutedEPS",
    "assets_current": "annualCurrentAssets", "liabilities_current": "annualCurrentLiabilities",
    "long_term_debt": "annualLongTermDebt",
}
_YAHOO_URL = ("https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/"
              "{ticker}?type={type}&period1=946684800&period2=4102444800")


def fetch_yahoo_series(ticker: str, key: str) -> list[dict[str, Any]]:
    """``[{"end": "YYYY-MM-DD", "value": float}]`` from Yahoo Finance, oldest first.

    Yahoo is a free, unaudited aggregator, so anything read from it is
    ``EXTERNAL``. Never raises; an unreachable Yahoo is an empty list.
    """
    import urllib.parse

    from . import yahoo

    ytype = _YAHOO_TYPES.get(key)
    if not ytype or not ticker:
        return []
    url = _YAHOO_URL.format(ticker=urllib.parse.quote(ticker), type=ytype)
    try:
        result = json.loads(yahoo.get(url, FETCH_TIMEOUT))["timeseries"]["result"][0]
        rows = result.get(ytype) or []
    except Exception as exc:
        log.info("Yahoo %s unavailable for %s: %s", ytype, ticker, exc)
        return []
    out = []
    for r in rows:
        try:
            out.append({"end": str(r["asOfDate"]), "value": float(r["reportedValue"]["raw"])})
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(out, key=lambda r: r["end"])


def _yahoo_facts(metric: Metric, ticker: str,
                 fetch: Callable[[str, str], list[dict[str, Any]]]) -> list[AnnualFact]:
    try:
        rows = fetch(ticker, metric.key) or []
    except Exception as exc:
        log.info("Yahoo fallback failed: %s", exc)
        return []
    # Yahoo reports capital expenditure as a negative outflow; every other
    # metric keeps its sign.
    return [AnnualFact(f"Yahoo:{_YAHOO_TYPES.get(metric.key, metric.key)}", int(r["end"][:4]), r["end"],
                       abs(r["value"]) if metric.key == "capex" else r["value"],
                       "USD", "", "", YAHOO_FORM) for r in rows]


def _series_for(metric: Metric, cik: str,
                fetch: Callable[[str, str], Optional[dict[str, Any]]],
                ticker: str = "",
                fetch_yahoo: Optional[Callable[[str, str], list[dict[str, Any]]]] = None) -> list[AnnualFact]:
    """The best series among a metric's tags: the one reported most recently.

    SEC first; Yahoo only when SEC has nothing for the concept at all.
    """
    def one(tag: str) -> list[AnnualFact]:
        try:
            return annual_series(fetch(cik, tag))
        except Exception as exc:
            log.info("concept %s failed: %s", tag, exc)
            return []

    with ThreadPoolExecutor(max_workers=len(metric.tags)) as pool:
        candidates = list(pool.map(one, metric.tags))
    candidates = [c for c in candidates if c]
    if not candidates:
        return _yahoo_facts(metric, ticker, fetch_yahoo) if fetch_yahoo else []
    # A filer can move a figure from one tag to another between years (Alphabet's
    # revenue). The most recently reported tag leads, and any year it lacks is
    # filled from the others, so a year is never "not reported" while some tag
    # of the same metric carries it.
    candidates.sort(key=lambda c: (c[-1].end, len(c)), reverse=True)
    merged: dict[int, AnnualFact] = {}
    for series in candidates:
        for fact in series:
            merged.setdefault(fact.fy, fact)
    return [merged[fy] for fy in sorted(merged)]


# ---------------------------------------------------------------------------
# Answers
# ---------------------------------------------------------------------------

@dataclass
class FactsAnswer:
    text: str
    evidence: list[Evidence] = field(default_factory=list)
    gap: bool = False
    nodes: list[dict[str, Any]] = field(default_factory=list)
    edges: list[dict[str, Any]] = field(default_factory=list)
    tag_map: dict[str, str] = field(default_factory=dict)
    ask: Optional[FactAsk] = None
    #: For a gap: ``no-concept`` (the filer does not tag the figure) or ``no-period``.
    gap_kind: str = ""


from .fact_render import Gap, Rendered, YAHOO_FORM as _YF, exact as _exact, fy_label as _fy_label, money as _money, pct as _pct, render  # noqa: E402,F401


_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December")


def _year_end_answer(ask: FactAsk, cik: str, ticker: str, name: str,
                     fetch: Optional[Callable[[str], Optional[dict[str, Any]]]]) -> FactsAnswer:
    """When the filer's fiscal year ends, as SEC's own record for it states."""
    if fetch is None:
        from .company_profile import fetch_sec_submissions as fetch
    try:
        sub = fetch(cik) or {}
    except Exception as exc:
        log.info("SEC submissions failed for %s: %s", cik, exc)
        sub = {}
    mmdd = str(sub.get("fiscalYearEnd") or "")
    if not re.fullmatch(r"\d{4}", mmdd) or not 1 <= int(mmdd[:2]) <= 12:
        return FactsAnswer(
            text=(f"**GAP — SEC's record does not state this.**\n\nSEC's company record for {name} "
                  f"(CIK {str(cik).zfill(10)}) gave no fiscal year end.\n\nWhere it would be: "
                  f"data.sec.gov/submissions/CIK{str(cik).zfill(10)}.json, field fiscalYearEnd."),
            gap=True, ask=ask)
    month, day = _MONTHS[int(mmdd[:2]) - 1], int(mmdd[2:])
    ev_text = (f"SEC's record for {name} lists its fiscal year end as {mmdd} "
               f"({month} {day}).")
    node_id = f"{ticker}:fiscal_year_end"
    source = Source(node_id=node_id, label=f"{ticker} SEC company record", form_type="SEC EDGAR submissions",
                    section="fiscalYearEnd", ticker=ticker, cik=str(cik).zfill(10))
    evidence = [Evidence(tag="E1", text=ev_text, source=source, provenance=STATED, kind="Fiscal calendar")]
    text = f"{name}'s fiscal year ends on {month} {day} [E1]."
    return FactsAnswer(
        text=text, evidence=evidence, ask=ask, tag_map={"E1": node_id},
        nodes=[{"id": ticker, "name": name, "type": "Company", "description": ev_text}],
        edges=[])


# ---------------------------------------------------------------------------
# The public answer
# ---------------------------------------------------------------------------

def _gross_profit_series(revenue: list[AnnualFact], cost: list[AnnualFact]) -> list[AnnualFact]:
    """Gross profit for filers that tag revenue and cost of revenue but not the line itself."""
    by_fy = {f.fy: f for f in cost}
    out = []
    for r in revenue:
        c = by_fy.get(r.fy)
        if c is not None and c.end == r.end:
            out.append(AnnualFact("Revenues−CostOfRevenue", r.fy, r.end, r.value - c.value, r.unit, r.accn,
                                  r.filed, r.form,
                                  derived=f"total revenue {_money(r.value, digits=3)} − cost of revenue "
                                          f"{_money(c.value, digits=3)}"))
    return out


def answer_fact_question(
    question: str,
    *,
    cik: str,
    ticker: str,
    name: str,
    fetch_concept: Callable[[str, str], Optional[dict[str, Any]]] = fetch_concept,
    fetch_yahoo: Optional[Callable[[str, str], list[dict[str, Any]]]] = None,
    fetch_submissions: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
) -> Optional[FactsAnswer]:
    """A cited answer for a figure question about *ticker*, or ``None``.

    ``None`` means "not a question this module answers" (the caller carries on
    to its other routes): it is not a figure question, or it carries a
    qualifier the figure does not answer (:func:`unexplained_terms`). A
    question it understands but SEC cannot back is a ``gap`` answer that says
    what is missing.
    """
    ask = parse_fact_question(question)
    if ask is None:
        return None
    if ask.op == "year_end":
        return _year_end_answer(ask, cik, ticker, name, fetch_submissions)
    if unexplained_terms(question, ask, (name, ticker)):
        return None
    keys = list(dict.fromkeys(ask.metrics))
    if "gross_profit" in keys:
        keys = list(dict.fromkeys(keys + ["revenue", "cost_of_revenue"]))
    with ThreadPoolExecutor(max_workers=len(keys)) as pool:
        got = list(pool.map(lambda k: _series_for(METRICS[k], cik, fetch_concept, ticker, fetch_yahoo), keys))
    series = dict(zip(keys, got))
    if "gross_profit" in ask.metrics and not series["gross_profit"]:
        series["gross_profit"] = _gross_profit_series(series.get("revenue", []), series.get("cost_of_revenue", []))
    try:
        rendered = render(ask, name=name, ticker=ticker, cik=cik, series=series)
    except Gap as exc:
        text = (f"**GAP — the SEC filings do not state this.**\n\n{exc}\n\n"
                f"Where it would be: {name}'s annual report (10-K) financial statements, "
                f"tagged in SEC's XBRL data for CIK {str(cik).zfill(10)}.")
        return FactsAnswer(text=text, gap=True, ask=ask, gap_kind=exc.kind)
    return FactsAnswer(text=rendered.text, evidence=rendered.evidence, nodes=rendered.nodes,
                       edges=rendered.edges, tag_map=rendered.tag_map, ask=ask)
