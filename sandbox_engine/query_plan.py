"""The query plan: what a question asks, as a closed, validated structure.

Replaces the binary known / cold-start decision as the *shape* of a question.
A plan names the issuers (each with its CIK), the canonical metrics, the fiscal
periods and the intent; :mod:`sandbox_engine.hybrid_retrieval` runs its three
retrieval paths from it. Whether an issuer is in the graph is a property of the
issuer, decided per issuer by the engine, not of the question.

* **Schema-constrained.** A :class:`QueryPlan` refuses anything outside its
  vocabulary: metric keys must be in :data:`xbrl_metrics.METRICS` (or a derived
  ratio), the intent is one of four, a fiscal period is ``FY`` or ``Q1``-``Q4``,
  every issuer carries a 10-digit CIK. :meth:`QueryPlan.from_dict` applies the
  same checks to a plan that came from anywhere else (a model, a client), so a
  non-deterministic planner can be swapped in without widening what retrieval
  accepts.
* **Deterministic.** :func:`plan_query` is regexes and the company directory.
  No model, no network.
* **Fiscal periods are labels, not dates.** "FY2025" is the issuer's own fiscal
  year 2025 (AAPL ends in September); the engine matches it against the stored
  ``fiscal_year`` of each fact, which was set from that issuer's own calendar.
  Nothing here assumes a December year end.

Issuer resolution reuses :func:`scope.decide_scope`'s rules through the router's
``named_companies``; a pinned session issuer overrides the question's names
(company isolation, AGENTS.md section 2).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Optional

from .company_resolver import Resolver, get_default_resolver
from .derived_metrics import RATIOS
from .question_cues import CAUSAL as _SHARED_CAUSAL
from .router import extract_temporal_filters, named_companies
from .xbrl_metrics import METRICS, find_metrics

__all__ = [
    "Issuer",
    "Period",
    "PlanError",
    "QueryIntent",
    "QueryPlan",
    "plan_query",
]

_YEAR_RE = re.compile(r"\b(?:fy\s?)?(19[9]\d|20\d{2})\b", re.I)
_QUARTER_RE = re.compile(r"\bq([1-4])\b", re.I)
_PERIODS = frozenset({"FY", "Q1", "Q2", "Q3", "Q4"})
#: Derived metrics a question can name by words (the ratios of ``derived_metrics``).
_RATIO_WORDS: dict[str, re.Pattern[str]] = {
    "gross_margin": re.compile(r"gross margins?"),
    "operating_margin": re.compile(r"operating margins?"),
    "net_margin": re.compile(r"(?:net|profit) margins?"),
    "current_ratio": re.compile(r"current ratio"),
    "debt_to_equity": re.compile(r"debt[- ]to[- ]equity"),
}
_KNOWN_METRICS = frozenset(METRICS) | frozenset(RATIOS)

_SCREENING = re.compile(
    r"\bwhich (?:compan|issuer|stock|firm)|\bwhat compan|\b(?:highest|lowest|largest|smallest|biggest|best|worst)\b"
    r"|\brank(?:ed|ing)?\b|\btop \d+|\ball (?:the )?companies\b|\bscreen\b|\bacross (?:all|every)\b", re.I)
_CAUSAL = re.compile(
    r"\bwhy\b|\bwhat (?:caused|drove|led to|explains?)\b|\bdrivers?\b|\bbecause\b|\breasons?\b"
    r"|\bdue to\b|\bexplain\b|\bwhat(?:'s| is| was) behind\b|\bhow did\b[^?]{0,60}\b(?:affect|impact)", re.I)


class PlanError(ValueError):
    """A plan, or a field of one, is outside the planner's vocabulary."""


class QueryIntent(str, Enum):
    LOOKUP = "lookup"
    COMPARISON = "comparison"
    CAUSAL = "causal"
    SCREENING = "screening"


@dataclass(frozen=True)
class Issuer:
    """One issuer a plan may read: ``(ticker, CIK)`` is the company's identity."""

    ticker: str
    cik: str
    name: str = ""

    def __post_init__(self) -> None:
        ticker = (self.ticker or "").strip().upper()
        cik = str(self.cik or "").strip()
        if not ticker:
            raise PlanError("an issuer needs a ticker")
        if not cik.isdigit() or int(cik) == 0 or len(cik) > 10:
            raise PlanError(f"{ticker}: not a CIK: {self.cik!r}")
        object.__setattr__(self, "ticker", ticker)
        object.__setattr__(self, "cik", cik.zfill(10))


@dataclass(frozen=True)
class Period:
    """A fiscal period on the *issuer's own* calendar. ``None`` fields are 'any'."""

    fiscal_year: Optional[int] = None
    fiscal_period: Optional[str] = None

    def __post_init__(self) -> None:
        if self.fiscal_year is not None and not 1990 <= int(self.fiscal_year) <= 2100:
            raise PlanError(f"fiscal year out of range: {self.fiscal_year!r}")
        if self.fiscal_period is not None and self.fiscal_period not in _PERIODS:
            raise PlanError(f"fiscal period must be one of {sorted(_PERIODS)}, not {self.fiscal_period!r}")

    @property
    def label(self) -> str:
        return " ".join(
            bit for bit in (f"FY{self.fiscal_year}" if self.fiscal_year else "", self.fiscal_period or "") if bit
        ) or "latest"


@dataclass(frozen=True)
class QueryPlan:
    question: str
    intent: QueryIntent
    issuers: tuple[Issuer, ...] = ()
    metrics: tuple[str, ...] = ()
    periods: tuple[Period, ...] = ()
    form_type: Optional[str] = None
    #: The question asks for a live quote (an ``EXTERNAL`` figure, never mixed with filed ones).
    wants_quote: bool = False
    #: Words of the question to rank narrative by (the question itself, kept as written).
    text: str = field(default="")

    def __post_init__(self) -> None:
        object.__setattr__(self, "intent", QueryIntent(self.intent))
        unknown = [m for m in self.metrics if m not in _KNOWN_METRICS]
        if unknown:
            raise PlanError(f"unknown metric(s): {unknown}")
        ciks = [i.cik for i in self.issuers]
        tickers = [i.ticker for i in self.issuers]
        if len(set(ciks)) != len(ciks) or len(set(tickers)) != len(tickers):
            raise PlanError("an issuer appears twice in one plan")
        if self.intent is QueryIntent.COMPARISON and len(self.issuers) < 2 and len(self.periods) < 2:
            raise PlanError("a comparison needs two issuers or two periods")
        if self.intent is not QueryIntent.SCREENING and not self.issuers:
            raise PlanError(f"a {self.intent.value} plan needs at least one issuer")

    @property
    def ciks(self) -> tuple[str, ...]:
        return tuple(i.cik for i in self.issuers)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "QueryPlan":
        """Validate a plan from outside (a model, a client). Unknown keys are refused."""
        allowed = {"question", "intent", "issuers", "metrics", "periods", "form_type", "wants_quote", "text"}
        extra = set(data) - allowed
        if extra:
            raise PlanError(f"unknown plan field(s): {sorted(extra)}")
        try:
            return cls(
                question=str(data.get("question", "")),
                intent=QueryIntent(data.get("intent", "")),
                issuers=tuple(Issuer(**dict(i)) for i in data.get("issuers", ())),
                metrics=tuple(str(m) for m in data.get("metrics", ())),
                periods=tuple(Period(**dict(p)) for p in data.get("periods", ())),
                form_type=data.get("form_type"),
                wants_quote=bool(data.get("wants_quote", False)),
                text=str(data.get("text", "")),
            )
        except (TypeError, ValueError) as exc:
            if isinstance(exc, PlanError):
                raise
            raise PlanError(str(exc)) from exc


def _metrics(question: str) -> tuple[str, ...]:
    low = question.lower()
    found: list[tuple[int, str]] = [(span[0], key) for key, span in find_metrics(low)]
    ratios = [(m.start(), key) for key, rx in _RATIO_WORDS.items() if (m := rx.search(low))]
    if ratios:
        # "gross margin" must not also read as the "gross profit" it contains.
        covered = [(m.start(), m.end()) for rx in _RATIO_WORDS.values() if (m := rx.search(low))]
        found = [(p, k) for p, k in found if not any(s <= p < e for s, e in covered)]
    ordered = sorted(found + ratios)
    return tuple(dict.fromkeys(key for _, key in ordered))


def _periods(question: str) -> tuple[Period, ...]:
    years = list(dict.fromkeys(int(y) for y in _YEAR_RE.findall(question)))
    quarters = list(dict.fromkeys(f"Q{q}" for q in _QUARTER_RE.findall(question)))
    quarter = quarters[0] if len(quarters) == 1 else None
    if not years:
        return (Period(None, quarter),) if quarter else ()
    return tuple(Period(y, quarter or ("FY" if re.search(r"\bfy\s?\d|fiscal|annual|full[- ]year", question, re.I) else None))
                 for y in years)


def _intent(question: str, issuers: int, periods: int) -> QueryIntent:
    if issuers == 0 or (issuers != 1 and _SCREENING.search(question)):
        return QueryIntent.SCREENING
    if _CAUSAL.search(question) or _SHARED_CAUSAL.search(question):
        return QueryIntent.CAUSAL
    if issuers >= 2 or periods >= 2:
        return QueryIntent.COMPARISON
    return QueryIntent.LOOKUP


def plan_query(
    question: str,
    *,
    pinned_ticker: Optional[str] = None,
    resolver: Optional[Resolver] = None,
) -> QueryPlan:
    """The plan for *question*.

    A pinned ticker is the one issuer, whatever else the question names. An
    issuer SEC lists without a CIK cannot be scoped by CIK and is left out
    rather than guessed. No issuer named means a screening plan over the graph.
    """
    resolver = resolver if resolver is not None else get_default_resolver()
    issuers: list[Issuer] = []
    if pinned_ticker:
        record = resolver.index.lookup_ticker(pinned_ticker)
        if record is not None and record.cik:
            issuers.append(Issuer(pinned_ticker, record.cik, record.name))
    else:
        for res in named_companies(question, resolver):
            company = res.company
            if res.ticker and company is not None and company.cik:
                issuers.append(Issuer(res.ticker, company.cik, company.name))
    periods = _periods(question)
    from . import market_data

    explicit = extract_temporal_filters(question)
    return QueryPlan(
        question=question,
        intent=_intent(question, len(issuers), len(periods)),
        issuers=tuple(issuers),
        metrics=_metrics(question),
        periods=periods,
        form_type=explicit.get("form_type"),
        wants_quote=market_data.market_kind(question) == "price",
        text=question,
    )
