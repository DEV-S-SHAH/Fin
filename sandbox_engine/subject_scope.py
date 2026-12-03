"""A pinned subject company.

A chat session that has selected an issuer asks "What is its operating margin?"
or "Could antitrust investigations force a change to the business model?" -- no
company name in the question. Routing used to answer "please specify a company",
and a question that named a product or a competitor ("Family of Apps", "Google
and YouTube") matched an unrelated registrant or was refused as a comparison.

``pinned_route`` is the one place that turns a *selected* ticker into a routing
result. The question's words never move the subject, so a named competitor is
context rather than a co-subject, and retrieval stays scoped to one issuer
(AGENTS.md: company isolation). Temporal filters still come from the question.

Nothing here decides provenance, reads a filing or touches the network.
"""

from __future__ import annotations

from typing import Any, Optional

from .company_resolver import CompanyResolver, get_default_resolver
from .router import (
    EntityRoute,
    RoutingResult,
    _check_db_presence,
    extract_temporal_filters,
)

__all__ = ["normalise_scope", "pinned_route"]

#: Intents that stay available inside a scoped session: they never answer for an
#: issuer, so they cannot misattribute one. A glossary concept does not stay --
#: "its P/E ratio" is a question about the pinned issuer, not a definition.
SCOPE_SAFE_INTENTS = frozenset({"greeting", "capabilities", "catalogue"})


def normalise_scope(value: Any) -> Optional[str]:
    """A ticker as written by a client, or ``None`` for blank / non-string input."""
    if not isinstance(value, str):
        return None
    ticker = value.strip().lstrip("$").upper()
    return ticker if ticker and len(ticker) <= 12 and ticker.replace(".", "").replace("-", "").isalnum() else None


def pinned_route(
    query: str, kg_connection: Any, scope_ticker: Any, resolver: Optional[CompanyResolver] = None
) -> Optional[RoutingResult]:
    """Route *query* to the pinned issuer, or ``None`` when the pin is unusable.

    ``None`` (unknown or blank ticker) tells the caller to route the question
    on its own words as before, so a bad pin degrades to the old behaviour
    instead of failing a request.
    """
    ticker = normalise_scope(scope_ticker)
    if ticker is None:
        return None
    resolver = resolver if resolver is not None else get_default_resolver()
    record = resolver.index.lookup_ticker(ticker)
    if record is None:
        return None
    temporal = extract_temporal_filters(query)
    kwargs = dict(
        entity_name=record.name,
        fiscal_year=temporal.get("fiscal_year"),
        fiscal_quarter=temporal.get("fiscal_quarter"),
        form_type=temporal.get("form_type"),
    )
    if _check_db_presence(kg_connection, ticker):
        return RoutingResult(EntityRoute.KNOWN, ticker, reason=f"Pinned subject '{ticker}' is in the knowledge graph", **kwargs)
    return RoutingResult(EntityRoute.COLD_START, ticker, reason=f"Pinned subject '{ticker}' is not in the knowledge graph", **kwargs)
