"""Scope: which issuer a question is about, decided in one place.

AGENTS.md section 2 (company isolation): the rules that decide which issuer a
question is scoped to live here, and only here. (``query_ui.route_scope`` adds
direct answers that need no issuer, and the refusal text for ``multi_company``;
neither chooses an issuer.)

* A **pinned** subject (the issuer a session selected) is the one company the
  question is about. Another name in the question is context, never a
  co-subject, and a pin that names no known issuer **fails closed** as
  ``AMBIGUOUS``; it never falls back to name routing, which could answer for a
  different company than the one selected.
* Without a pin, the question's own words route it. Two or more named issuers
  make it ``multi_company``: retrieval is scoped to one issuer, so the caller
  refuses and says how to ask.
* Only :data:`SCOPE_SAFE_INTENTS` are answered directly inside a pinned
  session. A glossary concept is not one: "its P/E ratio" is about the pin.

``decide_scope`` returns one :class:`ScopeDecision`; before it, the same
decision came back as an ``(Intent, RoutingResult)`` pair, a bare
``RoutingResult`` or ``None``, and a ``Resolution``. The resolver is a
parameter (the :class:`~sandbox_engine.company_resolver.Resolver` port), so a
test passes an in-memory adapter instead of replacing a process-global.

Nothing here decides provenance, reads a filing or touches the network.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, NamedTuple, Optional, Protocol

from . import company_resolver
from .company_resolver import Resolution, Resolver
from .general_answer import Intent, classify_direct
from .router import (
    EntityRoute,
    RoutingResult,
    extract_temporal_filters,
    graph_has_company,
    named_companies,
    route_query,
)

__all__ = ["CompanyScope", "SCOPE_SAFE_INTENTS", "ScopeDecision", "decide_scope", "normalise_scope", "pinned_route"]

class _HasTickers(Protocol):
    def tickers(self) -> list[str]: ...


@dataclass(frozen=True)
class CompanyScope:
    """The issuer set one retrieval operation may read (AGENTS.md section 2).

    Exactly one of ``ticker`` (the normal case), ``tickers`` (an explicit
    comparison) or ``all_companies`` (a global search) is set. A search that
    takes a scope can only return rows anchored on those tickers, so company
    isolation is a property of the call, not of the caller remembering a filter.
    """

    ticker: str | None = None
    tickers: tuple[str, ...] = ()
    all_companies: bool = False

    def __post_init__(self) -> None:
        if self.ticker and self.tickers:
            raise ValueError("Specify either ticker or tickers, not both")
        if self.all_companies and (self.ticker or self.tickers):
            raise ValueError("all_companies cannot be combined with ticker/tickers")

    @property
    def is_single_company(self) -> bool:
        return self.ticker is not None

    @property
    def is_cross_company(self) -> bool:
        return bool(self.tickers)

    @property
    def is_global(self) -> bool:
        return self.all_companies

    def get_tickers(self, registry: _HasTickers | None = None) -> list[str]:
        """The tickers in scope; ``all_companies`` needs a registry to expand."""
        if self.all_companies:
            if registry is None:
                raise ValueError("a global scope needs a registry to list tickers")
            return registry.tickers()
        if self.ticker:
            return [self.ticker.upper()]
        return [t.upper() for t in self.tickers]

    def cache_key_suffix(self) -> str:
        """Suffix that keeps cache keys of different scopes apart."""
        if self.all_companies:
            return "global"
        if self.ticker:
            return self.ticker.lower()
        if self.tickers:
            return "_".join(sorted(t.lower() for t in self.tickers))
        return "none"


#: Intents that stay available inside a scoped session: they never answer for an
#: issuer, so they cannot misattribute one.
SCOPE_SAFE_INTENTS = frozenset({"greeting", "capabilities", "catalogue"})


class ScopeDecision(NamedTuple):
    #: Set when the question is answered directly, before (or without) routing.
    intent: Optional[Intent]
    #: Set whenever the question needs an issuer; ``None`` only with a direct ``intent``.
    routing: Optional[RoutingResult]
    #: Issuers the question names (empty when pinned or unresolved).
    companies: tuple[Resolution, ...] = ()
    pinned: bool = False

    @property
    def multi_company(self) -> bool:
        """Several issuers named with no pin: the question cannot be answered for one."""
        return (not self.pinned and len(self.companies) >= 2
                and self.routing is not None
                and self.routing.route in (EntityRoute.KNOWN, EntityRoute.COLD_START))


def normalise_scope(value: Any) -> Optional[str]:
    """A ticker as written by a client, or ``None`` for blank / non-string input."""
    if not isinstance(value, str):
        return None
    ticker = value.strip().lstrip("$").upper()
    return ticker if ticker and len(ticker) <= 12 and ticker.replace(".", "").replace("-", "").isalnum() else None


def pinned_route(
    query: str, kg: Any, scope_ticker: Any, resolver: Optional[Resolver] = None
) -> Optional[RoutingResult]:
    """Route *query* to the pinned issuer, or ``None`` when no pin was given (blank / non-string).

    A pin that names no known issuer is ``AMBIGUOUS`` (fails closed).
    """
    ticker = normalise_scope(scope_ticker)
    if ticker is None:
        return None
    resolver = resolver if resolver is not None else company_resolver.get_default_resolver()
    record = resolver.index.lookup_ticker(ticker)
    if record is None:
        return RoutingResult(EntityRoute.AMBIGUOUS, None, None, f"Pinned subject '{ticker}' is not a known issuer")
    temporal = extract_temporal_filters(query)
    kwargs = dict(
        entity_name=record.name,
        fiscal_year=temporal.get("fiscal_year"),
        fiscal_quarter=temporal.get("fiscal_quarter"),
        form_type=temporal.get("form_type"),
    )
    if graph_has_company(kg, ticker):
        return RoutingResult(EntityRoute.KNOWN, ticker, reason=f"Pinned subject '{ticker}' is in the knowledge graph", **kwargs)
    return RoutingResult(EntityRoute.COLD_START, ticker, reason=f"Pinned subject '{ticker}' is not in the knowledge graph", **kwargs)


def decide_scope(
    question: str, kg: Any, scope_ticker: Any = None, *, resolver: Optional[Resolver] = None
) -> ScopeDecision:
    """Decide how *question* is scoped; see the module docstring for the rules.

    ``resolver`` defaults to the process resolver, which only entry points
    should rely on; everything below them passes the one they were given.
    """
    resolver = resolver if resolver is not None else company_resolver.get_default_resolver()
    intent = classify_direct(question)
    pinned = pinned_route(question, kg, scope_ticker, resolver)
    if intent is not None and (pinned is None or intent.kind in SCOPE_SAFE_INTENTS):
        return ScopeDecision(intent, None)
    if pinned is not None:
        return ScopeDecision(None, pinned, pinned=True)
    routing = route_query(question, kg, resolver)
    companies: tuple[Resolution, ...] = ()
    if routing.route in (EntityRoute.KNOWN, EntityRoute.COLD_START):
        companies = tuple(named_companies(question, resolver))
    return ScopeDecision(None, routing, companies)
