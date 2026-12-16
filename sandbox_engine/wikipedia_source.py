"""A company's Wikipedia summary, as a citable EXTERNAL source.

Wikipedia is not a filing and never stands in for one: its text is tagged
``EXTERNAL`` by code, so an answer resting on it grades ``QUALIFIED``. It earns
its place on a cold start by naming the company and linking a page a reader can
open to check. Only ``en.wikipedia.org`` is contacted, through the SSRF
allow-list, and a page is accepted only when its title still names the company
asked about, so a namesake is never attributed to the issuer.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
from typing import Any, Callable, Optional

from .cache_budget import DiskCache

log = logging.getLogger(__name__)

SUMMARY_URL = "https://en.wikipedia.org/api/rest_v1/page/summary/{title}"
#: A summary can change, so a cached one is trusted for a week.
TTL_SECONDS = 7 * 24 * 3600.0
_SUFFIX = re.compile(
    r"[,.\s]+(?:inc|incorporated|corp|corporation|co|company|ltd|limited|plc|llc|lp|n\.?v|s\.?a|ag|holdings?)\.?$",
    re.I)
#: What an article about a business calls its subject, in its description or opening.
_BUSINESS = re.compile(
    r"\b(company|corporation|conglomerate|manufacturer|retailer|bank|firm|business|provider|"
    r"operator|maker|developer|producer|insurer|airline|utility|chain|trust)\b", re.I)
_HEADERS = {"Accept": "application/json", "User-Agent": "FinGraph/1.0 (research tool)"}


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def title_candidates(name: str) -> list[str]:
    """Page titles to try for a registrant name such as ``SNOWFLAKE INC.``."""
    base = " ".join((name or "").replace("\\", " ").split())
    while True:
        stripped = _SUFFIX.sub("", base).strip(" ,.")
        if stripped == base or not stripped:
            break
        base = stripped
    if not base:
        return []
    pretty = base.title() if base.isupper() else base
    out: list[str] = []
    for title in (pretty, f"{pretty} (company)", f"{pretty}, Inc.", f"{pretty} Inc."):
        if title not in out:
            out.append(title)
    return out


def _accept(doc: Any, name: str) -> bool:
    """A real article about a company, whose title still names the one asked about."""
    if not isinstance(doc, dict) or doc.get("type") != "standard" or not doc.get("extract"):
        return False
    # "Apple" alone is the fruit: the title matching is not enough.
    if not _BUSINESS.search(f"{doc.get('description') or ''} {str(doc['extract'])[:300]}"):
        return False
    wanted = _words(_SUFFIX.sub("", name or ""))
    return bool(wanted) and wanted <= _words(str(doc.get("title") or ""))


def _default_get(url: str, timeout: float) -> bytes:
    from .ssrf import DEFAULT_CONFIG, safe_urlopen, validate_url

    valid, error = validate_url(url, DEFAULT_CONFIG)
    if not valid:
        raise ValueError(f"SSRF validation failed for {url}: {error}")
    with safe_urlopen(url, timeout=timeout, config=DEFAULT_CONFIG, headers=_HEADERS) as resp:
        return resp.read()


def fetch_summary(
    name: str,
    *,
    cache: Optional[DiskCache] = None,
    get: Callable[[str, float], bytes] = _default_get,
    timeout: float = 2.0,
) -> Optional[dict[str, Any]]:
    """``{title, extract, url, description}`` for *name*'s article, or ``None``.

    ``None`` means there is no article to cite (or Wikipedia could not be
    reached); the caller carries on with the filings alone.
    """
    key = (name or "").strip().lower()
    if not key:
        return None
    if cache is not None:
        hit = cache.get("wikipedia", key, ttl=TTL_SECONDS)
        if hit is not None:
            try:
                cached = json.loads(hit)
            except ValueError:
                cached = None
            if isinstance(cached, dict):
                return cached or None
    found: Optional[dict[str, Any]] = None
    reachable = True
    for title in title_candidates(name):
        url = SUMMARY_URL.format(title=urllib.parse.quote(title.replace(" ", "_"), safe="(),."))
        try:
            doc = json.loads(get(url, timeout))
        except Exception as exc:
            # A 404 is "no such page": try the next title. Anything else is an outage.
            if getattr(exc, "code", None) != 404:
                log.info("wikipedia fetch for %r failed: %s", title, exc)
                reachable = False
                break
            continue
        if _accept(doc, name):
            page = ((doc.get("content_urls") or {}).get("desktop") or {}).get("page") or ""
            found = {"title": str(doc["title"]), "extract": str(doc["extract"]),
                     "description": str(doc.get("description") or ""), "url": str(page)}
            if found["url"]:
                break
            found = None
    if cache is not None and reachable:
        # A miss is cached too ({}), so a company with no article is asked once a week.
        cache.put("wikipedia", key, json.dumps(found or {}).encode("utf-8"))
    return found
