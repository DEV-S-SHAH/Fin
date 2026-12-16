"""The sources consulted for a company outside the graph, listed so a reader can check them.

A cold-start answer is only as good as what a reader can open. This gathers, in
parallel and inside a short budget, everything that can be linked for one
issuer: its recent 10-K / 10-Q / 8-K filings on EDGAR, the XBRL facts document
its figures come from, and its Wikipedia article. The Wikipedia text becomes
``EXTERNAL`` evidence the answer may cite; the rest is a *source pack*: a list
of links returned with the answer whether or not a sentence cited each one.
Anything that cannot be reached is left out, never filled in.
"""

from __future__ import annotations

import json
import logging
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from . import env_settings
from .answer_outcome import edgar_url
from .cache_budget import DiskCache
from .provenance import EXTERNAL, Evidence, EvidenceRef, Source
from . import wikipedia_source

log = logging.getLogger(__name__)

#: One cap for the whole pack: the answer never waits longer than this for links.
PACK_BUDGET_SECONDS = env_settings.number("COLDSTART_SOURCES_BUDGET", 2.5)
CACHE_DIR = Path(env_settings.setting(
    "FINGRAPH_SOURCE_CACHE",
    str(Path(__file__).resolve().parents[1] / "data" / "cache" / "sources")))
_SUBMISSIONS_TTL = 6 * 3600.0
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="coldsources")
_cache = DiskCache(CACHE_DIR)


@dataclass
class SourcePack:
    """What was consulted for one issuer."""

    ticker: str
    wikipedia: Optional[dict[str, Any]] = None
    profile: Optional[dict[str, Any]] = None
    items: list[dict[str, str]] = field(default_factory=list)

    def evidence(self, first_tag: int) -> list[EvidenceRef]:
        """The Wikipedia summary as one EXTERNAL evidence line (none when there is no article)."""
        if not self.wikipedia:
            return []
        wiki = self.wikipedia
        source = Source(node_id=f"wikipedia:{wiki['title']}", label=f"{wiki['title']} (Wikipedia)",
                        form_type="Wikipedia", section=wiki["title"], ticker=self.ticker, url=wiki["url"])
        text = f"Wikipedia: {wiki['extract']}"
        return [EvidenceRef.from_evidence(Evidence(
            tag=f"E{first_tag}", text=text, source=source, provenance=EXTERNAL, kind="Wikipedia"))]


def _fetch_profile(cik: str, get: Optional[Callable[[str, float], bytes]], timeout: float) -> Optional[dict[str, Any]]:
    from .edgar_submissions import entity_profile, fetch_submissions

    raw = _cache.get("submissions", cik, ttl=_SUBMISSIONS_TTL)
    if raw is not None:
        try:
            return json.loads(raw)
        except ValueError:
            pass
    doc = fetch_submissions(cik, get=get, timeout=timeout)
    profile = entity_profile(doc, expected_cik=cik)
    _cache.put("submissions", cik, json.dumps(profile).encode("utf-8"))
    return profile


def _filing_url(cik: str, filing: dict[str, str]) -> str:
    return edgar_url(cik, filing.get("form", ""), filing.get("accession_number", ""))


def start(ticker: str, name: str, cik: str, *, sec_get: Optional[Callable[[str, float], bytes]] = None,
          wiki_get: Optional[Callable[[str, float], bytes]] = None) -> "Future[SourcePack]":
    """Begin gathering *ticker*'s sources on workers; :func:`collect` takes the result."""
    def run() -> SourcePack:
        pack = SourcePack(ticker=ticker)
        wiki_kwargs: dict[str, Any] = {"cache": _cache}
        if wiki_get is not None:
            wiki_kwargs["get"] = wiki_get
        wiki = _POOL.submit(wikipedia_source.fetch_summary, name, **wiki_kwargs) if name else None
        try:
            pack.profile = _fetch_profile(cik, sec_get, PACK_BUDGET_SECONDS) if cik else None
        except Exception as exc:
            log.info("submissions for %s unavailable for the source pack: %s", ticker, exc)
        try:
            pack.wikipedia = wiki.result(timeout=PACK_BUDGET_SECONDS) if wiki else None
        except Exception as exc:
            log.info("wikipedia for %s unavailable: %s", ticker, exc)
        pack.items = _items(pack, cik)
        return pack

    return _POOL.submit(run)


def collect(pending: "Future[SourcePack]", ticker: str) -> SourcePack:
    """The pack, or an empty one when it is not ready in the budget (the answer never waits on it)."""
    try:
        return pending.result(timeout=PACK_BUDGET_SECONDS)
    except Exception as exc:
        log.info("source pack for %s not ready: %s", ticker, exc)
        return SourcePack(ticker=ticker)


def _items(pack: SourcePack, cik: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for filing in (pack.profile or {}).get("recent_filings", []):
        items.append({
            "kind": "sec-filing", "provenance": "STATED",
            "title": f"{pack.ticker} {filing['form']} filed {filing.get('filing_date', '')}".strip(),
            "url": _filing_url(cik, filing),
        })
    if cik:
        digits = "".join(c for c in cik if c.isdigit()).zfill(10)
        items.append({"kind": "sec-xbrl", "provenance": "STATED",
                      "title": f"{pack.ticker} reported figures (SEC XBRL company facts)",
                      "url": f"https://data.sec.gov/api/xbrl/companyfacts/CIK{digits}.json"})
    if pack.wikipedia:
        items.append({"kind": "wikipedia", "provenance": EXTERNAL,
                      "title": f"{pack.wikipedia['title']} — Wikipedia", "url": pack.wikipedia["url"]})
    return items
