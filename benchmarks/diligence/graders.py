"""Three graders over one captured payload: extraction, display, fulfilment.

* **extraction**  -- was the evidence the engine pulled in fit to answer from?
                     (right issuer, cited, dated, enough of it, on topic)
* **display**     -- is what the reader sees whole and legible? (no leaked
                     router text, no dangling citation, no truncation, a GAP
                     that names what and where)
* **fulfilment**  -- does the answer address *this* question? (outcome class,
                     metric / qualifier fit, periods for a trend, parts covered)

Each returns a ``Grade`` with a 0..1 score and the ``flags`` that explain it.
Flags are the contract with ``report``: they are stable identifiers, one per
failure class.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .bank import Question
from .kinds import Kind, classify

# --------------------------------------------------------------------------- flags
NO_SUBJECT = "deflected:no-company-named"
WRONG_ENTITY = "wrong-entity"
MULTI_COMPANY = "refused:several-companies"
GENERAL_ROUTE = "deflected:general-finance-route"
GAP_UNNAMED = "gap:no-source-named"
GAP_HONEST = "gap:honest"
METRIC_MISMATCH = "wrong-metric"
OFF_TOPIC = "off-topic"
NO_FIGURE = "no-figure-in-answer"
ONE_PERIOD = "trend-with-one-period"
PARTS_MISSED = "parts-not-covered"
DUPLICATE = "same-answer-as-another-question"
NO_EVIDENCE = "no-evidence"
FOREIGN_EVIDENCE = "evidence-from-other-issuer"
NO_CITATION = "answer-uncited"
DANGLING_CITE = "citation-without-source"
ROUTER_TEXT = "router-message-shown"
TRUNCATED = "truncated"
SHORT = "answer-too-thin"
ERROR = "engine-error"

# ------------------------------------------------------------------------ vocabulary
_STOP = frozenset("""a an and are as at be been by can could do does for from has have how if in into is it its
of on or over than that the their there they this to was were what when where which who whom why will with would
about all any each more most much many other out per so some such then these those up very meta company
companies firm business year years annual fiscal currently current being spent spend spending hold holds
growing grow growth consistently increasing decreasing improving deteriorating declining faster slower
compared compare year-over-year over last past upward downward rising falling better worse""".split())
_NOT_DISCRIMINATING = frozenset("""total amount number level size rate good strong significant important main
biggest large largest new next future""".split())

#: Mutually exclusive qualifiers: a question asking for one, answered with another, is the wrong metric.
_QUALIFIERS: tuple[frozenset[str], ...] = (
    frozenset({"gross", "operating", "net", "ebitda", "free", "pretax"}),
    frozenset({"current", "noncurrent", "total"}),
)
#: Wording that means the same qualifier, folded before comparing.
_QUALIFIER_ALIASES = (
    (re.compile(r"short[- ]term"), "current"),
    (re.compile(r"long[- ]term|non[- ]?current"), "noncurrent"),
)
#: A question and a filing name one thing two ways.
_ALIASES = (
    (re.compile(r"\bstock[- ]based\b"), "share-based"),
    (re.compile(r"\bbuybacks?\b"), "repurchase"),
    (re.compile(r"\bdata centres?\b"), "data center"),
    (re.compile(r"\b(?:users|people)\b"), "people"),
)
_ROUTER_LEAKS = re.compile(
    r"please specify a valid company|no clear entity|this looks like a general finance question|"
    r"no language model was available", re.I)
_CITE = re.compile(r"\[E\d+\]")
_FIGURE = re.compile(r"[$€£]\s?\d|\b\d[\d,]*(?:\.\d+)?\s?(?:%|percent|billion|million|thousand|bn|m\b)|\b\d{1,3}(?:,\d{3})+\b")
_YEAR = re.compile(r"\b(?:FY\s?)?(20\d{2})\b")


@dataclass
class Grade:
    score: float
    flags: list[str] = field(default_factory=list)
    note: str = ""


def _text(payload: dict[str, Any]) -> str:
    return " ".join(str(payload.get("text") or "").split())


def _fold(text: str) -> str:
    text = text.lower()
    for rx, rep in _ALIASES:
        text = rx.sub(rep, text)
    return text


def _terms(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z][a-z\-]{2,}", _fold(text)):
        if w in _STOP or w in _NOT_DISCRIMINATING:
            continue
        out.add(w[:-1] if w.endswith("s") and not w.endswith("ss") else w)
    return out


def is_gap(payload: dict[str, Any]) -> bool:
    t = _text(payload)
    return bool(payload.get("gap")) or t.startswith("**GAP") or payload.get("verdict") == "REFUSED"


def _lead(payload: dict[str, Any], n: int = 700) -> str:
    return _text(payload)[:n]


# ----------------------------------------------------------------------- extraction
def grade_extraction(payload: dict[str, Any], ticker: str) -> Grade:
    """Evidence supply: present, from the right issuer, cited, dated, on topic."""
    if is_gap(payload) and not payload.get("sources"):
        # Nothing was usable. Whether that is honest is fulfilment's call; for
        # extraction it is simply "no evidence reached the answer".
        return Grade(0.0, [NO_EVIDENCE])
    sources = payload.get("sources") or []
    flags: list[str] = []
    if not sources:
        return Grade(0.0, [NO_EVIDENCE])
    foreign = [s for s in sources if str(s.get("ticker") or "").upper() not in ("", ticker.upper())]
    if foreign:
        flags.append(FOREIGN_EVIDENCE)
    dated = sum(1 for s in sources if s.get("filing_date") or s.get("period_end"))
    cited = sum(1 for s in sources if s.get("cite") or s.get("url"))
    score = 1.0
    if foreign:
        score -= 0.6
    score -= 0.2 * (1 - dated / len(sources))
    score -= 0.2 * (1 - cited / len(sources))
    return Grade(max(score, 0.0), flags)


# -------------------------------------------------------------------------- display
def grade_display(payload: dict[str, Any], error: str = "") -> Grade:
    if error:
        return Grade(0.0, [ERROR], error)
    text = _text(payload)
    if not text:
        return Grade(0.0, [SHORT], "empty answer")
    flags: list[str] = []
    score = 1.0
    if _ROUTER_LEAKS.search(text):
        flags.append(ROUTER_TEXT)
        score -= 0.6
    tags = set(_CITE.findall(text))
    tag_map = payload.get("tag_map") or {}
    gap = is_gap(payload)
    if not gap and not tags and not payload.get("provenance_mix", {}).get("GAP"):
        flags.append(NO_CITATION)
        score -= 0.3
    if any(t.strip("[]") not in tag_map for t in tags):
        flags.append(DANGLING_CITE)
        score -= 0.3
    if text.rstrip()[-1:] not in ".?!)\"'*]%`" and len(text) > 120 and not text.rstrip().endswith("…"):
        flags.append(TRUNCATED)
        score -= 0.2
    if len(text) < 25:
        flags.append(SHORT)
        score -= 0.4
    if gap and not re.search(r"where (?:this|it) (?:would|could|can) be|ask again|would be found|"
                             r"not in (?:the|this)|needs?|requires?|form|filing|proxy|market data", text, re.I):
        flags.append(GAP_UNNAMED)
        score -= 0.3
    return Grade(max(score, 0.0), flags)


# ------------------------------------------------------------------------ fulfilment
def _qualifier_conflict(question: str, answer_lead: str) -> bool:
    q, a = question.lower(), answer_lead.lower()
    for rx, rep in _QUALIFIER_ALIASES:
        q, a = rx.sub(rep, q), rx.sub(rep, a)
    for fam in _QUALIFIERS:
        asked = {w for w in fam if re.search(rf"\b{re.escape(w)}\b", q)}
        given = {w for w in fam if re.search(rf"\b{re.escape(w)}\b", a)}
        if asked and given and not (asked & given):
            return True
    return False


def _enumerated_parts(question: str) -> list[str]:
    """Capitalised items of an "A, B and C" list: the parts the answer should each touch."""
    m = re.search(r"((?:[A-Z][\w&]+(?:,\s*)?)+(?:\s+(?:and|or)\s+[A-Z][\w&]+))", question)
    if not m:
        return []
    return [p for p in re.split(r",|\band\b|\bor\b", m.group(1)) if p.strip()]


def grade_fulfilment(payload: dict[str, Any], question: Question, ticker: str,
                     kind: Kind | None = None, error: str = "") -> Grade:
    kind = kind or classify(question.text)
    if error:
        return Grade(0.0, [ERROR], error)
    text = _text(payload)
    route = payload.get("route")
    got = str(payload.get("ticker") or "").upper()
    if _ROUTER_LEAKS.search(text) and route in (None, "AMBIGUOUS", "GENERAL"):
        flag = GENERAL_ROUTE if route == "GENERAL" else NO_SUBJECT
        return Grade(0.0, [flag])
    if route == "AMBIGUOUS" and "spans several companies" in text:
        return Grade(0.0, [MULTI_COMPANY])
    if route == "PROFILE" or (got and got != ticker.upper()):
        return Grade(0.0, [WRONG_ENTITY], f"answered for {got or route}")
    if route == "AMBIGUOUS":
        return Grade(0.0, [WRONG_ENTITY], "routed to another registrant or none")
    if is_gap(payload):
        # An honest GAP is better than a wrong answer but it is not fulfilment.
        return Grade(0.2, [GAP_HONEST])

    flags: list[str] = []
    score = 1.0
    lead = _lead(payload)
    if _qualifier_conflict(question.text, lead):
        flags.append(METRIC_MISMATCH)
        score = 0.0
    want, have = _terms(question.text), _terms(lead + " " + " ".join(
        str(s.get("quote") or "") for s in (payload.get("sources") or [])))
    if want:
        cover = len(want & have) / len(want)
        if cover < 0.34 and METRIC_MISMATCH not in flags:
            flags.append(OFF_TOPIC)
            score = min(score, 0.25)
        elif cover < 0.5:
            score = min(score, 0.6)
    if kind in (Kind.FIGURE, Kind.MARKET) and not _FIGURE.search(text) and METRIC_MISMATCH not in flags:
        flags.append(NO_FIGURE)
        score = min(score, 0.4)
    if kind is Kind.TREND:
        years = set(_YEAR.findall(text))
        # A growth rate or a prior-period comparison already spans two periods.
        spans_two = re.search(r"compared with|versus|from \$|prior year|previous|\) ÷ |increased|decreased|"
                              r"grew|fell|up \d|down \d", text, re.I)
        if len(years) < 2 and not spans_two:
            flags.append(ONE_PERIOD)
            score = min(score, 0.5)
    parts = _enumerated_parts(question.text)
    if len(parts) >= 2:
        hit = sum(1 for p in parts if p.strip().lower() in text.lower())
        if hit < len(parts):
            flags.append(PARTS_MISSED)
            score = min(score, 0.6)
    return Grade(score, flags)


def mark_duplicates(grades: dict[int, Grade], payloads: dict[int, dict[str, Any]]) -> None:
    """Questions answered by the identical passage: retrieval ignored what was asked."""
    seen: dict[str, int] = {}
    for n in sorted(payloads):
        p = payloads[n]
        if is_gap(p) or n not in grades:
            continue
        key = " ".join(sorted(set(_CITE.sub("", _text(p)).split())))[:400]
        first = seen.setdefault(key, n)
        if first != n:
            g = grades[n]
            if DUPLICATE not in g.flags:
                g.flags.append(DUPLICATE)
                g.score = min(g.score, 0.3)
