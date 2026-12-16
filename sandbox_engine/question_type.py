"""Rules-first question-type classifier.

``router.py`` decides *which company* a question is about (``EntityRoute``).
This module decides *what kind of question* it is, so each kind can use the
retrieval strategy that suits it (ADR 0005, ticket ``05-question-type-router``).

Two hard limits, from AGENTS.md section 2:

* A question type picks a **strategy**, never a company and never a provenance
  tag. Provenance stays assigned by retrieval code.
* ``MARKET_DATA`` is decided by rule: a quote, market cap or forecast question
  is never answered as ``STATED``. What happens next is ``market_data.py``'s
  job (a quote is ``EXTERNAL``/QUALIFIED; market cap and forecasts are refused),
  so this module only names the strategy and reuses its ``market_kind`` test.

Pure functions, no database and no model call. Anything the rules cannot place
is ``OTHER``; only that residue may later be sent to an LLM classifier.
"""

from __future__ import annotations

import contextlib
import contextvars
import re
from datetime import date
from enum import Enum
from typing import Any, Iterator, NamedTuple

from .question_cues import CAUSAL, RELATION, RISK


class QuestionType(str, Enum):
    GENERAL = "general"
    FIGURE = "figure"
    CROSS_COMPANY = "cross_company"
    CORPUS_EVENT = "corpus_event"
    STRUCTURAL = "structural"
    NARRATIVE = "narrative"
    RELATIONSHIP = "relationship"
    MANAGEMENT_COMMENTARY = "management_commentary"
    CHANGE_OVER_TIME = "change_over_time"
    MARKET_DATA = "market_data"
    OTHER = "other"


class Strategy(str, Enum):
    DIRECT_ANSWER = "direct_answer"
    FACT_RESOLVER = "fact_resolver"
    PER_ISSUER_RESOLVE = "per_issuer_resolve"
    GRAPH_QUERY = "graph_query"
    GRAPH_SEEDED_CHUNKS = "graph_seeded_chunks"
    TRAVERSAL = "traversal"
    CROSS_DOCUMENT_TRAVERSAL = "cross_document_traversal"
    MARKET_DATA = "market_data"
    MODEL_FALLBACK = "model_fallback"


class QuestionPlan(NamedTuple):
    type: QuestionType
    strategy: Strategy
    reason: str
    #: Issuers the router named, set by :func:`decide`; empty from ``classify_question``.
    companies: tuple[Any, ...] = ()

    @property
    def company_count(self) -> int:
        return len(self.companies)


#: Strategy per type. ``MANAGEMENT_COMMENTARY`` has no ingested source today
#: (no free US transcript feed, ticket 01), so retrieval must answer GAP when
#: the issuer has no such document; it never invents one.
STRATEGY: dict[QuestionType, Strategy] = {
    QuestionType.GENERAL: Strategy.DIRECT_ANSWER,
    QuestionType.FIGURE: Strategy.FACT_RESOLVER,
    QuestionType.CROSS_COMPANY: Strategy.PER_ISSUER_RESOLVE,
    QuestionType.CORPUS_EVENT: Strategy.GRAPH_QUERY,
    QuestionType.STRUCTURAL: Strategy.GRAPH_QUERY,
    QuestionType.NARRATIVE: Strategy.GRAPH_SEEDED_CHUNKS,
    QuestionType.RELATIONSHIP: Strategy.TRAVERSAL,
    QuestionType.MANAGEMENT_COMMENTARY: Strategy.GRAPH_SEEDED_CHUNKS,
    QuestionType.CHANGE_OVER_TIME: Strategy.CROSS_DOCUMENT_TRAVERSAL,
    QuestionType.MARKET_DATA: Strategy.MARKET_DATA,
    QuestionType.OTHER: Strategy.MODEL_FALLBACK,
}

_I = re.I

# Things that live outside the filings: prices, forecasts, advice.
_MARKET = re.compile(
    r"\b(stock|share) price\b|\bmarket (cap|capitali[sz]ation|share)\b|\bprice target\b"
    r"|\b(52|fifty)[- ]week\b|\bP/?E ratio\b|\bshould i (buy|sell|invest)\b|\bbuy or sell\b"
    r"|\bgood (time|moment) to (buy|sell|invest)\b|\bgood (buy|investment)\b|\bworth (buying|investing)\b"
    r"|\b(will|going to) (the )?(stock|shares?|price|revenue|dividend|earnings)\b"
    r"|\bnext (year|quarter)'?s? (dividend|revenue|earnings|eps)\b|\bforecast\b|\bpredict"
    r"|\bwill\b[^?]*\bnext (fiscal )?(year|quarter|month)\b"
    r"|\bwill\b[^?]*\b(stock|shares?|share price)\b[^?]*\b(go|rise|fall|drop|climb|increase|decrease|reach|hit|up|down)\b"
    r"|\bguidance\b[^?]*\bnext (fiscal )?(year|quarter)\b|\bnext (fiscal )?(year|quarter)'?s? guidance\b"
    r"|\bnext earnings\b|\bearnings date\b|\bwhen (will|is|does)\b[^?]*\breport\b[^?]*\bnext\b"
    r"|\banalyst(s)?\b|\bconsensus\b|\btrading at\b|\bundervalued\b|\bovervalued\b",
    _I,
)
# "How many 8-Ks", "which filing reported", "list the filings".
_OF_ISSUER = r"(?:of\s+)?(?:[\w.&-]+['\u2019]s\s+)?"  # "of Microsoft's "
_CORPUS = re.compile(
    r"\bhow many " + _OF_ISSUER + r"(8-?ks?|10-?[kq]s?|filings?|proxy|proxies|form [345]s?)\b"
    r"|\bwhich " + _OF_ISSUER + r"(8-?k|10-?[kq]|filing|form [345]|exhibit)s?\b.*\b(report|disclos|announc|file|concern)"
    r"|\bwhich " + _OF_ISSUER + r"(8-?k|filing)s?\b|\bwhich form types\b|\bform types\b.*\b(present|in)\b"
    r"|\b(list|show) (all |the )?(8-?ks?|filings?|10-?[kq]s?)\b"
    r"|\bwhen (was|did) .*\b(8-?k|10-?[kq]|filing|proxy)\b.*\b(filed|file)\b"
    r"|\bwhen (was|did|is)\b.*\b(file|filed)\b.*\b(8-?k|10-?[kq]|filing|proxy)\b"
    r"|\blatest (8-?k|10-?[kq]|filing|proxy)\b|\bfiled (an? )?8-?k\b",
    _I,
)
# "Which item holds risk factors", "what sections does the 10-K have".
_STRUCTURE = re.compile(
    r"\bwhich (item|part|section) (of the \S+ )?(holds|contains|covers|has|discusses)\b"
    r"|\bwhat (items?|sections?|parts?) (does|do|are in|is in)\b"
    r"|\bwhere (in the (10-?k|10-?q|filing|proxy)) (is|are|does)\b|\btable of contents\b"
    r"|\bwhich (10-?[kq] )?(item|part|section)\b|\b(10-?[kq]|filing) item \d|\bitem \d+[a-c]?\b.*\b(title|contain|hold)"
    r"|\btitle of\b.*\bitem\b|\b(include|have|contain)s? (a|an|any) .*\b(item|section)\b"
    r"|\bsection for\b|\bhow many (financial statement )?sections\b",
    _I,
)
_COMMENTARY = re.compile(
    r"\b(earnings call|conference call|call transcript|transcript|management (said|say|says|discuss|comment|expects|outlook)"
    r"|what did (management|the (ceo|cfo))|prepared remarks|q&a session|board (meeting|minutes)|guidance)\b",
    _I,
)
_RELATION = re.compile(
    r"\b(supplier|suppliers|customers?|competitors?|subsidiar(y|ies)|partners?|depend(s|ent)? on|relies? on"
    r"|acquired|acquisitions?|owns?|owned by|who (does|are|is)|connected to|related[- ]party|board members?|directors?"
    r"|executives?|officers?|causal layer|rivals?)\b",
    _I,
)
# What the shared cues add: "relationship with TSMC", "supply chain", "partnership".
_RELATION_CUES = RELATION
_CHANGE = re.compile(
    r"\b(change[sd]?|changing|evolv\w+|compared (to|with) (the )?(prior|previous|last)|since the|after the|before the"
    r"|restat\w+|amend\w+|over time|trend|add(ed)?|remov(ed)?|new risk|disappear\w*)\b",
    _I,
)
_NARRATIVE = re.compile(
    r"\b(risk|risks|why|explain|describe|discuss|disclos\w+|mention\w*|cite[sd]?|strategy|legal proceedings?"
    r"|going concern|litigation|material weakness|competition|cybersecurity|climate|ai\b)",
    _I,
)
_FIGURE = re.compile(
    r"\b(revenues?|net (sales|income|loss)|sales|eps|earnings per share|margin|operating (income|expenses?|cash)"
    r"|cash flow|free cash flow|capex|capital expenditures?|r&d|research and development|assets|liabilities|debt"
    r"|equity|dividends?|buybacks?|repurchases?|shares outstanding|headcount|employees|cash|inventory|goodwill"
    r"|gross profit|operating profit|current ratio|net interest income|ebitda|tax(es)?|interest (income|expense)|(quarterly )?results)\b|\bhow much\b|\bhow many (shares|employees)\b",
    _I,
)
# "Does the 10-K cite/disclose/mention ...": asks what a document says, even when
# the topic is a supplier or a customer.
_DISCLOSURE = re.compile(r"^\s*(does|do|did|is|are)\b.*\b(cite[sd]?|disclos\w+|mention\w*|describ\w+|risk factors?)\b", _I)
_NAMES_PARTIES = re.compile(r"\b(?:who|whom|which|list|name)\b", _I)
_YEAR = re.compile(r"\b(20\d{2})\b")
_FIGURE_FRAME = re.compile(r"\b(what (was|were|is|are)|what did .{0,40}\breport|how much|how many|total|fy\s?\d{2,4}|20\d{2}|q[1-4])\b", _I)


def classify_question(question: str, *, company_count: int = 1) -> QuestionPlan:
    """Return the question type and its retrieval strategy.

    ``company_count`` is how many distinct issuers the router named; two or
    more makes a figure or relationship question ``CROSS_COMPANY``. Order
    matters: refusal first, so a forecast is never routed to a fact lookup.
    """
    q = (question or "").strip()
    if not q:
        return _plan(QuestionType.OTHER, "empty question")

    if _is_market(q):
        return _plan(QuestionType.MARKET_DATA, "price, forecast, consensus or advice is not in the filings")

    # Imported lazily: general_answer pulls in the concept glossary.
    from .general_answer import classify_direct

    if classify_direct(q) is not None:
        return _plan(QuestionType.GENERAL, "answerable without a company's filings")

    if _STRUCTURE.search(q):
        return _plan(QuestionType.STRUCTURAL, "which section holds what is a graph query over Section nodes")
    if _CORPUS.search(q):
        return _plan(QuestionType.CORPUS_EVENT, "counts or lists of filings and events are exact graph queries")
    if _COMMENTARY.search(q):
        return _plan(QuestionType.MANAGEMENT_COMMENTARY, "spoken or board material; GAP if none is ingested")

    has_figure_word = bool(_FIGURE.search(q))
    has_figure = has_figure_word and bool(_FIGURE_FRAME.search(q))
    if company_count >= 2 and (has_figure_word or _RELATION.search(q)):
        return _plan(QuestionType.CROSS_COMPANY, "several issuers: resolve each in isolation, compare in code")
    wants_text = bool(CAUSAL.search(q) or RISK.search(q))
    relational = bool(_RELATION.search(q) or _RELATION_CUES.search(q))
    if relational and RISK.search(q) and not _NAMES_PARTIES.search(q):
        relational = False   # "how does Apple manage supply chain risk": the risk text, not a list of parties
    if wants_text and has_figure_word and not relational and not _DISCLOSURE.search(q):
        # "Why did operating margin fall in 2023?" names a metric and a year, but it asks for the reason:
        # the filing's text answers it, so a figure lookup (which would drop the "why") must not.
        return _plan(QuestionType.NARRATIVE, "asks why or about a risk; the numbers it names do not make it a lookup")
    if _CHANGE.search(q) and (_NARRATIVE.search(q) or relational):
        return _plan(QuestionType.CHANGE_OVER_TIME, "needs links between documents of one issuer")
    if _DISCLOSURE.search(q):
        return _plan(QuestionType.NARRATIVE, "asks what a document states; retrieve chunks seeded by the graph")
    if relational:
        return _plan(QuestionType.RELATIONSHIP, "neighbourhood of the seed ticker")
    if has_figure:
        return _plan(QuestionType.FIGURE, "a reported figure or a derivation from reported figures")
    if _NARRATIVE.search(q) or wants_text:
        return _plan(QuestionType.NARRATIVE, "text the filing states; retrieve chunks seeded by the graph")
    return _plan(QuestionType.OTHER, "no rule matched")


def _is_market(q: str) -> bool:
    from .market_data import market_kind  # one definition of "market question"

    return market_kind(q) is not None or _asks_future(q) or bool(_MARKET.search(q))


def _asks_future(q: str) -> bool:
    """"What will X pay in fiscal 2027": a ``will`` question about a year not yet over."""
    if not re.search(r"\bwill\b", q, _I):
        return False
    return any(int(y) > date.today().year for y in _YEAR.findall(q))


def _plan(t: QuestionType, reason: str) -> QuestionPlan:
    return QuestionPlan(t, STRATEGY[t], reason)


# --------------------------------------------------------------------------
# The decision: one answer per request
# --------------------------------------------------------------------------

#: Decisions made in the current request, by question. ``None`` outside a
#: :func:`request_scope`, where nothing is cached so a long-lived thread never
#: serves a stale decision.
_REQUEST: "contextvars.ContextVar[dict[str, QuestionPlan] | None]" = contextvars.ContextVar(
    "question_decisions", default=None)


@contextlib.contextmanager
def request_scope() -> Iterator[None]:
    """Make :func:`decide` compute once per question for the length of one request.

    Re-entrant: a scope opened inside another (the stream handler around
    ``ask_rag``) joins it, so the two share one cache.
    """
    if _REQUEST.get() is not None:
        yield
        return
    token = _REQUEST.set({})
    try:
        yield
    finally:
        _REQUEST.reset(token)


def decide(question: str) -> QuestionPlan:
    """The one question-type decision that routing, the ask path and telemetry share.

    Names the issuers (one resolver lookup) and classifies with that count.
    Raises when either step fails: a caller that cannot classify must say so,
    because "no type" silently turns off every answer that depends on one.
    """
    cache = _REQUEST.get()
    if cache is not None and question in cache:
        return cache[question]
    from .router import named_companies  # lazy: router does not import this module

    names = tuple(named_companies(question))
    plan = classify_question(question, company_count=max(1, len(names)))._replace(companies=names)
    if cache is not None:
        cache[question] = plan
    return plan
