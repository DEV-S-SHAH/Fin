"""Questions no filing answers: a share price, a market capitalisation, a forecast.

A live price is free from Yahoo Finance, so it is answered -- as ``EXTERNAL``
evidence, in a sentence the grader reads as outside-the-corpus, which makes the
verdict ``QUALIFIED`` and never ``SUPPORTED``. A market capitalisation needs a
price *and* a share count at one instant, and a forecast needs a view of the
future; neither is sourced, so both are refused and say why.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from .provenance import EXTERNAL, Evidence, Source
from .sec_facts import FactsAnswer

__all__ = ["market_kind", "answer_market_question", "fetch_quote"]

log = logging.getLogger(__name__)

_PRICE = re.compile(r"\b(?:stock|share|equity) price\b|\btrading at\b|\bcurrent(?:ly)? (?:price|quote)\b|"
                    r"\bquote\b|\bshare of\b[^.?]{0,40}\btrading\b|\bhow much is (?:a )?share\b", re.I)
_MARKET_CAP = re.compile(r"market cap(?:italization|italisation)?\b|\bmarket value of (?:the )?(?:company|equity)\b|"
                         r"\bmarket valuation\b|\benterprise value\b", re.I)
_FORECAST = re.compile(r"\bwill\b[^.?]{0,60}\b(?:be|reach|grow|earn|report|rise|fall)\b[^.?]{0,40}"
                       r"(?:20\d\d|next (?:year|quarter)|future)|\bforecast\b|\bprice target\b|\bprojected\b|"
                       r"\banalyst(?:s|')? (?:estimate|target|expectation)|\bconsensus\b", re.I)


def market_kind(question: str) -> Optional[str]:
    """``price`` | ``market_cap`` | ``forecast`` for a market-data question, else ``None``."""
    q = question or ""
    if _FORECAST.search(q):
        return "forecast"
    if _MARKET_CAP.search(q):
        return "market_cap"
    if _PRICE.search(q):
        return "price"
    return None


_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=1d&interval=1d"


def fetch_quote(ticker: str) -> Optional[dict[str, Any]]:
    """The latest Yahoo Finance quote for *ticker*, or ``None``. Never raises."""
    from .company_profile import _yahoo_get

    try:
        meta = json.loads(_yahoo_get(_CHART.format(ticker=urllib.parse.quote(ticker)), 2.5))[
            "chart"]["result"][0]["meta"]
        return {"price": float(meta["regularMarketPrice"]), "currency": meta.get("currency") or "USD",
                "time": int(meta.get("regularMarketTime") or 0)}
    except Exception as exc:
        log.info("Yahoo quote unavailable for %s: %s", ticker, exc)
        return None


_WHY = {
    "market_cap": ("A market capitalisation is a share price multiplied by shares outstanding at one "
                   "instant. Neither is a filed figure, and no live share count is sourced here."),
    "forecast": ("A forecast or analyst target is a view of the future, not something a company files. "
                 "Only reported results are stated."),
}


def answer_market_question(
    question: str,
    ticker: str,
    name: str,
    *,
    fetch_quote: Callable[[str], Optional[dict[str, Any]]] = fetch_quote,
) -> FactsAnswer:
    kind = market_kind(question) or "price"

    def gap(reason: str) -> FactsAnswer:
        return FactsAnswer(
            text=(f"**GAP — SEC filings do not state this.**\n\n{reason}\n\n"
                  f"Where it would be: not in {name}'s 10-K or 10-Q filings; it comes from a market data "
                  f"source and is EXTERNAL to this corpus."),
            gap=True)

    if kind != "price":
        return gap(_WHY[kind])
    quote = fetch_quote(ticker)
    if not quote:
        return gap(f"A live share price for {name} could not be retrieved from Yahoo Finance right now.")

    when = (datetime.fromtimestamp(quote["time"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            if quote.get("time") else "the latest session")
    price = f"${quote['price']:,.2f}" if quote.get("currency") == "USD" else f"{quote['price']:,.2f} {quote['currency']}"
    ev_text = f"Yahoo Finance quotes {name} ({ticker}) at {price} as of {when}."
    source = Source(node_id=f"{ticker}:quote", label=f"{ticker} quote (Yahoo Finance)",
                    form_type="Yahoo Finance", section="regularMarketPrice", ticker=ticker)
    ev = Evidence(tag="E1", text=ev_text, source=source, provenance=EXTERNAL, kind="Market quote")
    text = (f"{name}'s share price was {price} as of {when}, per third-party data from Yahoo Finance — "
            f"not an SEC filing [E1].")
    return FactsAnswer(text=text, evidence=[ev], tag_map={"E1": source.node_id},
                       nodes=[{"id": ticker, "name": name, "type": "Company", "description": ev_text}])
