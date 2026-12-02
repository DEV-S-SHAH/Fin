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
]

log = logging.getLogger(__name__)

#: Per-request ceiling. All of a question's concepts are fetched side by side,
#: so the worst case is one timeout, not one per concept.
FETCH_TIMEOUT = 2.0

_CONCEPT_URL = "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/us-gaap/{tag}.json"


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    tags: tuple[str, ...]
    instant: bool = False
    per_share: bool = False


METRICS: dict[str, Metric] = {m.key: m for m in (
    Metric("revenue", "total revenue",
           ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
            "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet")),
    Metric("net_income", "net income", ("NetIncomeLoss", "ProfitLoss")),
    Metric("operating_income", "operating income", ("OperatingIncomeLoss",)),
    Metric("gross_profit", "gross profit", ("GrossProfit",)),
    Metric("assets", "total assets", ("Assets",), instant=True),
    Metric("liabilities", "total liabilities", ("Liabilities",), instant=True),
    Metric("equity", "total stockholders' equity",
           ("StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
           instant=True),
    Metric("cash", "cash and cash equivalents", ("CashAndCashEquivalentsAtCarryingValue",), instant=True),
    Metric("ocf", "net cash from operating activities", ("NetCashProvidedByUsedInOperatingActivities",)),
    Metric("capex", "capital expenditures",
           ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets")),
    Metric("rnd", "research and development expense", ("ResearchAndDevelopmentExpense",)),
    Metric("eps", "diluted earnings per share", ("EarningsPerShareDiluted",), per_share=True),
    Metric("assets_current", "total current assets", ("AssetsCurrent",), instant=True),
    Metric("liabilities_current", "total current liabilities", ("LiabilitiesCurrent",), instant=True),
    Metric("long_term_debt", "long-term debt", ("LongTermDebtNoncurrent", "LongTermDebt"), instant=True),
)}

# Question words -> metric, most specific first. Checked against the lower-cased
# question with derived-operation phrases already removed.
_METRIC_WORDS: tuple[tuple[str, re.Pattern], ...] = tuple(
    (key, re.compile(pattern)) for key, pattern in (
        ("rnd", r"research (?:and|&) development|\br ?& ?d\b"),
        ("gross_profit", r"gross (?:profit|income)"),
        ("operating_income", r"operating (?:income|profit)|income from operations"),
        ("net_income", r"net (?:income|earnings|profit)|\bprofit\b|\bearnings\b(?! per)"),
        ("eps", r"earnings per share|\beps\b"),
        ("revenue", r"revenues?|net sales|total sales|\bsales\b"),
        ("assets_current", r"current assets"),
        ("liabilities_current", r"current liabilities"),
        ("assets", r"total assets|\bassets\b"),
        ("liabilities", r"total liabilities|\bliabilities\b"),
        ("equity", r"(?:stockholders|shareholders)['’]? ?equity|\bequity\b"),
        ("cash", r"cash and cash equivalents|\bcash on hand\b|\bcash\b"),
        ("ocf", r"operating cash flow|cash (?:flow )?(?:from|provided by) operati\w+|cash flow from operations"),
        ("capex", r"capital expenditures?|\bcapex\b"),
        ("long_term_debt", r"long[- ]term debt"),
    )
)

_YEAR_END = re.compile(r"fiscal[- ]year[- ]?end|fiscal year (?:ends?|ending)|year[- ]end date|"
                       r"(?:which|what) month[^.?]{0,40}fiscal year|when does[^.?]{0,40}fiscal year")
_FCF = re.compile(r"free cash flow|\bfcf\b")
_MARGIN = re.compile(r"(gross|operating|net|profit)\s+margin")
_RND_INTENSITY = re.compile(
    r"(?:r ?& ?d|research (?:and|&) development)[^.?]{0,40}(?:percent|%|share|intensity|as a)|"
    r"(?:share|percent\w*|portion|fraction) of (?:its |their |total )?(?:net )?(?:revenue|sales)[^.?]{0,60}"
    r"(?:r ?& ?d|research (?:and|&) development)")
_CURRENT_RATIO = re.compile(r"current ratio")
_DEBT_TO_EQUITY = re.compile(r"debt[- ]to[- ]equity|liabilities[- ]to[- ]equity|leverage ratio")
_GROWTH = re.compile(r"\bgrow(?:th|n|ing)?\b|\bgrew\b|increase[ds]?\b|decrease[ds]?\b|declin\w+|"
                     r"year[- ]over[- ]year|\byoy\b|compared (?:to|with)|change[ds]?\b|\bvs\.?\b|how fast|how much did")
_FY = re.compile(r"(?:fiscal(?:\s+year)?|\bfy)\s*'?\s*(20\d{2})|\bin\s+(20\d{2})\b|\b(20\d{2})\s+fiscal", re.I)


@dataclass(frozen=True)
class FactAsk:
    """What a question asks for: an operation over one or two metrics."""

    op: str                      # value | growth | margin | fcf | ratio
    metrics: tuple[str, ...]
    fy: Optional[int] = None
    label: str = ""


def parse_fact_question(question: str) -> Optional[FactAsk]:
    """The operation, metrics and fiscal year a question asks for, or ``None``."""
    q = " ".join((question or "").lower().replace("’", "'").split())
    if not q:
        return None
    m = _FY.search(q)
    fy = next((int(g) for g in (m.groups() if m else ()) if g), None)

    if _YEAR_END.search(q):
        return FactAsk("year_end", (), None, "fiscal year end")
    if _FCF.search(q):
        return FactAsk("fcf", ("ocf", "capex"), fy, "free cash flow")
    mm = _MARGIN.search(q)
    if mm:
        kind = {"gross": "gross_profit", "operating": "operating_income"}.get(mm.group(1), "net_income")
        return FactAsk("margin", (kind, "revenue"), fy, f"{mm.group(1) if mm.group(1) != 'profit' else 'net'} margin")
    if _RND_INTENSITY.search(q):
        return FactAsk("ratio", ("rnd", "revenue"), fy, "research and development as a share of revenue")
    if _CURRENT_RATIO.search(q):
        return FactAsk("ratio", ("assets_current", "liabilities_current"), fy, "current ratio")
    if _DEBT_TO_EQUITY.search(q):
        return FactAsk("ratio", ("liabilities", "equity"), fy, "total liabilities to equity")

    for key, pattern in _METRIC_WORDS:
        if pattern.search(q):
            return FactAsk("growth" if _GROWTH.search(q) else "value", (key,), fy)
    return None


def is_fact_question(question: str) -> bool:
    """Whether a reported figure or simple derivation answers the question."""
    q = (question or "").lower()
    if not q or re.search(r"\b(?:competitors?|risks?|strategy|segments?|breakdown|break down|"
                          r"p/e|price|stock price|market cap|analyst|forecast|guidance|"
                          r"do|does|about)\b\s*[?.!]*$", q):
        # "what does X do", "tell me about X": profile questions, not figures.
        return False
    return parse_fact_question(question) is not None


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

    best: dict[str, tuple[dict[str, Any], str]] = {}
    for r, unit in rows:
        if r["end"] not in fy_of_end:
            continue
        cur = best.get(r["end"])
        if cur is None or r["filed"] > cur[0]["filed"]:
            best[r["end"]] = (r, unit)
    return [
        AnnualFact(tag, fy_of_end[end], end, float(r["val"]), unit, r["accn"], r["filed"], r["form"])
        for end, (r, unit) in sorted(best.items())
    ]


def fetch_concept(cik: str, tag: str) -> Optional[dict[str, Any]]:
    """One ``companyconcept`` document, or ``None`` (unknown concept, SEC down)."""
    from .company_resolver import _sec_get

    url = _CONCEPT_URL.format(cik=str(cik).zfill(10), tag=tag)
    try:
        data = json.loads(_sec_get(url, FETCH_TIMEOUT))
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

    from .company_profile import _yahoo_get

    ytype = _YAHOO_TYPES.get(key)
    if not ytype or not ticker:
        return []
    url = _YAHOO_URL.format(ticker=urllib.parse.quote(ticker), type=ytype)
    try:
        result = json.loads(_yahoo_get(url, FETCH_TIMEOUT))["timeseries"]["result"][0]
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


def _money(value: float, unit: str = "USD", per_share: bool = False, digits: int = 2) -> str:
    if per_share:
        return f"${value:,.2f}"
    sign = "-" if value < 0 else ""
    v = abs(value)
    # The grader re-does arithmetic from the figures as shown, so a sentence that
    # shows a subtraction prints three decimals (SEC reports in whole millions,
    # which three decimals of a billion holds exactly): 139.510 − 131.819 = 7.691.
    for scale, word in ((1e12, "trillion"), (1e9, "billion"), (1e6, "million")):
        if v >= scale:
            return f"{sign}${v / scale:,.{digits}f} {word}"
    return f"{sign}${v:,.0f}"


def _exact(value: float, per_share: bool) -> str:
    return f"${value:,.2f}" if per_share else f"${value:,.0f}"


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def _fy_label(fact: AnnualFact) -> str:
    return f"fiscal {fact.fy} (year ended {fact.end})"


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
    to its other routes). A question it understands but SEC cannot back is a
    ``gap`` answer that says what is missing.
    """
    ask = parse_fact_question(question)
    if ask is None:
        return None
    if ask.op == "year_end":
        return _year_end_answer(ask, cik, ticker, name, fetch_submissions)
    metrics = [METRICS[k] for k in ask.metrics]
    with ThreadPoolExecutor(max_workers=len(metrics)) as pool:
        series = list(pool.map(lambda m: _series_for(m, cik, fetch_concept, ticker, fetch_yahoo), metrics))

    def gap(reason: str) -> FactsAnswer:
        text = (f"**GAP — the SEC filings do not state this.**\n\n{reason}\n\n"
                f"Where it would be: {name}'s annual report (10-K) financial statements, "
                f"tagged in SEC's XBRL data for CIK {str(cik).zfill(10)}.")
        return FactsAnswer(text=text, gap=True, ask=ask)

    if any(not s for s in series):
        missing = [m.label for m, s in zip(metrics, series) if not s]
        return gap(f"SEC's XBRL data for {name} has no annual {' or '.join(missing)}.")

    # The fiscal year: the one asked for, else the latest the primary metric has.
    fy = ask.fy if ask.fy is not None else min(s[-1].fy for s in series)
    picked: list[AnnualFact] = []
    for m, s in zip(metrics, series):
        match = next((f for f in s if f.fy == fy), None)
        if match is None:
            have = ", ".join(str(f.fy) for f in s[-4:])
            return gap(f"{name} has not reported {m.label} for fiscal {fy} in a 10-K "
                       f"(latest years on file: {have}).")
        picked.append(match)

    prior: Optional[AnnualFact] = None
    if ask.op == "growth":
        prior = next((f for f in series[0] if f.fy == fy - 1), None)
        if prior is None:
            return gap(f"{name}'s 10-Ks give no {metrics[0].label} for fiscal {fy - 1}, "
                       f"so the change into fiscal {fy} cannot be computed.")

    used = picked + ([prior] if prior else [])
    used_metrics = metrics + ([metrics[0]] if prior else [])
    evidence: list[Evidence] = []
    nodes: list[dict[str, Any]] = [{"id": ticker, "name": name, "type": "Company",
                                    "description": f"SEC registrant, CIK {str(cik).zfill(10)}"}]
    edges: list[dict[str, Any]] = []
    tag_map: dict[str, str] = {}
    seen_filings: set[str] = set()
    for i, (fact, metric) in enumerate(zip(used, used_metrics), start=1):
        tag = f"E{i}"
        node_id = f"{ticker}:{metric.key}:{fact.end}"
        external = fact.form == YAHOO_FORM
        text = (f"{name} reported {metric.label} of {_exact(fact.value, metric.per_share)} "
                f"({_money(fact.value, per_share=metric.per_share)}; {_money(fact.value, per_share=metric.per_share, digits=3)}) for {_fy_label(fact)}"
                + (", according to Yahoo Finance (not an SEC filing)." if external else "."))
        source = Source(
            node_id=node_id, label=f"{ticker} {fact.form} fiscal {fact.fy}", form_type=fact.form,
            filing_date=fact.filed, accession=fact.accn, section=f"XBRL us-gaap:{fact.tag}",
            period_end=fact.end, fiscal_year=str(fact.fy), fiscal_period="FY",
            ticker=ticker, cik=str(cik).zfill(10),
        )
        evidence.append(Evidence(tag=tag, text=text, source=source,
                                 provenance=EXTERNAL if external else STATED,
                                 kind="Yahoo Finance metric" if external else "Reported metric"))
        tag_map[tag] = node_id
        nodes.append({"id": node_id, "name": f"{metric.label.title()} FY{fact.fy}", "type": "Metric",
                      "description": text})
        if fact.accn not in seen_filings:
            seen_filings.add(fact.accn)
            nodes.append({"id": fact.accn, "name": f"{ticker} {fact.form} FY{fact.fy}", "type": "Filing",
                          "description": f"Filed {fact.filed}, period ended {fact.end}"})
            edges.append({"source": ticker, "target": fact.accn, "relation": "SUBMITTED",
                          "description": ""})
        edges.append({"source": fact.accn, "target": node_id, "relation": "REPORTS_METRIC",
                      "description": ""})

    cite = lambda *idx: "".join(f"[E{i + 1}]" for i in idx)  # noqa: E731
    via = " (third-party data from Yahoo Finance, not an SEC filing)" if any(f.form == YAHOO_FORM for f in used) else ""
    a = picked
    p0 = metrics[0]
    if ask.op == "value":
        text = (f"{name}'s {p0.label} was {_money(a[0].value, per_share=p0.per_share)} "
                f"in {_fy_label(a[0])}{via} {cite(0)}.")
    elif ask.op == "growth":
        change = (a[0].value - prior.value) / abs(prior.value) if prior.value else 0.0
        verb = "grew" if change >= 0 else "fell"
        m3 = lambda v: _money(v, per_share=p0.per_share, digits=3)  # noqa: E731
        text = (f"{name}'s {p0.label} {verb} {_pct(abs(change))} in {_fy_label(a[0])}: "
                f"({m3(a[0].value)} − {m3(prior.value)}) ÷ {m3(prior.value)} = {_pct(change)}{via} {cite(0, 1)}.")
    elif ask.op == "fcf":
        fcf = a[0].value - a[1].value
        text = (f"{name}'s free cash flow was {_money(fcf)} in {_fy_label(a[0])}: operating cash flow "
                f"{_money(a[0].value, digits=3)} − capital expenditures {_money(a[1].value, digits=3)} "
                f"= {_money(fcf, digits=3)}{via} {cite(0, 1)}.")
    else:  # margin / ratio: first metric over second
        if not a[1].value:
            return gap(f"{name}'s {metrics[1].label} for fiscal {fy} is zero, so no ratio can be formed.")
        ratio = a[0].value / a[1].value
        shown = f"{ratio:.2f}x" if ask.label in ("current ratio", "total liabilities to equity") else _pct(ratio)
        text = (f"{name}'s {ask.label} was {shown} in {_fy_label(a[0])}: "
                f"{p0.label} {_money(a[0].value)} ÷ {metrics[1].label} {_money(a[1].value)} = {shown} "
                f"{via} {cite(0, 1)}.")
    return FactsAnswer(text=text, evidence=evidence, nodes=nodes, edges=edges, tag_map=tag_map, ask=ask)
