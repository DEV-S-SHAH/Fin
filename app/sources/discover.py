"""Find openly published PDFs about one company: SEC, its own website, and optionally web search."""

from __future__ import annotations

import json
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from typing import Callable

from .. import settings
from . import sec, web

_PAGES = 12
_PAGE_BYTES = 3_000_000
_WORTH_FOLLOWING = re.compile(r"invest|report|sustain|governance|annual|financ|filing|impact|proxy|esg", re.I)


@dataclass(frozen=True)
class Candidate:
    url: str
    title: str
    origin: str  # "sec" | "site" | "search"
    filed: date | None = None


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[list[str]] = []  # [href, text]
        self._open = False

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href") if tag == "a" else None
        if href:
            self.links.append([href, ""])
            self._open = True

    def handle_endtag(self, tag):
        if tag == "a":
            self._open = False

    def handle_data(self, data):
        if self._open:
            self.links[-1][1] += data


def _is_pdf(url: str) -> bool:
    return urllib.parse.urlsplit(url).path.lower().endswith(".pdf")


def from_sec(cik: str) -> list[Candidate]:
    """Annual reports to shareholders (form ARS) are filed as PDF."""
    refs = [r for r in sec.filings(cik) if r.form == "ARS" and r.document.lower().endswith(".pdf")]
    return [Candidate(r.url(cik), f"annual report {r.filed.year}", "sec", r.filed) for r in refs[:2]]


def official_site(cik: str) -> str:
    """The company's website according to Wikidata, which is keyed by CIK. Empty if unknown."""
    query = f'SELECT ?site WHERE {{ ?c wdt:P5531 "{cik}"; wdt:P856 ?site }} LIMIT 1'
    url = "https://query.wikidata.org/sparql?" + urllib.parse.urlencode({"format": "json", "query": query})
    found = web.request(url, max_bytes=100_000)
    if found.status != 200:
        raise web.WebError(f"Wikidata answered {found.status}")
    rows = json.loads(found.body)["results"]["bindings"]
    return rows[0]["site"]["value"].replace("http://", "https://", 1) if rows else ""


def on_site(url: str, site: str) -> bool:
    base = (urllib.parse.urlsplit(site).hostname or "").removeprefix("www.")
    host = urllib.parse.urlsplit(url).hostname or ""
    return bool(base) and (host == base or host.endswith("." + base))


def from_site(site: str, report: Callable[[str], None]) -> list[Candidate]:
    """PDF links within two clicks of the home page, following only investor and report pages."""

    def read(page: str) -> list[tuple[str, str]]:
        try:
            found = web.get_allowed(page, max_bytes=_PAGE_BYTES)
        except web.WebError as exc:
            report(str(exc))
            return []
        parser = _Links()
        parser.feed(found.body.decode("utf-8", errors="replace"))
        return [(urllib.parse.urljoin(found.url, href).split("#")[0], " ".join(text.split()))
                for href, text in parser.links]

    pdfs: dict[str, Candidate] = {}
    seen, level = {site}, [site]
    with ThreadPoolExecutor(4) as pool:
        for _ in range(3):  # home page, then two clicks
            following: list[str] = []
            for links in pool.map(read, level):
                for url, text in links:
                    if _is_pdf(url):
                        pdfs.setdefault(url, Candidate(url, text, "site"))
                    elif (url not in seen and len(seen) < _PAGES and on_site(url, site)
                          and _WORTH_FOLLOWING.search(f"{url} {text}")):
                        seen.add(url)
                        following.append(url)
            level = following
    return list(pdfs.values())


def from_search(name: str, topic: str) -> list[Candidate]:
    """Tavily web search, used only when the user has set TAVILY_API_KEY. Sends the name and topic."""
    key = settings.get("TAVILY_API_KEY")
    if not key:
        return []
    body = json.dumps({"query": f"{name} {topic} filetype:pdf", "max_results": 15}).encode()
    found = web.request("https://api.tavily.com/search", max_bytes=1_000_000, data=body,
                        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    if found.status != 200:
        raise web.WebError(f"web search answered {found.status}")
    return [Candidate(r["url"], r.get("title", ""), "search")
            for r in json.loads(found.body).get("results", []) if _is_pdf(r.get("url", ""))]


def rank(candidates: list[Candidate], topic: str) -> list[Candidate]:
    """Unique links, those naming more of the topic first; SEC copies win ties."""
    words = {w for w in re.findall(r"[a-z0-9]+", topic.lower()) if len(w) > 2}
    unique = {c.url: c for c in reversed(candidates)}

    def score(c: Candidate) -> tuple[int, int]:
        text = f"{c.title} {urllib.parse.unquote(c.url)}".lower()
        return sum(w in text for w in words), {"sec": 2, "search": 1, "site": 0}[c.origin]

    return sorted(unique.values(), key=score, reverse=True)
