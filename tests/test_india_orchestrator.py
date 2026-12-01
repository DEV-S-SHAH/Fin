"""End-to-end tests at the IndiaOrchestrator seam, with fake Source modules.

Sources yield typed records; the orchestrator writes them into the session
graph, and answer() retrieves + grades. No network.
"""

from india_graph.config import IndiaConfig
from india_graph.documents import DocumentIngester, PageText
from india_graph.orchestrator import IndiaOrchestrator
from india_graph.provenance import INFERRED, QUALIFIED, STATED, SUPPORTED
from india_graph.records import (
    Announcement,
    BoardMeeting,
    CompanyRef,
    Metric,
    ResultFiling,
    SourceResult,
)
from india_graph.resolver import TickerCINResolver

CIN = "L17110MH1973PLC019786"


class FakeSource:
    def __init__(self, name, records=(), error=None, raises=False):
        self.name = name
        self._records = list(records)
        self._error = error
        self._raises = raises
        self.seen: list[CompanyRef] = []

    def fetch(self, company: CompanyRef) -> SourceResult:
        self.seen.append(company)
        if self._raises:
            raise RuntimeError("boom")
        return SourceResult(source=self.name, records=self._records,
                            errors=[self._error] if self._error else [])


def _orch(*sources, **kw):
    config = IndiaConfig()
    resolver = TickerCINResolver(config)
    resolver.register("RELIANCE", CIN)
    kw.setdefault("document_ingester", None)
    return IndiaOrchestrator(config=config, resolver=resolver, sources=list(sources), **kw)


NSE = FakeSource("NSE", [
    BoardMeeting(meeting_date="2026-10-17", purpose="Financial Results",
                 description="To consider and approve the unaudited financial results for Q2",
                 source="NSE", source_url="https://nsearchives.nseindia.com/corporate/bm.pdf"),
    Announcement(title="Outcome of Board Meeting", date="2026-10-17",
                 category="Outcome of Board Meeting", source="NSE"),
    ResultFiling(period="Quarterly", period_start="2026-07-01", period_end="2026-09-30",
                 audited="Un-Audited", consolidated="Consolidated", source="NSE"),
])
YAHOO = FakeSource("Yahoo Finance", [
    Metric(name="Total Revenue", value=2581530000000, period="2026-09-30", source="Yahoo Finance"),
])


def test_sources_are_queried_by_symbol_and_cin():
    orch = _orch(NSE)
    orch.build_for_cin(CIN, "Reliance Industries Ltd")
    ref = NSE.seen[-1]
    assert ref.cin == CIN and ref.symbol == "RELIANCE"


def test_every_node_is_stamped_with_the_session_cin():
    graph = _orch(NSE, YAHOO).build_for_cin(CIN, "Reliance Industries Ltd")
    assert {n.get("cin") for n in graph.as_nodes()} == {CIN}


def test_board_meeting_question_is_answered_from_exchange_evidence():
    orch = _orch(NSE, YAHOO)
    graph = orch.build_for_cin(CIN, "Reliance Industries Ltd")
    result = orch.answer(graph, "When is the board meeting?")
    assert "2026-10-17" in result["answer"]
    assert "Financial Results" in result["answer"]
    assert result["verdict"] == SUPPORTED, result


def test_result_filing_gets_indian_fiscal_year():
    """Quarter ending 2026-09-30 falls in FY ending March 2027 (FYE March 31)."""
    graph = _orch(NSE).build_for_cin(CIN, "Reliance Industries Ltd")
    filing = graph.find_filings()[0]
    assert filing["fiscal_year"] == 2027
    assert filing["period_end"] == "2026-09-30"


def test_yahoo_revenue_answer_is_qualified():
    orch = _orch(YAHOO)
    graph = orch.build_for_cin(CIN, "Reliance Industries Ltd")
    result = orch.answer(graph, "What was revenue?")
    assert "2581530000000" in result["answer"]
    assert result["verdict"] == QUALIFIED, result


def test_failing_source_does_not_sink_the_others():
    orch = _orch(FakeSource("BSE", raises=True), NSE)
    graph = orch.build_for_cin(CIN, "Reliance Industries Ltd")
    assert graph.find_announcements()
    assert any("BSE" in e for e in graph.build_errors)


def test_company_name_with_periods_does_not_create_uncited_sentence():
    orch = _orch(NSE)
    graph = orch.build_for_cin(CIN, "Reliance Industries Pvt. Ltd.")
    result = orch.answer(graph, "When is the board meeting?")
    assert result["verdict"] == SUPPORTED, result


# -- exchange documents ------------------------------------------------------

OUTCOME_URL = "https://nsearchives.nseindia.com/corporate/RELIANCE_outcome.pdf"


class PagesParser:
    name = "fake"

    def __init__(self, pages):
        self.pages = pages

    def parse(self, data):
        return self.pages


def _docs(pages, fetched=None):
    def fetch(url, max_bytes):
        if fetched is not None:
            fetched.append(url)
        return 200, b"%PDF-1.7 fake"
    return DocumentIngester(PagesParser(pages), IndiaConfig(), fetch=fetch)


OUTCOME = FakeSource("NSE", [
    Announcement(title="Outcome of Board Meeting", date="2026-10-17",
                 category="Outcome of Board Meeting", source="NSE", source_url=OUTCOME_URL),
])


def test_attachment_pages_become_cited_document_chunks():
    ingester = _docs([
        PageText(page=1, text="The Board recommended a final dividend of Rs 10 per equity share.", ocr=False),
        PageText(page=2, text="Signed by the Company Secretary.", ocr=True),
    ])
    orch = _orch(OUTCOME, document_ingester=ingester)
    graph = orch.build_for_cin(CIN, "Reliance Industries Ltd")
    chunks = [n for n in graph.as_nodes() if n["type"] == "DocumentChunk"]
    assert [(c["page"], c["ocr"]) for c in chunks] == [(1, False), (2, True)]
    assert all(c["cin"] == CIN and c["source"] == "NSE" for c in chunks)

    result = orch.answer(graph, "What dividend did the board recommend?")
    assert "final dividend of Rs 10 per equity share" in result["answer"]
    assert "page 1" in result["answer"]
    assert result["verdict"] == SUPPORTED, result
    by_text = {e["text"]: e["provenance"] for e in result["evidence"]}
    assert by_text["The Board recommended a final dividend of Rs 10 per equity share."] == STATED
    assert by_text["Signed by the Company Secretary."] == INFERRED


def test_answer_leaning_on_ocr_text_is_qualified():
    ingester = _docs([PageText(page=1, text="Net profit for the quarter was Rs 19,163 crore.", ocr=True)])
    orch = _orch(OUTCOME, document_ingester=ingester)
    graph = orch.build_for_cin(CIN, "Reliance Industries Ltd")
    result = orch.answer(graph, "What was net profit for the quarter?")
    assert "19,163" in result["answer"]
    assert result["verdict"] == QUALIFIED, result


def test_document_failures_are_recorded_not_raised():
    def fetch(url, max_bytes):
        return 403, b""
    ingester = DocumentIngester(PagesParser([]), IndiaConfig(), fetch=fetch)
    graph = _orch(OUTCOME, document_ingester=ingester).build_for_cin(CIN, "Reliance Industries Ltd")
    assert graph.find_announcements()
    assert any("HTTP 403" in e for e in graph.build_errors)


def test_document_count_is_bounded_most_recent_first():
    anns = [Announcement(title=f"Ann {d}", date=f"2026-10-{d:02d}", category="General",
                         source="NSE", source_url=f"https://nsearchives.nseindia.com/c/{d}.pdf")
            for d in range(1, 11)]
    fetched: list[str] = []
    ingester = _docs([PageText(page=1, text="x", ocr=False)], fetched)
    _orch(FakeSource("NSE", anns), document_ingester=ingester, max_documents=3).build_for_cin(CIN)
    assert fetched == [f"https://nsearchives.nseindia.com/c/{d}.pdf" for d in (10, 9, 8)]


def test_every_node_carries_the_session_ticker_for_citation():
    graph = _orch(NSE, YAHOO).build_for_cin(CIN, "Reliance Industries Ltd")
    for node in graph.as_nodes():
        assert node.get("ticker") == "RELIANCE", node["type"]


def test_dated_metrics_get_indian_fiscal_year():
    graph = _orch(YAHOO).build_for_cin(CIN, "Reliance Industries Ltd")
    [rev] = graph.find_metrics("Total Revenue")
    assert rev["fiscal_year"] == 2027


def test_document_citations_link_to_the_source_pdf_page():
    ingester = _docs([
        PageText(page=1, text="Cover page.", ocr=False),
        PageText(page=2, text="The Board recommended a final dividend of Rs 10 per equity share.", ocr=False),
    ])
    orch = _orch(OUTCOME, document_ingester=ingester)
    graph = orch.build_for_cin(CIN, "Reliance Industries Ltd")
    result = orch.answer(graph, "What dividend did the board recommend?")
    [cite] = [c for c in result["citations"] if "dividend" in c["text"]]
    assert cite["url"] == OUTCOME_URL
    assert cite["page"] == 2
    [ev] = [e for e in result["evidence"] if "dividend" in e["text"]]
    assert ev["url"] == OUTCOME_URL and ev["page"] == 2


def test_non_http_source_urls_are_not_offered_as_links():
    bad = FakeSource("NSE", [
        Announcement(title="Outcome of Board Meeting", date="2026-10-17",
                     category="Outcome of Board Meeting", source="NSE",
                     source_url="javascript:alert(1)"),
    ])
    orch = _orch(bad)
    graph = orch.build_for_cin(CIN, "Reliance Industries Ltd")
    result = orch.answer(graph, "Outcome of board meeting?")
    assert all(not c.get("url") for c in result["citations"])


def test_missing_liteparse_is_reported_as_a_build_error(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "liteparse", None)  # import liteparse -> ImportError
    config = IndiaConfig()
    resolver = TickerCINResolver(config)
    resolver.register("RELIANCE", CIN)
    orch = IndiaOrchestrator(config=config, resolver=resolver, sources=[OUTCOME])
    graph = orch.build_for_cin(CIN, "Reliance Industries Ltd")
    assert any("LiteParse not installed" in e for e in graph.build_errors)


def test_explicitly_disabled_documents_are_not_reported_as_errors():
    graph = _orch(OUTCOME).build_for_cin(CIN, "Reliance Industries Ltd")
    assert not any("LiteParse" in e for e in graph.build_errors)
