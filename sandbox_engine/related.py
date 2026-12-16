"""Links about an issuer from outside the filings, for the studio's Sources list.

They are never evidence: no tag, no grading, and the page says they were not
used in the answer.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from . import yahoo

__all__ = ["links"]

_TICKER = re.compile(r"[A-Z][A-Z0-9.\-]{0,9}")
_MAX_NEWS = 4


def links(ticker: str) -> list[dict[str, str]]:
    """The Yahoo Finance quote page and recent headlines for *ticker*; ``[]`` for a bad one."""
    ticker = ticker.strip().upper()
    if not _TICKER.fullmatch(ticker):
        return []
    found = [{"kind": "quote", "publisher": "Yahoo Finance", "title": f"{ticker} quote and profile",
              "url": f"https://finance.yahoo.com/quote/{ticker}", "date": ""}]
    for item in yahoo.news(ticker, max_retries=1, timeout=3.0):
        # Yahoo tags the story's main company first; a later tag is often only a mention.
        if item["related_tickers"][:1] != [ticker] or not item["link"].startswith("https://"):
            continue
        published = item["provider_publish_time"]
        found.append({
            "kind": "news", "publisher": item["publisher"], "title": item["title"], "url": item["link"],
            "date": datetime.fromtimestamp(published, tz=timezone.utc).date().isoformat() if published else "",
        })
        if len(found) > _MAX_NEWS:
            break
    return found
