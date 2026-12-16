"""The tools agents read data with.

No tool takes a company: each run is bound to the one issuer the router settled
on, so no agent can reach another company's filings (company isolation).
A failing graph read raises; it is never turned into "nothing found".
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from ..fact_resolver import resolve_fact_answer
from ..graph_store import GraphError
from ..hybrid_retrieval import scope_evidence
from ..provenance import Evidence, build_evidence
from ..retrieval import retriever_for
from . import market, sources
from .evidence import Ledger, lines

#: The most evidence lines one call hands an agent.
_MAX_LINES = 30

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Context:
    kg: Any
    ticker: str
    ledger: Ledger
    #: The period and form the caller asked to be held to, if any.
    filters: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    run: Callable[..., str]
    #: The one free-text argument, if the tool takes any.
    argument: str = ""

    @property
    def schema(self) -> dict[str, Any]:
        properties = {self.argument: {"type": "string"}} if self.argument else {}
        return {"type": "function", "function": {
            "name": self.name, "description": self.description,
            "parameters": {"type": "object", "properties": properties,
                           "required": list(properties)}}}


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{3,}", text.lower()))


def _record(ctx: Context, found: list[Evidence], nodes: list, edges: list) -> str:
    kept = ctx.ledger.add(found)
    ids = {ev.source.node_id for ev in kept}
    ctx.ledger.add_graph(
        [n for n in nodes if n["id"] in ids],
        [e for e in edges if e["source"] in ids and e["target"] in ids])
    return lines(kept)


def _filings(ctx: Context, query: str) -> str:
    nodes, edges, tag_map, _ = retriever_for(ctx.kg).retrieve(
        query, ticker=ctx.ticker, **ctx.filters)
    found, _blocked = scope_evidence(
        build_evidence(nodes, ctx.kg, tag_map, edges, scope_ticker=ctx.ticker), ctx.ticker)
    wanted = _words(query)
    # The Company line first: the grader learns the issuer's name from it.
    found.sort(key=lambda ev: (ev.kind != "Company", -len(wanted & _words(ev.text))))
    return _record(ctx, found[:_MAX_LINES], nodes, edges) or "The filings hold nothing on this."


def _financials(ctx: Context, question: str) -> str:
    if ctx.filters:
        # The resolver cannot be held to a period or form; the search can.
        return "This question is limited to a period or form, so use filings."
    answer = resolve_fact_answer(ctx.kg, question, ctx.ticker)
    if answer is None:
        return "No exact reported figure matches. Name one line item and period, or use filings."
    found = [ref.to_evidence() for ref in answer.evidence_refs][:_MAX_LINES]
    return _record(ctx, found, answer.nodes, answer.edges)


def _external(read: Callable[[Context], list[Evidence]]) -> Callable[[Context], str]:
    def run(ctx: Context) -> str:
        unavailable = "This source is unavailable right now."
        try:
            return lines(ctx.ledger.add(read(ctx))) or unavailable
        except GraphError:
            raise  # a failed graph read is never "no data"
        except Exception:
            # Outside sources are optional: an odd reply must not fail the answer.
            log.warning("an outside source could not be read for %s", ctx.ticker, exc_info=True)
            return unavailable

    return run


def _company_name(ctx: Context) -> str:
    rows = ctx.kg.execute("MATCH (c:Company {ticker: $t}) RETURN c.name", {"t": ctx.ticker})
    return str(rows[0][0] or "") if rows else ""


TOOLS: dict[str, Tool] = {t.name: t for t in (
    Tool("filings", "Search this company's SEC filings: reported figures, risk factors, "
                    "management's discussion and events.", _filings, argument="query"),
    Tool("financials", "One reported figure or comparison from the filed statements, e.g. "
                       "'net sales in fiscal 2025 compared with 2024'.", _financials,
         argument="question"),
    Tool("quote", "The latest share price.",
         _external(lambda c: market.quote(c.ticker))),
    Tool("price_history", "One year of trading: return, volatility, drawdown, range and beta.",
         _external(lambda c: market.price_history(c.ticker))),
    Tool("technicals", "Moving averages and RSI at the latest session.",
         _external(lambda c: market.technicals(c.ticker))),
    Tool("markets", "The backdrop: stock indices, the 10-year yield, volatility and oil.",
         _external(lambda c: market.backdrop())),
    Tool("news", "Recent headlines naming the company.",
         _external(lambda c: market.news(c.ticker, _company_name(c)))),
    Tool("recent_filings", "The latest 10-K, 10-Q and 8-K filings listed by SEC, with dates.",
         _external(lambda c: sources.recent_filings(c.ticker))),
    Tool("ratios", "Price to earnings and net margin, computed from the price and filed figures.",
         _external(lambda c: sources.ratios(c.kg, c.ticker))),
    Tool("web_news", "Last month's headlines about the company from many publishers.",
         _external(lambda c: sources.web_news(c.ticker, _company_name(c)))),
    Tool("studies", "Published research that names the company, with abstracts.",
         _external(lambda c: sources.studies(c.ticker, _company_name(c)))),
    Tool("discussions", "Recent articles and blog posts about the company shared on Hacker News.",
         _external(lambda c: sources.discussions(c.ticker, _company_name(c)))),
    Tool("background", "Wikipedia's summary of the company: third-party and often dated. Use it only "
                       "when the filings do not describe the business, and say it is Wikipedia.",
         _external(lambda c: sources.background(c.ticker, _company_name(c)))),
)}
