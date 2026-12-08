"""Find PDFs for a company, download and parse several at once, and store each as it arrives.

Text is stored without embeddings so it is searchable at once; the caller runs
``embed_pending`` afterwards.
"""

from __future__ import annotations

import hashlib
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from typing import Callable

import psycopg

from .ingest.pdf import read_pdf
from .ingest.pipeline import Filing, ingest_filing, is_stored
from .models.embed import Embedder
from .sources import discover, sec, web

_LIMIT = 6
_PDF_BYTES = 30_000_000
_SUFFIXES = {"inc", "corp", "corporation", "co", "company", "ltd", "plc", "holdings", "group", "the", "de"}


def _document_name(candidate: discover.Candidate) -> str:
    leaf = urllib.parse.unquote(urllib.parse.urlsplit(candidate.url).path.rsplit("/", 1)[-1])
    return f"web:{hashlib.sha256(candidate.url.encode()).hexdigest()[:12]}_{leaf.replace('/', '_')}"


def _words(text: str) -> str:
    return " " + " ".join(re.findall(r"[a-z0-9]+", text.lower())) + " "


def names_company(company_name: str, pages: list[str]) -> bool:
    """The company's name appears near the front of the document."""
    core = [w for w in _words(company_name).split() if w not in _SUFFIXES]
    return bool(core) and f" {' '.join(core)} " in _words(" ".join(pages[:5]))


def _fetch_and_parse(candidate: discover.Candidate) -> tuple[list[str], date | None]:
    """Everything that needs no database, so it can run on a worker thread."""
    if candidate.origin == "sec":
        data = sec.fetch(candidate.url)
    else:
        data = web.get_allowed(candidate.url, max_bytes=_PDF_BYTES).body
    if not data.startswith(b"%PDF"):
        raise ValueError("not a PDF")
    return read_pdf(data)


def _store(conn: psycopg.Connection, company: sec.Company, candidate: discover.Candidate,
           parsed: tuple[list[str], date | None], embedder: Embedder, trusted: bool) -> int:
    pages, made = parsed
    if not trusted and not names_company(company.name, pages):
        raise ValueError(f"does not name {company.name}, so it is not stored under it")
    return ingest_filing(conn, Filing(
        company.cik, company.ticker, company.name, "PDF", candidate.filed or made or date.today(),
        _document_name(candidate), "".join(pages), pages=tuple(pages), url=candidate.url,
        source="sec" if candidate.origin == "sec" else "web"), embedder, embed=False)


def add_url(conn: psycopg.Connection, company: sec.Company, url: str, embedder: Embedder) -> int:
    """A PDF link the user chose: stored without the company-name check."""
    candidate = discover.Candidate(url, "", "search")
    return _store(conn, company, candidate, _fetch_and_parse(candidate), embedder, trusted=True)


def find_and_add(conn: psycopg.Connection, company: sec.Company, topic: str, embedder: Embedder,
                 report: Callable[[str], None], limit: int = _LIMIT) -> int:
    """Number of new PDFs stored. Each finder and file may fail alone; failures are reported."""
    found: list[discover.Candidate] = []
    site = ""
    try:
        site = discover.official_site(company.cik)
    except (web.WebError, ValueError, KeyError) as exc:
        report(f"could not look up the company website: {exc}")
    finders = [("SEC", lambda: discover.from_sec(company.cik)),
               ("web search", lambda: discover.from_search(company.name, topic))]
    if site:
        finders.append((site, lambda: discover.from_site(site, report)))
    report("looking for PDFs")
    with ThreadPoolExecutor(len(finders)) as pool:
        running = {pool.submit(finder): name for name, finder in finders}
        for done in as_completed(running):
            try:
                found.extend(done.result())
            except (sec.SecError, web.WebError, ValueError, KeyError) as exc:
                report(f"{running[done]}: {exc}")

    wanted = [c for c in discover.rank(found, topic)
              if not is_stored(conn, company.cik, _document_name(c), embedder)][:limit]
    report(f"found {len(found)} PDF links, reading {len(wanted)} new ones")
    added = 0
    with ThreadPoolExecutor(4) as pool:
        downloads = {pool.submit(_fetch_and_parse, c): c for c in wanted}
        for done in as_completed(downloads):  # the database is written from this thread only
            candidate = downloads[done]
            try:
                # SEC filings and the company's own site are known to be its documents.
                trusted = candidate.origin == "sec" or discover.on_site(candidate.url, site)
                chunks = _store(conn, company, candidate, done.result(), embedder, trusted)
            except (sec.SecError, web.WebError, ValueError) as exc:
                report(f"skipped {candidate.url}: {exc}")
                continue
            added += 1
            report(f"added {chunks} chunks from {candidate.url}")
    return added
