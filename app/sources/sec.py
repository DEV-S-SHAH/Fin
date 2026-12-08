"""Live reads from SEC EDGAR: only its two hosts, politely, and only when a question needs it."""

from __future__ import annotations

import gzip
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date

from .. import settings

_HOSTS = {"www.sec.gov", "data.sec.gov"}
_MIN_INTERVAL = 0.15  # SEC allows 10 requests a second; stay under it
_TIMEOUT = 20
_MAX_BYTES = 60_000_000

_lock = threading.Lock()
_last = 0.0


class SecError(RuntimeError):
    """SEC could not be read. Never to be taken as "the company filed nothing"."""


@dataclass(frozen=True)
class Company:
    cik: str
    ticker: str
    name: str


@dataclass(frozen=True)
class FilingRef:
    """One entry of a filer's index: enough to decide whether to download it."""

    form: str
    filed: date
    accession: str
    document: str
    items: str  # 8-K item numbers, such as "5.02,9.01"

    def url(self, cik: str) -> str:
        # Ownership forms are listed with a stylesheet folder; the XML itself sits beside it.
        name = self.document.rsplit("/", 1)[-1] if self.document.startswith("xsl") else self.document
        return (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
                f"{self.accession.replace('-', '')}/{urllib.parse.quote(name)}")


def _allowed(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in _HOSTS or parts.port not in (None, 443):
        raise SecError(f"refusing to fetch outside SEC: {url}")


class _SecOnlyRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _allowed(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_SecOnlyRedirects)


def fetch(url: str) -> bytes:
    global _last
    _allowed(url)
    agent = settings.get("SEC_USER_AGENT")
    if not agent:
        raise SecError("SEC asks every program to identify itself. Add a line to .env such as: "
                       "SEC_USER_AGENT=YourAppName you@example.com")
    request = urllib.request.Request(url, headers={"User-Agent": agent, "Accept-Encoding": "gzip"})
    for attempt in (1, 2):
        with _lock:
            time.sleep(max(0.0, _last + _MIN_INTERVAL - time.monotonic()))
            _last = time.monotonic()
        try:
            with _opener.open(request, timeout=_TIMEOUT) as response:
                body = response.read(_MAX_BYTES + 1)
                if response.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 503) and attempt == 1:
                wait = exc.headers.get("Retry-After", "")
                time.sleep(min(int(wait), 30) if wait.isdigit() else 2)
                continue
            raise SecError(f"SEC answered {exc.code} for {url}") from exc
        except (OSError, EOFError) as exc:
            raise SecError(f"could not reach SEC: {exc}") from exc
        if len(body) > _MAX_BYTES:
            raise SecError(f"document too large: {url}")
        return body
    raise SecError(f"SEC kept refusing {url}")


def company(ticker: str) -> Company:
    wanted = ticker.strip().upper()
    for row in json.loads(fetch("https://www.sec.gov/files/company_tickers.json")).values():
        if row["ticker"].upper() == wanted:
            return Company(str(row["cik_str"]).zfill(10), wanted, row["title"])
    raise SecError(f"SEC lists no company with ticker {wanted}")


def filings(cik: str) -> list[FilingRef]:
    """The filer's recent index, newest first. Works for companies and for people."""
    recent = json.loads(fetch(f"https://data.sec.gov/submissions/CIK{cik}.json"))["filings"]["recent"]
    return [
        FilingRef(form, date.fromisoformat(filed), accession, document, items or "")
        for form, filed, accession, document, items in zip(
            recent["form"], recent["filingDate"], recent["accessionNumber"], recent["primaryDocument"],
            recent["items"])
        if document
    ]
