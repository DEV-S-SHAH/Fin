"""Exchange documents: allow-listed fetch -> parse -> page-cited text.

Board-meeting outcomes, results PDFs and annual reports are linked from NSE/BSE
announcements. :class:`DocumentIngester` fetches one such attachment (SSRF
allow-list, https only, no redirects, size cap, PDF magic check), hands the
bytes to a :class:`DocumentParser`, and returns per-page text with a flag for
pages whose text came from OCR rather than the PDF's own text layer.

Parsers sit behind the DocumentParser seam:

* :class:`LiteParseParser` (default): LlamaIndex LiteParse, local. OCR for
  scanned pages uses LiteParse's own ``ocria-nano`` model once pulled
  (``lit models pull ocria-nano``), else Tesseract. ``FINGRAPH_OCR_BACKEND``
  forces a backend ("ocria-nano" or "tesseract").
* tests inject a fake parser.

Provenance: native text-layer pages are the filing's own words (STATED via
the source table); OCR pages are a model's transcription and are tagged
INFERRED by retrieval, so answers citing them grade QUALIFIED, not SUPPORTED.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlparse

from .config import IndiaConfig

#: Default cap on a downloaded document (annual reports run 10-20 MB).
MAX_DOCUMENT_BYTES = 25 * 1024 * 1024

#: (url, max_bytes) -> (http_status, body). Must not follow redirects.
Fetch = Callable[[str, int], "tuple[int, bytes]"]


@dataclass(frozen=True)
class PageText:
    """Text of one page; ``ocr`` is True when any of it came from OCR."""

    page: int
    text: str
    ocr: bool


@dataclass(frozen=True)
class ParsedDocument:
    url: str
    pages: tuple[PageText, ...]
    parser: str


@dataclass
class IngestResult:
    ok: bool
    document: ParsedDocument | None = None
    error: str | None = None


class DocumentParser(Protocol):
    name: str

    def parse(self, data: bytes) -> list[PageText]: ...


def _requests_fetch(url: str, max_bytes: int) -> tuple[int, bytes]:
    """Default fetch: streamed GET, no redirects, stops reading past *max_bytes*."""
    import requests

    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/pdf,*/*",
        "Referer": f"https://{urlparse(url).hostname}/",
    }
    # Redirects are refused: a 3xx could point outside the allow-list.
    with requests.get(url, headers=headers, timeout=20.0, stream=True,
                      allow_redirects=False) as resp:
        body = bytearray()
        for chunk in resp.iter_content(64 * 1024):
            body.extend(chunk)
            if len(body) > max_bytes:
                break
        return resp.status_code, bytes(body)


class DocumentIngester:
    """Fetches and parses exchange documents; caches by URL for the session."""

    def __init__(self, parser: DocumentParser, config: IndiaConfig | None = None,
                 fetch: Fetch | None = None, max_bytes: int = MAX_DOCUMENT_BYTES) -> None:
        self.parser = parser
        self.config = config or IndiaConfig()
        self._fetch = fetch or _requests_fetch
        self.max_bytes = max_bytes
        self._cache: dict[str, IngestResult] = {}

    def ingest(self, url: str) -> IngestResult:
        if url not in self._cache:
            self._cache[url] = self._ingest(url)
        return self._cache[url]

    def _ingest(self, url: str) -> IngestResult:
        parsed = urlparse(url or "")
        host = parsed.hostname or ""
        if parsed.scheme != "https" or not self.config.is_allowed_host(host):
            return IngestResult(False, error=f"SSRF: refusing {url!r} (https + India allow-list only)")
        try:
            status, body = self._fetch(url, self.max_bytes)
        except Exception as exc:  # noqa: BLE001 — network failures are reported, not raised
            return IngestResult(False, error=f"fetch failed for {url}: {exc}")
        if status != 200:
            return IngestResult(False, error=f"HTTP {status} for {url}")
        if len(body) > self.max_bytes:
            return IngestResult(False, error=f"document too large (> {self.max_bytes} bytes): {url}")
        if body.lstrip()[:5] != b"%PDF-":
            return IngestResult(False, error=f"not a PDF (blocked or HTML page?): {url}")
        try:
            pages = self.parser.parse(body)
        except Exception as exc:  # noqa: BLE001 — a bad PDF must not sink the build
            return IngestResult(False, error=f"{self.parser.name} failed on {url}: {exc}")
        kept = tuple(p for p in pages if p.text.strip())
        return IngestResult(True, ParsedDocument(url=url, pages=kept, parser=self.parser.name))


@dataclass
class LiteParseParser:
    """DocumentParser adapter for LlamaIndex LiteParse (``pip install liteparse``).

    A page is flagged ``ocr`` when any text item carries an OCR confidence
    (LiteParse sets ``confidence`` only for OCR'd text, None for native text).
    """

    ocr_backend: str | None = field(default_factory=lambda: os.environ.get("FINGRAPH_OCR_BACKEND") or None)
    ocr_enabled: bool = True
    max_pages: int = 60
    name: str = "liteparse"
    _parser: object = field(default=None, init=False, repr=False)

    def _lp(self):
        if self._parser is None:
            from liteparse import LiteParse  # optional dependency

            self._parser = LiteParse(
                ocr_enabled=self.ocr_enabled,
                ocr_backend=self.ocr_backend,
                max_pages=self.max_pages,
                quiet=True,
            )
        return self._parser

    def parse(self, data: bytes) -> list[PageText]:
        result = self._lp().parse(data)
        return [
            PageText(
                page=page.page_num,
                text=page.text or "",
                ocr=any(item.confidence is not None for item in page.text_items),
            )
            for page in result.pages
        ]


def default_ingester(config: IndiaConfig | None = None) -> DocumentIngester | None:
    """A LiteParse-backed ingester, or None when LiteParse isn't installed."""
    try:
        import liteparse  # noqa: F401
    except ImportError:
        return None
    return DocumentIngester(LiteParseParser(), config)
