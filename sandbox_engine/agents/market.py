"""Market data tools: Yahoo Finance, computed by code, always ``EXTERNAL``.

Yahoo is an unaudited aggregator, so nothing here is ever ``STATED``
(``yahoo.py``). When it cannot be reached the agent is told so.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from statistics import fmean, stdev
from typing import Any, Optional

from .. import yahoo
from ..provenance import EXTERNAL, Evidence, Source, issuer_forms

_TIMEOUT = 3.0
_SESSIONS_A_YEAR = 252
_BENCHMARK = "SPY"
_BACKDROP = (("^GSPC", "S&P 500 index"), ("^IXIC", "Nasdaq Composite index"),
             ("^TNX", "US 10-year Treasury yield (%)"), ("^VIX", "VIX volatility index"),
             ("CL=F", "WTI crude oil future (USD)"))


def _day(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).date().isoformat()


def _external(key: str, ticker: str, section: str, text: str) -> Evidence:
    source = Source(node_id=f"yahoo:{key}", label=section, form_type="Yahoo Finance",
                    section=section, ticker=ticker)
    return Evidence(tag="", text=text, source=source, provenance=EXTERNAL, kind="Market data")


def _closes(symbol: str, range_: str) -> Optional[dict[str, float]]:
    """``{date: close}``, oldest first, or ``None``."""
    result = yahoo.chart(symbol, range_, "1d", max_retries=1, timeout=_TIMEOUT)
    try:
        pairs = zip(result["timestamp"], result["indicators"]["quote"][0]["close"])
        closes = {_day(t): float(c) for t, c in pairs if c}
    except (KeyError, IndexError, TypeError):
        return None
    return closes if len(closes) > 2 else None


def _change(value: float) -> str:
    """Signed and in words, so "fell 10.0%" is as grounded as "-10.0%"."""
    return f"{value:+.1%} ({'down' if value < 0 else 'up'} {abs(value):.1%})"


def _returns(closes: list[float]) -> list[float]:
    return [after / before - 1 for before, after in zip(closes, closes[1:])]


def quote(ticker: str) -> list[Evidence]:
    found = yahoo.quote(ticker, timeout=_TIMEOUT)
    if not found:
        return []
    when = _day(found["time"]) if found.get("time") else "the latest session"
    return [_external(f"{ticker}:quote", ticker, "quote",
                      f"{ticker} share price {found['price']:,.2f} {found['currency']} as of {when}")]


def price_history(ticker: str) -> list[Evidence]:
    closes = _closes(ticker, "1y")
    if not closes:
        return []
    days, values = list(closes), list(closes.values())
    peak, drawdown = values[0], 0.0
    for value in values:
        peak = max(peak, value)
        drawdown = min(drawdown, value / peak - 1)
    volatility = stdev(_returns(values)) * math.sqrt(_SESSIONS_A_YEAR)
    parts = [f"{ticker} daily closes {days[0]} to {days[-1]} ({len(days)} sessions): "
             f"return {_change(values[-1] / values[0] - 1)}",
             f"annualised volatility {volatility:.1%}",
             f"largest drawdown {drawdown:.1%} (a fall of {-drawdown:.1%})",
             f"high {max(values):,.2f}", f"low {min(values):,.2f}", f"last close {values[-1]:,.2f}"]
    beta = _beta(closes, _closes(_BENCHMARK, "1y"))
    if beta is not None:
        parts.append(f"beta {beta:.2f} against the {_BENCHMARK} S&P 500 fund")
    return [_external(f"{ticker}:history", ticker, "price history", ", ".join(parts))]


def _beta(own: dict[str, float], market: Optional[dict[str, float]]) -> Optional[float]:
    shared = [d for d in own if market and d in market]
    if len(shared) < 3:
        return None
    a, b = _returns([own[d] for d in shared]), _returns([market[d] for d in shared])
    mean_a, mean_b = fmean(a), fmean(b)
    variance = sum((y - mean_b) ** 2 for y in b)
    if not variance:
        return None
    return sum((x - mean_a) * (y - mean_b) for x, y in zip(a, b)) / variance


def technicals(ticker: str) -> list[Evidence]:
    closes = _closes(ticker, "1y")
    if not closes or len(closes) < 15:
        return []
    values = list(closes.values())
    parts = [f"{ticker} technical indicators as of {list(closes)[-1]}: last close {values[-1]:,.2f}"]
    for window in (50, 200):
        if len(values) >= window:
            parts.append(f"{window}-day average {fmean(values[-window:]):,.2f}")
    # Wilder's 14-day RSI.
    changes = [b - a for a, b in zip(values, values[1:])]
    gain = fmean(max(c, 0) for c in changes[:14])
    loss = fmean(max(-c, 0) for c in changes[:14])
    for change in changes[14:]:
        gain = (gain * 13 + max(change, 0)) / 14
        loss = (loss * 13 + max(-change, 0)) / 14
    parts.append(f"14-day RSI {100 - 100 / (1 + gain / loss) if loss else 100:.1f}")
    return [_external(f"{ticker}:technicals", ticker, "technical indicators", ", ".join(parts))]


def backdrop() -> list[Evidence]:
    """Indices, rates, volatility and oil. They belong to no issuer."""
    found = []
    for symbol, name in _BACKDROP:
        closes = _closes(symbol, "3mo")
        if not closes:
            continue
        days, values = list(closes), list(closes.values())
        # A yield is already a percentage, so its change is in points.
        change = (f"{values[-1] - values[0]:+.2f} points" if symbol == "^TNX"
                  else f"{values[-1] / values[0] - 1:+.1%}")
        found.append(_external(
            symbol, "", name,
            f"{name}: {values[-1]:,.2f} on {days[-1]}, from {values[0]:,.2f} on {days[0]} ({change})"))
    return found


def news(ticker: str, company: str) -> list[Evidence]:
    """Recent headlines that name the company; Yahoo's search returns unrelated ones too."""
    # Whole words only. The ticker as written ("F", "ON" are words otherwise too).
    patterns = [re.compile(rf"(?:\(|\$){re.escape(ticker)}\b" if len(ticker) < 3
                           else rf"\b{re.escape(ticker)}\b")]
    patterns += [re.compile(rf"\b{re.escape(form)}\b", re.I)
                 for form in issuer_forms(company)[:1] if len(form) > 3]
    # A legal name such as "Ford Motor" is shortened to its first word in headlines.
    first = company.split()[0].strip(",.") if company.split() else ""
    if len(first) > 3:
        patterns.append(re.compile(rf"\b{re.escape(first)}\b", re.I))
    items: list[dict[str, Any]] = yahoo.news(ticker, max_retries=1, timeout=_TIMEOUT)
    return [
        _external(f"{ticker}:news:{i}", ticker, "news",
                  f"Headline from {item['publisher']} on {_day(item['provider_publish_time'])}: "
                  f"{item['title']}")
        for i, item in enumerate(items)
        if any(pattern.search(item["title"]) for pattern in patterns)
    ]
