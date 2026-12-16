"""The one Yahoo Finance client.

Every Yahoo request in the project -- the landing tape, the company page, the
price answer, the profile and the facts fallback -- goes through :func:`get`,
so the SSRF allow-list (``ssrf.DEFAULT_CONFIG``, redirects included) is applied
in one place, with one identifiable ``User-Agent`` and one set of metrics.

Yahoo is an unaudited aggregator: whatever comes back is ``EXTERNAL`` evidence
at best, never ``STATED``. Nothing here raises to a caller except :func:`get`.
"""

from __future__ import annotations

import http.client
import json
import logging
import random
import time
import urllib.error
import urllib.parse
from typing import Any, Callable, Optional

from . import deadline
from .observability import (
    get_request_id,
    record_external_api_failure,
    record_rate_limit_rejection,
    record_retry,
    record_yahoo_fetch,
)
from .ssrf import DEFAULT_CONFIG, safe_urlopen, validate_url

__all__ = ["YahooBlocked", "get", "get_with_retry", "quote", "chart", "quote_summary", "news"]

log = logging.getLogger(__name__)

_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; FinGraph)", "Accept": "application/json"}
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
_SERVICE = "yahoo_finance"

#: Seconds one call may take, retries and waits included.
_BUDGET = 20.0
#: After this many timeouts in a row, stop asking for a while: a feed that is
#: down must not hold a thread for every request.
_TRIP_AFTER = 3
_PAUSE_SECONDS = 30.0
_timeouts = 0
_paused_until = 0.0


def reset_breaker() -> None:
    global _timeouts, _paused_until
    _timeouts, _paused_until = 0, 0.0

_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval={interval}&range={range}"
_SUMMARY = "https://query1.finance.yahoo.com/v10/finance/quoteSummary/{ticker}?modules={modules}"
_SEARCH = "https://query1.finance.yahoo.com/v1/finance/search?q={q}&quotesCount={quotes}&newsCount={news}"
_SUMMARY_MODULES = ("summaryDetail", "financialData", "defaultKeyStatistics",
                    "calendarEvents", "assetProfile", "quoteType")


class YahooBlocked(ValueError):
    """The URL failed the SSRF check; it was not requested."""


def get(url: str, timeout: float) -> bytes:
    """One SSRF-checked GET. Raises :class:`YahooBlocked` or an ``OSError``."""
    valid, error = validate_url(url, DEFAULT_CONFIG)
    if not valid:
        raise YahooBlocked(f"SSRF validation failed for {url}: {error}")
    try:
        with safe_urlopen(url, timeout=timeout, config=DEFAULT_CONFIG, headers=_HEADERS) as resp:
            return resp.read()
    except http.client.HTTPException as exc:  # a cut-off reply is not an OSError by itself
        raise OSError(f"incomplete reply from Yahoo ({type(exc).__name__})") from exc


def _retry_after(exc: urllib.error.HTTPError) -> float:
    try:
        return float(exc.headers.get("Retry-After") or "")
    except (AttributeError, TypeError, ValueError):
        return 1.0


def get_with_retry(
    url: str,
    *,
    max_retries: int = 3,
    base_delay: float = 1.0,
    timeout: float = 15.0,
    sleep: Callable[[float], None] = time.sleep,
    budget: float = _BUDGET,
) -> Optional[bytes]:
    """:func:`get` with exponential backoff and jitter; ``None`` once it gives up.

    Retries only transient failures (429/5xx, timeouts, connection errors) and
    honours ``Retry-After`` on a 429. Client errors and SSRF refusals are final.

    It gives up rather than outlive *budget* or the question's deadline: a wait
    that does not fit is not shortened, the call ends.
    """
    global _timeouts, _paused_until
    request_id = get_request_id()
    end = time.monotonic() + deadline.remaining(budget)
    for attempt in range(max_retries):
        delay = base_delay * (2 ** attempt)
        left = end - time.monotonic()
        if left <= 0 or time.monotonic() < _paused_until:
            return None
        try:
            body = get(url, min(timeout, left))
        except YahooBlocked as exc:
            log.warning("yahoo_fetch_ssrf_blocked", extra={"request_id": request_id, "url": url, "error": str(exc)})
            return None
        except urllib.error.HTTPError as exc:
            record_yahoo_fetch(success=False)
            if exc.code == 429:
                record_rate_limit_rejection(_SERVICE)
                record_external_api_failure(_SERVICE, "rate_limited")
                delay = max(delay, _retry_after(exc))
            elif exc.code in _RETRY_STATUSES:
                record_external_api_failure(_SERVICE, f"http_{exc.code}")
            else:
                record_external_api_failure(_SERVICE, f"client_error_{exc.code}")
                log.warning("yahoo_client_error_no_retry",
                            extra={"request_id": request_id, "url": url, "status_code": exc.code})
                return None
            reason = f"http_{exc.code}"
        except OSError as exc:  # URLError, timeouts, resets
            record_yahoo_fetch(success=False)
            inner = getattr(exc, "reason", exc)
            if str(inner).startswith("SSRF"):  # refused on a redirect
                record_external_api_failure(_SERVICE, "ssrf_blocked")
                log.warning("yahoo_fetch_ssrf_blocked", extra={"request_id": request_id, "url": url, "error": str(inner)})
                return None
            reason = "timeout" if isinstance(inner, TimeoutError) else "connection_error"
            record_external_api_failure(_SERVICE, reason)
            if reason == "timeout":
                _timeouts += 1
                if _timeouts >= _TRIP_AFTER:
                    _paused_until = time.monotonic() + _PAUSE_SECONDS
        else:
            _timeouts = 0
            record_yahoo_fetch(success=True)
            return body

        if attempt == max_retries - 1:
            log.warning("yahoo_request_failed",
                        extra={"request_id": request_id, "url": url, "attempts": max_retries, "reason": reason})
            return None
        delay += random.uniform(0.1, 0.5)
        if delay >= end - time.monotonic():
            log.warning("yahoo_request_out_of_time",
                        extra={"request_id": request_id, "url": url, "reason": reason})
            return None
        record_retry(_SERVICE, attempt + 1)
        log.warning("yahoo_retry", extra={"request_id": request_id, "url": url, "reason": reason,
                                         "delay_ms": round(delay * 1000, 2), "attempt": attempt + 1})
        sleep(delay)
    return None


def _json(url: str, **kw: Any) -> Optional[dict[str, Any]]:
    body = get_with_retry(url, **kw)
    if body is None:
        return None
    try:
        data = json.loads(body)
    except ValueError as exc:
        log.warning("yahoo returned non-JSON for %s: %s", url, exc)
        return None
    return data if isinstance(data, dict) else None


def _q(ticker: str) -> str:
    return urllib.parse.quote(ticker, safe="")


def chart(ticker: str, range_: str = "1mo", interval: str = "1d", **kw: Any) -> Optional[dict[str, Any]]:
    """The first chart result (timestamps, indicators, meta) or ``None``."""
    data = _json(_CHART.format(ticker=_q(ticker), interval=interval, range=range_), **kw)
    result = ((data or {}).get("chart") or {}).get("result")
    return result[0] if result else None


def quote(ticker: str, timeout: float = 5.0,
          sleep: Callable[[float], None] = time.sleep) -> Optional[dict[str, Any]]:
    """The latest price with day change, unrounded, in one attempt; ``None`` when unavailable."""
    result = chart(ticker, "1d", "1d", max_retries=1, timeout=timeout, sleep=sleep)
    meta = (result or {}).get("meta") or {}
    price = meta.get("regularMarketPrice")
    if price is None:
        return None
    prev = meta.get("chartPreviousClose")
    change = (price - prev) if prev else None
    pct = (change / prev * 100) if change is not None and prev else None
    return {
        "ticker": ticker,
        "price": float(price),
        "change": float(change) if change is not None else None,
        "pct": float(pct) if pct is not None else None,
        "currency": meta.get("currency", "USD"),
        "exchange": meta.get("exchangeName", ""),
        "market_state": meta.get("marketState", ""),
        "time": int(meta.get("regularMarketTime") or 0),
    }


def quote_summary(ticker: str, **kw: Any) -> Optional[dict[str, Any]]:
    """Valuation, financial and profile modules for *ticker*, or ``None``."""
    data = _json(_SUMMARY.format(ticker=_q(ticker), modules=",".join(_SUMMARY_MODULES)), **kw)
    result = ((data or {}).get("quoteSummary") or {}).get("result")
    return result[0] if result else None


def news(ticker: str, **kw: Any) -> list[dict[str, Any]]:
    """Up to eight recent headlines for *ticker*."""
    data = _json(_SEARCH.format(q=_q(ticker), quotes=0, news=10), **kw)
    out = []
    for item in ((data or {}).get("news") or [])[:8]:
        thumb = item.get("thumbnail")
        out.append({
            "title": item.get("title", ""),
            "publisher": item.get("publisher", ""),
            "link": item.get("link", ""),
            "thumbnail": (thumb.get("resolutions") or [{}])[0].get("url", "") if thumb else "",
            "provider_publish_time": item.get("providerPublishTime", 0),
            "uuid": item.get("uuid", ""),
            "related_tickers": item.get("relatedTickers") or [],
        })
    return out
