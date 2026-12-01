"""DocumentIngester: allow-listed fetch -> parse via DocumentParser -> pages.

The parser and HTTP fetch are injected, so these run offline.
"""

from india_graph.config import IndiaConfig
from india_graph.documents import DocumentIngester, PageText

PDF = b"%PDF-1.4\n...fake body..."
NSE_PDF = "https://nsearchives.nseindia.com/corporate/RELIANCE_17102026_SE.pdf"
BSE_PDF = "https://www.bseindia.com/xml-data/corpfiling/AttachLive/abc.pdf"


class FakeParser:
    name = "fake"

    def __init__(self, pages=None, raises=None):
        self.pages = pages or [PageText(page=1, text="Dividend of Rs 10 per share", ocr=False)]
        self.raises = raises
        self.calls = 0

    def parse(self, data: bytes):
        self.calls += 1
        if self.raises:
            raise self.raises
        return self.pages


def _fetch(status=200, body=PDF, log=None):
    def fetch(url, max_bytes):
        if log is not None:
            log.append((url, max_bytes))
        return status, body
    return fetch


def test_ingests_exchange_archive_pdf_into_page_cited_text():
    parser = FakeParser([
        PageText(page=1, text="Outcome of board meeting", ocr=False),
        PageText(page=2, text="Scanned signature page", ocr=True),
    ])
    result = DocumentIngester(parser, IndiaConfig(), fetch=_fetch()).ingest(NSE_PDF)
    assert result.ok, result.error
    doc = result.document
    assert doc.url == NSE_PDF and doc.parser == "fake"
    assert [(p.page, p.ocr) for p in doc.pages] == [(1, False), (2, True)]


def test_bse_attachments_are_allowed():
    assert DocumentIngester(FakeParser(), IndiaConfig(), fetch=_fetch()).ingest(BSE_PDF).ok


def test_non_allowlisted_host_is_refused_before_any_fetch():
    log = []
    ing = DocumentIngester(FakeParser(), IndiaConfig(), fetch=_fetch(log=log))
    for url in ("https://evil.example.com/a.pdf", "http://169.254.169.254/latest",
                "file:///etc/passwd", "http://nsearchives.nseindia.com/a.pdf"):
        result = ing.ingest(url)
        assert not result.ok and "SSRF" in result.error, url
    assert log == []


def test_oversized_document_is_rejected_without_parsing():
    parser = FakeParser()
    ing = DocumentIngester(parser, IndiaConfig(), fetch=_fetch(body=PDF + b"x" * 100), max_bytes=50)
    result = ing.ingest(NSE_PDF)
    assert not result.ok and "too large" in result.error
    assert parser.calls == 0


def test_non_pdf_body_is_rejected():
    result = DocumentIngester(FakeParser(), IndiaConfig(),
                              fetch=_fetch(body=b"<html>Access Denied</html>")).ingest(NSE_PDF)
    assert not result.ok and "not a PDF" in result.error


def test_http_error_and_parser_failure_are_errors_not_exceptions():
    assert "HTTP 403" in DocumentIngester(FakeParser(), IndiaConfig(),
                                          fetch=_fetch(status=403)).ingest(NSE_PDF).error
    bad = DocumentIngester(FakeParser(raises=RuntimeError("corrupt xref")), IndiaConfig(), fetch=_fetch())
    result = bad.ingest(NSE_PDF)
    assert not result.ok and "corrupt xref" in result.error


def test_same_url_is_fetched_and_parsed_once():
    log, parser = [], FakeParser()
    ing = DocumentIngester(parser, IndiaConfig(), fetch=_fetch(log=log))
    ing.ingest(NSE_PDF)
    ing.ingest(NSE_PDF)
    assert len(log) == 1 and parser.calls == 1
