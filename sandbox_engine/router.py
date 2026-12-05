"""Discriminated entity router for Cold-Start JIT Graph RAG.

Decouples query routing from question synthesis. Routes queries to:
- KNOWN: Entity is present in the knowledge graph.
- COLD_START: Entity identified from query but not indexed in the knowledge graph.
- AMBIGUOUS: No clear entity could be identified, or several companies fit and
  the caller must pick (``RoutingResult.candidates``). Never falls back to
  default tickers.

Company names resolve against SEC's full ``company_tickers.json`` through
:mod:`sandbox_engine.company_resolver`; there is no hand-kept alias table.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Any, NamedTuple, Optional

from .company_resolver import (
    AMBIGUOUS,
    FINANCIAL_STOP_WORDS,
    FORM_PLURAL_RE,
    KIND_PRIVATE_UNLISTED,
    KIND_UNLISTED_FILER,
    RESOLVED,
    CompanyResolver,
    Resolution,
    get_default_resolver,
)


class EntityRoute(Enum):
    KNOWN = "KNOWN"
    COLD_START = "COLD_START"
    AMBIGUOUS = "AMBIGUOUS"


class RoutingResult(NamedTuple):
    route: EntityRoute
    ticker: Optional[str]
    entity_name: Optional[str]
    reason: str
    fiscal_year: Optional[int] = None
    fiscal_quarter: Optional[str] = None
    form_type: Optional[str] = None
    #: Pick list when several companies match; each ``{ticker, name, cik, kind}``.
    candidates: tuple[dict[str, Any], ...] = ()
    #: Canonical 10-digit CIK from the SEC registry, whether or not the graph
    #: holds any filing for the company. ``None`` when no company resolved.
    cik: Optional[str] = None


class RouterDatabaseError(RuntimeError):
    """Raised when the database connection or query fails during routing."""
    pass


#: Re-exported: the stop-word list lives with the resolver that applies it.
__all__ = [
    "EntityRoute",
    "FINANCIAL_STOP_WORDS",
    "RouterDatabaseError",
    "RoutingResult",
    "extract_candidate_entity",
    "extract_temporal_filters",
    "find_unregistered_company",
    "graph_has_company",
    "name_spans",
    "resolve_company_name",
    "route_query",
]

#: Temporal patterns
_YEAR_RE = re.compile(r"\b(20\d{2})\b")
_QUARTER_RE = re.compile(r"\b(Q[1-4]|FY|H[12])\b", re.I)
_FORM_TYPE_RE = re.compile(r"\b(10-K|10-Q|8-K|DEF 14A|Form [345]|13F-HR|SC 13[DG]|S-[38]|424B\d?|ARS|SD|11-K)\b", re.I)


def extract_temporal_filters(query: str) -> dict[str, Any]:
    """Extract temporal filters from the query.
    
    Returns dict with keys: fiscal_year, fiscal_quarter, form_type
    """
    filters: dict[str, Any] = {}
    
    # Extract year (2020-2029)
    year_matches = _YEAR_RE.findall(query)
    if year_matches:
        # Use the first year mentioned as the primary filter
        filters["fiscal_year"] = int(year_matches[0])
    
    # Extract quarter
    quarter_matches = _QUARTER_RE.findall(query)
    if quarter_matches:
        filters["fiscal_quarter"] = quarter_matches[0].upper()
    
    # Extract form type
    form_matches = _FORM_TYPE_RE.findall(query)
    if form_matches:
        # Normalize form type
        form = form_matches[0].upper()
        if form.startswith("FORM "):
            form = form[5:]  # Remove "FORM " prefix
        filters["form_type"] = form
    
    return filters

def _resolver(resolver: Optional[CompanyResolver]) -> CompanyResolver:
    return resolver if resolver is not None else get_default_resolver()


def _entity_name(res: Resolution) -> Optional[str]:
    return res.company.name if res.company is not None else None


def resolve_company_name(
    query: str, resolver: Optional[CompanyResolver] = None
) -> tuple[Optional[str], Optional[str]]:
    """Resolve a company named in prose to ``(ticker, SEC conformed name)``.

    ``(None, None)`` when no company is named, *or* when several are and the
    caller would have to pick -- use :func:`route_query` to get the pick list.
    """
    res = _resolver(resolver).find_in_text(query)
    if res.status != RESOLVED:
        return None, None
    return res.ticker, _entity_name(res)


def extract_candidate_entity(
    query: str, resolver: Optional[CompanyResolver] = None
) -> tuple[Optional[str], Optional[str]]:
    """Extract ``(ticker, entity_name)`` from a query; see :func:`route_query`."""
    return resolve_company_name(query, resolver)


def graph_has_company(kg_connection: Any, ticker: str) -> bool:
    """Test entity presence in LadybugDB.

    Raises RouterDatabaseError if database query fails.
    """
    cypher = "MATCH (c:Company {ticker: $ticker}) RETURN c.ticker LIMIT 1"
    params = {"ticker": ticker}

    try:
        if hasattr(kg_connection, "execute"):
            res = kg_connection.execute(cypher, params)
            if hasattr(res, "get_all"):
                rows = res.get_all()
            else:
                rows = list(res)
            return len(rows) > 0
        elif hasattr(kg_connection, "has_company"):
            return bool(kg_connection.has_company(ticker))
        else:
            raise TypeError(f"Unsupported kg_connection object: {type(kg_connection)}")
    except Exception as exc:
        if isinstance(exc, RouterDatabaseError):
            raise
        raise RouterDatabaseError(f"Database query failed for ticker '{ticker}': {exc}") from exc


def route_query(
    query: str, kg_connection: Any, resolver: Optional[CompanyResolver] = None
) -> RoutingResult:
    """Route a natural language query based on extracted entity and database presence.

    Resolution (see :meth:`CompanyIndex.find_in_text`):
    1. ``$TICKER`` cashtag -- kept even if SEC's list lacks it.
    2. A company name from SEC's list (longest span first, exact name before
       name prefix, one-word names only when capitalised), plus a short
       brand-alias list for names SEC files differently (Google -> Alphabet).
    3. A bare upper-case word that is a real ticker.
    4. LadybugDB presence decides KNOWN vs COLD_START for the resolved ticker.

    Unresolved or contested queries are AMBIGUOUS and stop before the
    database; a contested one carries the pick list in ``candidates``. No
    default ticker is ever substituted.
    """
    res = _resolver(resolver).find_in_text(query)
    temporal_filters = extract_temporal_filters(query)
    temporal = dict(
        fiscal_year=temporal_filters.get("fiscal_year"),
        fiscal_quarter=temporal_filters.get("fiscal_quarter"),
        form_type=temporal_filters.get("form_type"),
    )

    if res.status != RESOLVED or not res.ticker:
        if res.status == AMBIGUOUS:
            return RoutingResult(
                route=EntityRoute.AMBIGUOUS,
                ticker=None,
                entity_name=None,
                reason=f"Several companies match '{res.matched}'; pick one",
                candidates=tuple(
                    {"ticker": c.ticker, "name": c.name, "cik": c.cik, "kind": c.kind}
                    for c in res.candidates
                ),
                **temporal,
            )
        return RoutingResult(
            route=EntityRoute.AMBIGUOUS,
            ticker=None,
            entity_name=None,
            reason="No clear entity identified in query",
            **temporal,
        )

    ticker = res.ticker
    entity_name = _entity_name(res)
    cik = res.company.cik if res.company is not None else None
    if graph_has_company(kg_connection, ticker):
        return RoutingResult(
            route=EntityRoute.KNOWN,
            ticker=ticker,
            entity_name=entity_name,
            reason=f"Entity '{ticker}' found in knowledge graph",
            cik=cik,
            **temporal,
        )
    return RoutingResult(
        route=EntityRoute.COLD_START,
        ticker=ticker,
        entity_name=entity_name,
        reason=f"Entity '{ticker}' not found in knowledge graph. Cold start required",
        cik=cik,
        **temporal,
    )


#: A name as written in prose: capitalised or mixed-case words ("OpenAI",
#: "SpaceX", "Scale Labs"), possessive stripped.
_NAME_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9&\-]*")
_POSSESSIVE_RE = re.compile(r"['\u2019]s\b")
_CLAUSE_SPLIT_RE = re.compile(r"[.?!;:,()\"]+")
#: EDGAR lookups per question, at most. Each is cached for an hour by the
#: resolver; the cap keeps a question full of capitalised words from fanning
#: out against SEC's 10 requests/second limit.
_MAX_UNREGISTERED_LOOKUPS = 2
#: Words that open a question and are capitalised only for that reason. A
#: clause-opening financial term ("Risk Factors ...") is not in here, so it
#: stays a term and never becomes the name "Factors".
_QUESTION_OPENERS: frozenset[str] = frozenset({
    "WHAT", "WHATS", "WHEN", "WHERE", "WHICH", "WHO", "WHOM", "WHY", "HOW", "HOWS",
    "CAN", "COULD", "DO", "DOES", "DID", "IS", "ARE", "WAS", "WERE", "WILL", "WOULD",
    "SHOULD", "HAS", "HAVE", "HAD", "TELL", "SHOW", "GIVE", "FIND", "GET", "COMPARE",
    "EXPLAIN", "DESCRIBE", "SUMMARIZE", "SUMMARISE", "ANALYZE", "ANALYSE", "LIST",
    "PLEASE", "LOOK", "ASK", "THE", "A", "AN", "ABOUT", "FOR", "ON", "IN", "AND",
})


def name_spans(query: str) -> list[str]:
    """Capitalised runs that read as a proper name, longest first.

    A run is consecutive capitalised tokens. Stop words that open a clause
    are dropped ("Explain Stripe" -> "Stripe"); a run that still holds a stop
    word is a capitalised term, not a name ("Risk Factors", "Net Income").
    """
    spans: list[str] = []
    query = FORM_PLURAL_RE.sub(r"\1-\2", query)  # "8-Ks" is a form, not a company "Ks"
    for clause in _CLAUSE_SPLIT_RE.split(_POSSESSIVE_RE.sub("", query)):
        runs: list[list[str]] = [[]]
        for token in _NAME_TOKEN_RE.findall(clause):
            if token[0].isupper():
                runs[-1].append(token)
                continue
            if runs[-1]:
                runs.append([])
        for index, run in enumerate(runs):
            # Only the run at the clause start can open with a question word
            # or verb; elsewhere a leading stop word is part of a term.
            if index == 0 and clause.lstrip()[:1].isupper():
                while run and run[0].upper() in _QUESTION_OPENERS:
                    run = run[1:]
            if run and not any(t.upper() in FINANCIAL_STOP_WORDS for t in run):
                spans.append(" ".join(run))
    return sorted(dict.fromkeys(spans), key=len, reverse=True)


def named_companies(
    query: str, resolver: Optional[CompanyResolver] = None, limit: int = 4
) -> list[Resolution]:
    """Every distinct company a question names, most prominent first.

    :meth:`CompanyIndex.find_in_text` returns the one best match. To count them,
    each match is blanked out of the text and the search is run again, so
    "Microsoft or Alphabet" yields two and "Microsoft's revenue" yields one.
    Contested or unresolved matches are not counted: they never make an answer
    about one issuer wrong, and ``route_query`` already asks about them.
    """
    res_resolver = _resolver(resolver)
    found: list[Resolution] = []
    seen: set[str] = set()
    text = query
    for _ in range(limit):
        res = res_resolver.find_in_text(text)
        if res.status != RESOLVED or not res.ticker:
            break
        key = (res.company.cik if res.company and res.company.cik else res.ticker)
        if key in seen:
            break
        seen.add(key)
        found.append(res)
        matched = res.matched or res.ticker
        blanked = re.sub(re.escape(matched), " ", text, count=1, flags=re.I)
        if blanked == text:
            break
        text = blanked
    return found


def find_unregistered_company(
    query: str, resolver: Optional[CompanyResolver] = None
) -> Optional[Resolution]:
    """The company a question names when SEC lists no security for it.

    Call only after :func:`route_query` found no company: this one asks EDGAR
    (cached, 2s timeout), which routing never does. Returns the resolution
    when EDGAR either has no record of the name (``private_unlisted``) or
    knows it only as a filer without a ticker (``unlisted_filer``), so the
    caller can say *why* the corpus cannot answer. Returns ``None`` when the
    question names nothing, the name is contested, or EDGAR is unreachable --
    an outage is not evidence that a company is private.
    """
    res_resolver = _resolver(resolver)
    for span in name_spans(query)[:_MAX_UNREGISTERED_LOOKUPS]:
        res = res_resolver.resolve(span)
        if res.status == RESOLVED and res.kind in (KIND_PRIVATE_UNLISTED, KIND_UNLISTED_FILER):
            return res
    return None
