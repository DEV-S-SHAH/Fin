"""Who a company is: listed or not, where, what it does -- without a filing.

A question like "what is Snowflake?" or "is Rivian listed?" asks for the basics,
not a figure. Reading and extracting a 10-K to answer it is slow and needs the
graph; SEC's registry and a public business summary answer it in a second.

Sources, all inside the SSRF allow-list (``data.sec.gov``, Yahoo Finance):

* the company registry (``CompanyRecord``) -- identity and whether SEC lists a
  security for it;
* SEC submissions (``data.sec.gov/submissions/CIK##########.json``) -- exchange,
  SIC industry, fiscal year end, state of incorporation;
* Yahoo Finance search -- exchange, sector and industry. (Its richer
  ``assetProfile`` needs a session crumb on hosts outside the allow-list, so
  "what does it do" is answered from the filing itself, not from here.)

Provenance is assigned here, by code: none of this is a figure read from the
filed corpus, so every sentence is :data:`~sandbox_engine.provenance.EXTERNAL`
and the verdict is ``QUALIFIED``. Nothing is said that a source did not say; a
source that cannot be reached is named as unavailable instead of filled in.

Company isolation: the fetchers receive only this issuer's CIK / ticker.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Optional

from .company_resolver import (
    KIND_LISTED,
    KIND_PRIVATE_UNLISTED,
    KIND_UNLISTED_FILER,
    CompanyRecord,
)
from . import sec_http
from .general_answer import _external_grade, _verdict_rows

__all__ = [
    "PROFILE_ROUTE",
    "is_profile_question",
    "build_profile_payload",
    "fetch_sec_submissions",
    "fetch_web_summary",
]

log = logging.getLogger(__name__)

PROFILE_ROUTE = "PROFILE"

#: Each fetch is one short call, and the two run side by side, so the worst case
#: is one timeout, not two.
PROFILE_FETCH_TIMEOUT = 2.5

_PROFILE_FORM = re.compile(
    r"^\s*(?:"
    r"(?:what|who)(?:'s|\s+is|\s+are|\s+was)\b"
    r"|what\s+(?:does|do|did)\b.{1,60}?\b(?:do|make|sell|offer|build)\s*\??\s*$"
    r"|tell\s+me\s+(?:something\s+)?about\b"
    r"|(?:give\s+me\s+)?(?:some\s+|basic\s+|more\s+)?(?:info|information|details)\s+(?:on|about)\b"
    r"|is\b.{1,60}?\b(?:listed|public(?:ly)?(?:\s+traded)?|traded|public\s+company)\b"
    r"|(?:which|what)\s+(?:stock\s+)?exchange\b"
    r"|where\s+is\b.{1,40}\b(?:listed|traded)\b"
    r")",
    re.I,
)
#: A figure, a period or a comparison: this is a filing question, not a profile one.
_FILING_ASK = re.compile(
    r"\d|[$%]|\b(?:revenue|sales|income|profit|margin|earnings|eps|ebitda|cash|debt|assets|"
    r"liabilit\w*|equity|expenses?|r&d|dividends?|growth|ratio|segments?|risks?|competitors?|"
    r"p/e|multiple|valuation|compare|versus|vs|price|prices|quote|market cap\w*|forecast|target)\b",
    re.I,
)


def is_profile_question(question: str) -> bool:
    """A question about who a company is, rather than what it reported."""
    q = (question or "").strip()
    if not q or len(q) > 300:
        return False
    return bool(_PROFILE_FORM.match(q)) and not _FILING_ASK.search(q)


# ---------------------------------------------------------------------------
# Fetchers (default, network). Injected in tests.
# ---------------------------------------------------------------------------

def fetch_sec_submissions(cik: str) -> Optional[dict[str, Any]]:
    """SEC's own record of a filer, or ``None``. Never raises."""
    if not cik:
        return None
    url = f"https://data.sec.gov/submissions/CIK{str(cik).zfill(10)}.json"
    try:
        data = json.loads(sec_http.sec_get(url, PROFILE_FETCH_TIMEOUT))
    except Exception as exc:
        log.info("SEC submissions unavailable for CIK %s: %s", cik, exc)
        return None
    return data if isinstance(data, dict) else None


_YAHOO_SEARCH = "https://query2.finance.yahoo.com/v1/finance/search?q={q}&quotesCount=5&newsCount=0"
_WEB_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; FinGraph)", "Accept": "application/json"}


def _yahoo_get(url: str, timeout: float) -> bytes:
    from .ssrf import DEFAULT_CONFIG, safe_urlopen, validate_url

    valid, error = validate_url(url, DEFAULT_CONFIG)
    if not valid:
        raise ValueError(f"SSRF validation failed for {url}: {error}")
    with safe_urlopen(url, timeout=timeout, config=DEFAULT_CONFIG, headers=_WEB_HEADERS) as resp:
        return resp.read()


def fetch_web_summary(
    ticker: str,
    *,
    http_get: Callable[[str, float], bytes] = _yahoo_get,
) -> Optional[dict[str, Any]]:
    """Exchange, sector and industry for *ticker* from Yahoo Finance search.

    Yahoo's richer ``assetProfile`` needs a session crumb that sits behind
    hosts outside the SSRF allow-list, so only the search endpoint is used.
    Only the quote whose symbol is exactly *ticker* counts. Never raises.
    """
    if not ticker:
        return None
    url = _YAHOO_SEARCH.format(q=urllib.parse.quote(ticker))
    try:
        quotes = json.loads(http_get(url, PROFILE_FETCH_TIMEOUT)).get("quotes") or []
    except Exception as exc:
        log.info("web summary unavailable for %s: %s", ticker, exc)
        return None
    for quote in quotes:
        if str(quote.get("symbol", "")).upper() == ticker.upper():
            out = {
                "exchange": quote.get("exchDisp") or "",
                "sector": quote.get("sectorDisp") or quote.get("sector") or "",
                "industry": quote.get("industryDisp") or quote.get("industry") or "",
            }
            return out if any(out.values()) else None
    return None


# ---------------------------------------------------------------------------
# Answer
# ---------------------------------------------------------------------------

_MONTHS = ("January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December")


def _fiscal_year_end(mmdd: Any) -> str:
    s = str(mmdd or "")
    if re.fullmatch(r"\d{4}", s):
        month, day = int(s[:2]), int(s[2:])
        if 1 <= month <= 12 and 1 <= day <= 31:
            return f"{_MONTHS[month - 1]} {day}"
    return ""


def _safe(fetch: Callable[[Any], Any], arg: Any) -> Optional[dict[str, Any]]:
    try:
        out = fetch(arg)
    except Exception as exc:
        log.info("profile fetch failed: %s", exc)
        return None
    return out if isinstance(out, dict) and out else None


def _exchange_for(sec: Optional[dict[str, Any]], ticker: str) -> str:
    if not sec:
        return ""
    tickers = [str(t).upper() for t in sec.get("tickers") or []]
    exchanges = sec.get("exchanges") or []
    if ticker.upper() in tickers:
        i = tickers.index(ticker.upper())
        if i < len(exchanges) and exchanges[i]:
            return str(exchanges[i])
    return str(exchanges[0]) if exchanges and exchanges[0] else ""


def build_profile_payload(
    question: str,
    record: CompanyRecord,
    *,
    fetch_sec: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
    fetch_summary: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
) -> dict[str, Any]:
    """The full response for a profile question about one resolved company.

    Same keys as the direct route's payload, so both transports and both UIs
    read one shape.
    """
    fetch_sec = fetch_sec or fetch_sec_submissions
    fetch_summary = fetch_summary or fetch_web_summary
    name = record.name
    ticker = record.ticker or ""
    listed = record.kind == KIND_LISTED and bool(ticker)

    with ThreadPoolExecutor(max_workers=2) as pool:
        sec_job = (pool.submit(_safe, fetch_sec, record.cik)
                   if record.cik and record.kind != KIND_PRIVATE_UNLISTED else None)
        web_job = pool.submit(_safe, fetch_summary, ticker) if listed else None
        sec = sec_job.result() if sec_job else None
        web = web_job.result() if web_job else None

    claims: list[str] = []
    sources: list[dict[str, Any]] = []
    notes: list[str] = []

    if listed:
        exchange = _exchange_for(sec, ticker) or str((web or {}).get("exchange") or "")
        where = f" on {exchange}" if exchange else ""
        claims.append(f"{name} is a publicly traded company: its shares are listed{where} under the ticker {ticker}.")
    elif record.kind == KIND_UNLISTED_FILER:
        claims.append(f"{name} files with the SEC (CIK {int(record.cik)}) but has no listed security, "
                      "so it has no ticker and is not publicly traded.")
    else:
        claims.append(f"{name} is not listed: SEC EDGAR has no registrant by that name, so it does not "
                      "file 10-K or 10-Q reports.")

    if sec:
        industry = str(sec.get("sicDescription") or "").strip()
        if industry:
            claims.append(f"SEC classifies its industry as {industry} (SIC {sec.get('sic')}).")
        fye = _fiscal_year_end(sec.get("fiscalYearEnd"))
        if fye:
            claims.append(f"Its fiscal year ends on {fye}.")
        state = str(sec.get("stateOfIncorporation") or "").strip()
        if state:
            claims.append(f"It is incorporated in {state}.")
        sources.append({"kind": "sec", "label": "SEC EDGAR — company submissions (data.sec.gov)",
                        "detail": f"CIK {str(record.cik).zfill(10)}",
                        "url": ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany"
                                f"&CIK={str(record.cik).zfill(10)}")})
    elif record.kind != KIND_PRIVATE_UNLISTED:
        notes.append("SEC's own record for this company could not be retrieved right now.")

    if web:
        sector, industry = str(web.get("sector") or ""), str(web.get("industry") or "")
        if sector and industry:
            claims.append(f"Yahoo Finance files it under the {sector} sector, in {industry}.")
        elif sector or industry:
            claims.append(f"Yahoo Finance files it under {sector or industry}.")
        sources.append({"kind": "web", "label": "Yahoo Finance — company profile", "detail": ticker,
                        "url": f"https://finance.yahoo.com/quote/{urllib.parse.quote(ticker, safe='')}"})
    elif listed:
        notes.append("Web details (exchange, sector) could not be retrieved right now.")

    lines = [f"**{name}**" + (f" (${ticker})" if ticker else ""), ""]
    lines += [c for c in claims]
    if notes:
        lines += ["", *notes]
    if listed:
        lines += ["", f"Ask about {name}'s financials, such as its revenue or net income, and FinGraph "
                      f"will fetch its latest filing from SEC EDGAR and start building its graph."]
    lines += ["", "> Profile details come from SEC EDGAR and public web sources, not from the filings "
                  "in this corpus."]
    text = "\n".join(lines)

    graded = _external_grade(text, claims, reason="SEC registry or public web source, not the filed corpus")
    return {
        "question": question,
        "text": text,
        "answer": text,
        "reasoning": "",
        "grounded": False,
        "used_tags": [],
        "tag_map": {},
        "context_entities": 0,
        "context_edges": 0,
        "flow": "\n".join([
            "FLOW (company profile — no graph analysis):",
            f"  Question: {question}",
            f"  ├─ Company: {name}" + (f" ({ticker})" if ticker else ""),
            "  └─ Answered by: SEC registry + web profile",
        ]),
        "graph": ({"seeds": [ticker],
                   "nodes": [{"id": ticker, "name": name, "type": "Company",
                              "description": "; ".join(claims[:2])}],
                   "edges": []} if ticker else None),
        "route": PROFILE_ROUTE,
        "intent": "profile",
        "ticker": ticker or None,
        "entity_name": name,
        "answered_by": "profile",
        "rag_backend": "direct",
        "rag_model": "deterministic",
        "gap": False,
        "verdict": graded.verdict,
        "provenance_mix": graded.mix,
        "provenance": _verdict_rows(graded),
        "invented_tags": [],
        "ungrounded_figures": [],
        "misattributed": [],
        "violations": graded.violations(),
        "evidence_refs": [],
        "sources": sources,
        "background_task_scheduled": False,
    }
