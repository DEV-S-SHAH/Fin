"""What a financial question asks of the XBRL facts: an operation over metrics.

``parse_fact_question`` reads the words; it never touches the network. The
operations are the ones a filing's own figures support with arithmetic shown:

``value``       one reported figure                 "what is its R&D expense"
``growth``      change on the prior year            "did revenue grow"
``margin``      a profit line over revenue          "operating profit margin"
``ratio``       one metric over another             "current ratio", "effective tax rate"
``fcf``         operating cash flow less capex
``sum``         components added                    "total debt", "net cash" (signed)
``table``       the last years side by side         "improving over five years", "consistently exceed"
``compare``     two growth rates, same year         "growing faster than"
``year_end``    the fiscal year-end month

A question the operations cannot *fully* explain -- it carries a qualifier the
figure does not ("revenue **from advertising**", "debt **due in 2030**") -- is
not a figure question: :func:`unexplained_terms` names the leftover words so the
caller can hand it to passage retrieval instead of answering a different one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional

from .xbrl_metrics import METRICS, find_metrics

__all__ = ["FactAsk", "is_fact_question", "parse_fact_question", "unexplained_terms"]


@dataclass(frozen=True)
class FactAsk:
    """What a question asks for: an operation over one or more metrics."""

    op: str
    metrics: tuple[str, ...]
    fy: Optional[int] = None
    label: str = ""
    #: ``table`` / ``compare``: how many fiscal years to show. ``sum``: signs of each metric.
    years: int = 1
    signs: tuple[int, ...] = ()


_YEAR_END = re.compile(r"fiscal[- ]year[- ]?end|fiscal year (?:ends?|ending)|year[- ]end date|"
                       r"(?:which|what) month[^.?]{0,40}fiscal year|when does[^.?]{0,40}fiscal year")
_FCF = re.compile(r"free cash flow|\bfcf\b")
_MARGIN = re.compile(r"\b(gross|operating|net|pre-?tax|profit|ebit)(?: profit| income)?\s+margin")
_RND_INTENSITY = re.compile(
    r"(?:r ?& ?d|research (?:and|&) development)[^.?]{0,40}(?:percent|%|share|intensity|as a)|"
    r"(?:share|percent\w*|portion|fraction) of (?:its |their |total )?(?:net )?(?:revenue|sales)[^.?]{0,60}"
    r"(?:r ?& ?d|research (?:and|&) development)")
_CURRENT_RATIO = re.compile(r"current ratio")
_DEBT_TO_EQUITY = re.compile(r"debt[- ]to[- ]equity|liabilities[- ]to[- ]equity|leverage ratio")
_EFFECTIVE_TAX = re.compile(r"effective (?:income )?tax rate|effective tax")
_TOTAL_DEBT = re.compile(r"total (?:debt|borrowings)|how much debt|outstanding (?:debt|borrowings)|"
                         r"(?:debt|borrowings) (?:does|has|outstanding)|\bdebt\b(?! to)")
_NET_CASH = re.compile(r"net (?:cash|debt)(?: or net (?:cash|debt))?(?: position)?")
_GROWTH = re.compile(r"\bgrow(?:th|n|ing)?\b|\bgrew\b|increase[ds]?\b|increasing\b|decrease[ds]?\b|decreasing\b|"
                     r"declin\w+|year[- ]over[- ]year|\byoy\b|compared (?:to|with)|change[ds]?\b|\bvs\.?\b|"
                     r"how fast|how much did|rising|falling")
_TREND = re.compile(r"over the (?:last|past|previous) (?:\w+ )?years?|last (?:\w+ )?years|consistently|"
                    r"improv\w+|deteriorat\w+|\btrend\w*|year[- ]over[- ]year|each year|every year|\bhistor\w+")
_FASTER = re.compile(r"faster than|slower than|outpac\w+|more quickly than|at the same rate as|"
                     r"same rate as|in line with|alongside|along with|keeping pace|keep pace|proportion\w* to")
_LIQUIDITY = re.compile(r"(?:meet|cover|pay|afford|service)[^.?]{0,30}(?:short[- ]term|current) "
                        r"(?:liabilities|obligations|debts?)|\bliquidity\b")
_WORKING_CAPITAL = re.compile(r"working capital")
_SUMMABLE = ({"sales_marketing", "general_admin"}, {"securities_current", "securities_noncurrent"},
             {"debt_current", "long_term_debt"})
_EXCEED = re.compile(r"\bexceed\w*|\bhigher than|\bgreater than|\bmore than|\blower than|\bversus\b|"
                     r"\bcompared (?:to|with)\b|\brelative to\b")
_FY = re.compile(r"(?:fiscal(?:\s+year)?|\bfy)\s*'?\s*(20\d{2})|\bin\s+(20\d{2})\b|\b(20\d{2})\s+fiscal", re.I)
_YEARS_N = re.compile(r"(?:last|past|previous)\s+(\w+)\s+years?", re.I)
_NUMBER_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "ten": 10}

_FILLER = frozenset("""a an and are as at be been being by can could do does did for from get give has have having how
i if in into is it its of on or over per than that the their them there these they this those to was were
what when where which who whom why will with would you your about any all each every
much many amount level number size total annual latest recent last past previous current currently year years
fiscal fy quarter quarterly report reported reports reporting spend spent spending spends generate generated generates
generating earn earned earns hold holds held holding hold show shows state states stated report reports value values
company companies firm business it's let me tell please figure figures
growth grow grew growing grown increase increased increasing decrease decreased decreasing decline declined
declining change changed changes year-over-year yoy compared compare faster slower versus vs rate
consistently improving improved deteriorating trend trends rising falling exceed exceeds exceeding
margin margins ratio position net gross operating profit income expense expenses cost costs
being been comfortably
cash profit sales assets liabilities equity debt receivable receivables dividend dividends earnings
positive negative included including include meet sustainable potentially indicating problems collection
healthy strong weak comfortable
percentage percent before after prior previous most end ends ended calendar
january february march april may june july august september october november december""".split())


def _years(q: str) -> int:
    m = _YEARS_N.search(q)
    if m:
        w = m.group(1).lower()
        return int(w) if w.isdigit() else _NUMBER_WORDS.get(w, 5)
    return 5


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
        word = mm.group(1)
        kind = {"gross": "gross_profit", "operating": "operating_income", "ebit": "operating_income",
                "pretax": "pretax_income", "pre-tax": "pretax_income"}.get(word, "net_income")
        shown = {"profit": "net", "pre-tax": "pretax"}.get(word, word)
        trend = bool(_TREND.search(q))
        return FactAsk("table" if trend else "margin", (kind, "revenue"), fy, f"{shown} margin",
                       years=_years(q) if trend else 1)
    if _RND_INTENSITY.search(q):
        return FactAsk("ratio", ("rnd", "revenue"), fy, "research and development as a share of revenue")
    if _CURRENT_RATIO.search(q):
        return FactAsk("ratio", ("assets_current", "liabilities_current"), fy, "current ratio")
    if _DEBT_TO_EQUITY.search(q):
        return FactAsk("ratio", ("liabilities", "equity"), fy, "total liabilities to equity")
    if _EFFECTIVE_TAX.search(q):
        trend = bool(_TREND.search(q))
        return FactAsk("table" if trend else "ratio", ("income_tax", "pretax_income"), fy, "effective tax rate",
                       years=_years(q) if trend else 1)
    if _LIQUIDITY.search(q):
        return FactAsk("ratio", ("assets_current", "liabilities_current"), fy, "current ratio")
    if _WORKING_CAPITAL.search(q):
        trend = bool(_TREND.search(q)) or bool(_GROWTH.search(q))
        return FactAsk("table" if trend else "sum", ("assets_current", "liabilities_current"), fy,
                       "working capital (current assets less current liabilities)",
                       years=_years(q) if trend else 1, signs=(1, -1))
    if (_NET_CASH.search(q) and "net cash" in q) or "net debt" in q:
        return FactAsk("sum", ("cash", "securities_current", "debt_current", "long_term_debt"), fy,
                       "net cash (cash and marketable securities less debt)", signs=(1, 1, -1, -1))
    found = [k for k, _ in find_metrics(q)]
    if not found:
        return None
    if found == ["long_term_debt"] and _TOTAL_DEBT.search(q) and "long-term debt" not in q and "long term debt" not in q:
        return FactAsk("sum", ("debt_current", "long_term_debt"), fy, "total debt (current plus long-term)",
                       signs=(1, 1))
    if found == ["securities_current", "securities_noncurrent"]:
        return FactAsk("sum", tuple(found), fy, "marketable securities (current plus non-current)", signs=(1, 1))
    if len(found) == 2 and any(set(found) == fam for fam in _SUMMABLE) and not _FASTER.search(q) \
            and not _EXCEED.search(q):
        label = {"sales_marketing": "selling, marketing and administrative expense"}.get(found[0], "")
        return FactAsk("sum", tuple(found), fy,
                       label or " plus ".join(METRICS[k].label for k in found), signs=(1, 1))
    if len(found) >= 2:
        a, b = found[0], found[1]
        if _FASTER.search(q):
            return FactAsk("compare", (a, b), fy, f"{METRICS[a].label} vs {METRICS[b].label} growth")
        if _EXCEED.search(q):
            trend = bool(_TREND.search(q))
            return FactAsk("table" if trend else "ratio", (a, b), fy,
                           f"{METRICS[a].label} to {METRICS[b].label}", years=_years(q) if trend else 1)
        return None   # two metrics and no relation between them: not one figure
    key = found[0]
    if _TREND.search(q) and not fy:
        return FactAsk("table", (key,), fy, "", years=_years(q))
    return FactAsk("growth" if _GROWTH.search(q) else "value", (key,), fy)


def is_fact_question(question: str, names: "Optional[Iterable[str]]" = None) -> bool:
    """Whether a reported figure or simple derivation answers the question.

    With *names* (the issuer's name and ticker) the question must also be fully
    explained by the figure it asks for; see :func:`unexplained_terms`.
    """
    q = (question or "").lower()
    if not q or re.search(r"\b(?:competitors?|risks?|strategy|segments?|breakdown|break down|"
                          r"p/e|price|stock price|market cap|analyst|forecast|guidance|"
                          r"do|does|about)\b\s*[?.!]*$", q):
        # "what does X do", "tell me about X": profile questions, not figures.
        return False
    ask = parse_fact_question(question)
    if ask is None:
        return False
    return names is None or not unexplained_terms(question, ask, names)


_WORD = re.compile(r"[a-z]+")
_FORWARD = re.compile(r"\bexpect\w*|\bguidance\b|\bnext (?:\w+ )?(?:year|years|months?|quarter)\b|"
                      r"\bfuture\b|\bforecast\w*|\boutlook\b|\bplan(?:s|ned)?\b|\bwill\b|\bwould\b|\bcould\b|"
                      r"\bproject\w*|\bover the next\b|\bcommitments?\b")


def unexplained_terms(question: str, ask: FactAsk, names: Iterable[str] = ()) -> list[str]:
    """Words the asked figure does not account for: the sign it is the wrong question.

    "How much revenue comes from advertising compared with other businesses?"
    names revenue, but ``advertising`` and ``businesses`` are the question. A
    forward-looking word does the same: no reported figure is a forecast.
    """
    if ask.op == "year_end":
        return []
    q = " ".join((question or "").lower().replace("’", "'").split())
    q = re.sub(r"'s\b", "", q)
    hidden = {w for n in names for w in _WORD.findall(n.lower())}
    covered: set[str] = set()
    for key in ask.metrics:
        for w in METRICS[key].label.split():
            covered.add(w)
    for pattern in (_FCF, _MARGIN, _RND_INTENSITY, _CURRENT_RATIO, _DEBT_TO_EQUITY, _EFFECTIVE_TAX, _NET_CASH,
                    _TOTAL_DEBT, _WORKING_CAPITAL, _LIQUIDITY, _GROWTH, _TREND, _FASTER, _EXCEED):
        q = pattern.sub(" ", q)
    for _key, (s, e) in find_metrics(q):
        q = q[:s] + " " * (e - s) + q[e:]
    q = re.sub(r"\b(?:20\d{2}|fy\d{2,4})\b", " ", q)
    left = [w for w in _WORD.findall(q)
            if w not in _FILLER and w not in hidden and w not in covered and len(w) > 2]
    forward = [m.group(0) for m in _FORWARD.finditer(question.lower())]
    return list(dict.fromkeys(left + forward))
