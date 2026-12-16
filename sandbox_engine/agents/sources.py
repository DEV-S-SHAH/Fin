"""Sources outside the graph: filings lists, background, news, studies, discussions, ratios.

Each is fetched from a host already on the SSRF allow-list and is ``EXTERNAL``:
none of it is a filing in the corpus. Nothing is stored in the graph.
"""

from __future__ import annotations

import json
import re
import urllib.parse
import xml.etree.ElementTree as ElementTree
from datetime import date, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Optional

from .. import coldstart_sources, company_resolver, edgar_submissions, wikipedia_source
from ..cache_budget import DiskCache
from ..config import FINGRAPH_DATA_DIR
from ..fact_resolver import resolve_fact_answer
from ..provenance import EXTERNAL, Evidence, Source, issuer_forms
from ..ssrf import DEFAULT_CONFIG, safe_urlopen, validate_url
from . import market

_TIMEOUT = 3.0
_ITEMS = 8
#: A reply larger than this is dropped, not parsed.
_MAX_BYTES = 2_000_000
#: Fetched replies are kept here, never in the graph: a running server would not
#: see a later graph load (ADR-0014), and news is stale within hours.
_cache = DiskCache(FINGRAPH_DATA_DIR / "cache" / "research", max_bytes=50_000_000)
_HOUR = 3600.0
_NEWS = "https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
_STUDIES = ("https://api.openalex.org/works?search={q}&filter=from_publication_date:{since}"
            "&sort=relevance_score:desc&per-page=15")
_TALK = "https://hn.algolia.com/api/v1/search_by_date?query={q}&tags=story&hitsPerPage=30"
_FILINGS = 8
def _external(key: str, ticker: str, origin: str, section: str, text: str) -> Evidence:
    source = Source(node_id=key, label=section, form_type=origin, section=section, ticker=ticker)
    return Evidence(tag="", text=text, source=source, provenance=EXTERNAL, kind="External source")


def _fetch(url: str, ttl: float) -> bytes:
    """One SSRF-checked GET, answered from the cache while it is fresh enough."""
    hit = _cache.get("http", url, ttl=ttl)
    if hit is not None:
        return hit
    valid, error = validate_url(url, DEFAULT_CONFIG)
    if not valid:
        raise ValueError(f"SSRF validation failed for {url}: {error}")
    headers = {"User-Agent": "FinGraph/1.0 (research tool)"}
    with safe_urlopen(url, timeout=_TIMEOUT * 2, config=DEFAULT_CONFIG, headers=headers) as reply:
        body = reply.read(_MAX_BYTES + 1)
    if len(body) > _MAX_BYTES:
        raise ValueError(f"reply from {url} is larger than {_MAX_BYTES} bytes")
    _cache.put("http", url, body)
    return body


def _legal_name(ticker: str, company: str) -> str:
    record = company_resolver.get_default_resolver().index.lookup_ticker(ticker)
    return (record.name if record else "") or company or ticker


def _short_name(ticker: str, company: str) -> str:
    name = _legal_name(ticker, company)
    forms = issuer_forms(name)
    return forms[0] if forms else name


def _names(title: str, short: str) -> bool:
    """Whether *title* names the company as a capitalised word ("Apple", not "apple")."""
    return bool(re.search(rf"\b{re.escape(short)}\b", title))


def web_news(ticker: str, company: str) -> list[Evidence]:
    """Headlines from many publishers over the last month, through Google News."""
    short = _short_name(ticker, company)
    query = urllib.parse.quote(f'"{short}" stock when:30d')
    found: list[Evidence] = []
    seen: set[str] = set()
    for item in ElementTree.fromstring(_fetch(_NEWS.format(q=query), _HOUR)).iter("item"):
        publisher = (item.findtext("source") or "").strip()
        title = (item.findtext("title") or "").removesuffix(f" - {publisher}").strip()
        if not title or title.lower() in seen or not _names(title, short):
            continue
        seen.add(title.lower())
        try:
            day = parsedate_to_datetime(item.findtext("pubDate") or "").date().isoformat()
        except (TypeError, ValueError):
            day = "an unstated date"
        found.append(_external(f"gnews:{ticker}:{len(found)}", ticker, "Google News", "news",
                               f"Headline from {publisher or 'an unnamed publisher'} on {day}: {title}"))
        if len(found) == _ITEMS:
            break
    return found


def _abstract(index: Optional[dict[str, list[int]]]) -> str:
    """OpenAlex gives an abstract as word positions; put it back in order."""
    words = sorted((at, word) for word, places in (index or {}).items() for at in places)
    return " ".join(word for _, word in words)


def studies(ticker: str, company: str) -> list[Evidence]:
    """Published research that names the company, from OpenAlex."""
    short = _short_name(ticker, company)
    legal = _legal_name(ticker, company).rstrip(".")
    since = (date.today() - timedelta(days=5 * 365)).isoformat()
    url = _STUDIES.format(q=urllib.parse.quote(f'"{legal}"'), since=since)
    found: list[Evidence] = []
    for work in json.loads(_fetch(url, 7 * 24 * _HOUR)).get("results") or []:
        title = str(work.get("title") or "")
        if not _names(title, short):
            continue
        venue = (((work.get("primary_location") or {}).get("source") or {}).get("display_name")
                 or "an unnamed venue")
        summary = _abstract(work.get("abstract_inverted_index"))[:400]
        found.append(_external(
            f"openalex:{ticker}:{len(found)}", ticker, "OpenAlex", "published study",
            f"Study published in {venue} on {work.get('publication_date')}: {title}. {summary}".strip()))
        if len(found) == 4:
            break
    return found


def discussions(ticker: str, company: str) -> list[Evidence]:
    """Recent articles and blog posts about the company shared on Hacker News."""
    short = _short_name(ticker, company)
    reply = json.loads(_fetch(_TALK.format(q=urllib.parse.quote(short)), _HOUR))
    found: list[Evidence] = []
    for hit in reply.get("hits") or []:
        title = str(hit.get("title") or "")
        if not _names(title, short):
            continue
        host = urllib.parse.urlparse(str(hit.get("url") or "")).hostname or "news.ycombinator.com"
        found.append(_external(
            f"hn:{ticker}:{hit.get('objectID')}", ticker, "Hacker News", "discussion",
            f"Post shared on Hacker News on {str(hit.get('created_at'))[:10]}, from {host}: {title}"))
        if len(found) == _ITEMS:
            break
    return found


def _filed(kg: Any, ticker: str, item: str) -> Optional[tuple[float, Evidence]]:
    """``(value, evidence)`` of the latest annual figure, or ``None``."""
    answer = resolve_fact_answer(kg, f"what was {item} in the latest fiscal year", ticker)
    for ref in answer.evidence_refs if answer else ():
        value = re.search(r"Reported value=(-?[\d,]+(?:\.\d+)?)", ref.text)
        if value:
            return float(value.group(1).replace(",", "")), ref.to_evidence()
    return None


def ratios(kg: Any, ticker: str) -> list[Evidence]:
    """Price against filed earnings, and the margin, computed by code."""
    found: list[Evidence] = []
    eps, price = _filed(kg, ticker, "diluted EPS"), market.quote(ticker)
    if eps and eps[0] > 0 and price:
        price_text = re.search(r"share price ([\d,]+\.\d+)", price[0].text)
        if price_text:
            value = float(price_text.group(1).replace(",", ""))
            found.append(_external(
                f"ratio:{ticker}:pe", ticker, "Computed", "valuation",
                f"{ticker} price to earnings {value / eps[0]:.1f}: share price {value:,.2f} divided by "
                f"filed diluted EPS {eps[0]:.2f} for {eps[1].source.cite()}"))
    profit, sales = _filed(kg, ticker, "net income"), _filed(kg, ticker, "net sales")
    if profit and sales and sales[0] and profit[1].source.period_end == sales[1].source.period_end:
        found.append(_external(
            f"ratio:{ticker}:margin", ticker, "Computed", "profitability",
            f"{ticker} net margin {profit[0] / sales[0]:.1%}: net income {profit[0]:,.0f} divided by "
            f"net sales {sales[0]:,.0f}, both in millions, for {sales[1].source.cite()}"))
    return found


def recent_filings(ticker: str) -> list[Evidence]:
    """What the company filed lately, from SEC's live list; the graph may be older."""
    record = company_resolver.get_default_resolver().index.lookup_ticker(ticker)
    if record is None or not record.cik:
        return []
    document = edgar_submissions.fetch_submissions(record.cik, timeout=_TIMEOUT)
    profile = edgar_submissions.entity_profile(document, expected_cik=record.cik)
    newest = sorted(profile["recent_filings"], key=lambda f: f["filing_date"], reverse=True)
    return [
        _external(f"sec:{f['accession_number']}", ticker, "SEC EDGAR", "recent filings",
                  f"{profile['name']} filed a {f['form']} on {f['filing_date']} "
                  f"for the period {f['report_date'] or 'not stated'} "
                  f"(accession {f['accession_number']})")
        for f in newest[:_FILINGS]
    ]


def background(ticker: str, company: str) -> list[Evidence]:
    """Wikipedia's summary of the company."""
    record = company_resolver.get_default_resolver().index.lookup_ticker(ticker)
    name = (record.name if record else "") or company
    found = wikipedia_source.fetch_summary(name, cache=coldstart_sources._cache, timeout=_TIMEOUT)
    if not found:
        return []
    return [_external(f"wikipedia:{ticker}", ticker, "Wikipedia", "company background",
                      f"Wikipedia on {found['title']}: {found['extract']}")]
