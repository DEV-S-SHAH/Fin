"""Facts read at run time, for questions whose right answer changes (a price, the latest filing).

Parsing here is this file's own; it shares only the SEC transport (``sec_http``,
which holds the declared User-Agent and rate limit) with the product. A source
that cannot be reached returns ``None`` and the question is reported as skipped,
never passed.
"""

from __future__ import annotations

import json
import urllib.request
from datetime import date
from typing import Optional


class Live:
    def __init__(self) -> None:
        self._prices: dict[str, Optional[float]] = {}
        self._filings: dict[str, Optional[dict]] = {}

    def price(self, symbol: str) -> Optional[float]:
        if symbol not in self._prices:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=1d&interval=1d"
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=8) as resp:
                    meta = json.loads(resp.read())["chart"]["result"][0]["meta"]
                self._prices[symbol] = float(meta["regularMarketPrice"])
            except Exception:
                self._prices[symbol] = None
        return self._prices[symbol]

    def latest_filing(self, cik: str, form: str) -> Optional[date]:
        if cik not in self._filings:
            try:
                from sandbox_engine import sec_http
                url = f"https://data.sec.gov/submissions/CIK{str(cik).zfill(10)}.json"
                self._filings[cik] = json.loads(sec_http.sec_get(url, 8.0))["filings"]["recent"]
            except Exception:
                self._filings[cik] = None
        recent = self._filings[cik]
        if not recent:
            return None
        dates = [d for f, d in zip(recent["form"], recent["filingDate"]) if f == form]
        return date.fromisoformat(max(dates)) if dates else None
