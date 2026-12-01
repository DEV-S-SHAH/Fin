"""Unit tests for Slice 2: Runtime SEC EDGAR Fetching & High-Signal Document Slicing."""

import email.message
import io
import json
import time
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

from sandbox_engine.tier1_clean import (
    SectionNotFoundError,
    clean_and_truncate_section,
)
from sandbox_engine.tier1_fetch import (
    EDGARRateLimitError,
    FetchError,
    FetchTimeoutError,
    FilingNotFoundError,
    RateLimitError,
    SECRuntimeFetcher,
)


class TestTier1Fetch(unittest.TestCase):
    """Test suite for SECRuntimeFetcher and clean_and_truncate_section."""

    def setUp(self):
        self.fetcher = SECRuntimeFetcher(user_agent="TestApp test@example.com")
        self.sample_submissions = {
            "filings": {
                "recent": {
                    "form": ["10-K", "10-Q", "8-K"],
                    "accessionNumber": [
                        "0000320193-24-000106",
                        "0000320193-24-000050",
                        "0000320193-24-000010",
                    ],
                    "primaryDocument": [
                        "aapl-20240928.htm",
                        "aapl-20240629.htm",
                        "aapl-20240115.htm",
                    ],
                    "filingDate": ["2024-11-01", "2024-07-25", "2024-01-16"],
                    "reportDate": ["2024-09-28", "2024-06-29", "2024-01-15"],
                }
            }
        }
        self.sample_10k_html = (
            "<!DOCTYPE html><html><body>"
            "<div id='toc'>Table of Contents</div>"
            "<div>Item 1. Business</div>"
            "<p>The Company designs, manufactures and markets smartphones, personal computers, "
            "tablets, wearables and accessories, and sells a variety of related services.</p>"
            "<table border='1'><tr><td>Garbage table cell</td><td>Data</td></tr></table>"
            "<script>var tracker = 123;</script>"
            "<ix:nonNumeric name='us-gaap:EntityInformation'>Apple Inc.</ix:nonNumeric>"
            "<p>Our products include iPhone, Mac, iPad, and Wearables.</p>"
            "<div>Item 1A. Risk Factors</div>"
            "<p>Global economic conditions could materially adversely affect our business.</p>"
            "<div>Item 2. Properties</div>"
            "<p>We own various data centers.</p>"
            "</body></html>"
        )

    def test_exceptions_hierarchy(self):
        """Ensure exceptions conform to Zero Silent Drops typed taxonomy."""
        self.assertTrue(issubclass(FetchTimeoutError, FetchError))
        self.assertTrue(issubclass(EDGARRateLimitError, FetchError))
        self.assertTrue(issubclass(FilingNotFoundError, FetchError))
        self.assertTrue(issubclass(RateLimitError, FetchError))

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_fetch_successful_10k(self, mock_safe_urlopen):
        """Verify happy path returns raw HTML and expected metadata."""
        # Response 1: Submissions JSON
        sub_resp = MagicMock()
        sub_resp.read.return_value = json.dumps(self.sample_submissions).encode("utf-8")
        sub_resp.headers = {"Content-Encoding": "identity"}
        sub_resp.__enter__.return_value = sub_resp

        # Response 2: 10-K HTML Document
        doc_resp = MagicMock()
        doc_resp.read.return_value = self.sample_10k_html.encode("utf-8")
        doc_resp.headers = {"Content-Encoding": "identity"}
        doc_resp.__enter__.return_value = doc_resp

        mock_safe_urlopen.side_effect = [sub_resp, doc_resp]

        raw_html, metadata = self.fetcher.fetch_latest_filing_html("AAPL", form_type="10-K", timeout=2.0)

        self.assertIn("Item 1. Business", raw_html)
        self.assertEqual(metadata["ticker"], "AAPL")
        self.assertEqual(metadata["form"], "10-K")
        self.assertEqual(metadata["accession_number"], "0000320193-24-000106")
        self.assertEqual(metadata["primary_document"], "aapl-20240928.htm")
        self.assertEqual(metadata["filing_date"], "2024-11-01")
        self.assertIn("https://www.sec.gov/Archives/edgar/data/", metadata["url"])
        self.assertEqual(mock_safe_urlopen.call_count, 2)

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_rate_limit_retry_after(self, mock_safe_urlopen):
        """Assert HTTP 429 parses Retry-After header and raises EDGARRateLimitError if budget expires."""
        hdrs = email.message.EmailMessage()
        hdrs["Retry-After"] = "5"
        err_429 = urllib.error.HTTPError(
            url="https://data.sec.gov/submissions/CIK0000320193.json",
            code=429,
            msg="Too Many Requests",
            hdrs=hdrs,
            fp=io.BytesIO(b"Rate limited"),
        )
        mock_safe_urlopen.side_effect = err_429

        start = time.monotonic()
        with self.assertRaises((EDGARRateLimitError, RateLimitError)):
            self.fetcher.fetch_latest_filing_html("AAPL", form_type="10-K", timeout=2.0)
        elapsed = time.monotonic() - start

        # Should fail immediately without waiting 5 seconds because 5s > 2.0s budget
        self.assertLess(elapsed, 0.5)

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_timeout_enforcement(self, mock_safe_urlopen):
        """Mock a hanging socket and assert FetchTimeoutError is raised in <= 2.1 seconds."""
        def hanging_open(*args, **kwargs):
            time.sleep(0.3)
            raise TimeoutError("Socket read timed out")

        mock_safe_urlopen.side_effect = hanging_open

        start = time.monotonic()
        with self.assertRaises(FetchTimeoutError):
            self.fetcher.fetch_latest_filing_html("AAPL", form_type="10-K", timeout=0.25)
        elapsed = time.monotonic() - start

        self.assertLessEqual(elapsed, 2.1)

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_filing_not_found_on_absent_form(self, mock_safe_urlopen):
        """Verify FilingNotFoundError is raised when target form type is absent in submissions."""
        sub_resp = MagicMock()
        sub_resp.read.return_value = json.dumps(self.sample_submissions).encode("utf-8")
        sub_resp.headers = {"Content-Encoding": "identity"}
        sub_resp.__enter__.return_value = sub_resp
        mock_safe_urlopen.return_value = sub_resp

        with self.assertRaises(FilingNotFoundError):
            self.fetcher.fetch_latest_filing_html("AAPL", form_type="20-F", timeout=2.0)

    def test_section_clean_and_token_cap(self):
        """Pass sample 10-K HTML with Item 1 and Item 1A; verify Item 1 is cleanly extracted and capped."""
        # Create a document where Item 1 has narrative text repeated to exceed 30,000 characters
        sentence = (
            "The Company designs and markets consumer electronics and software services globally. "
            "Our primary revenue drivers include hardware devices and subscription ecosystems. "
        )
        long_body = sentence * 300  # ~50,000 chars

        html = (
            "<html><body>"
            "<div>Item 1. Business</div>"
            "<script>var tracker = 'skip me';</script>"
            "<style>.hide { display: none; }</style>"
            "<table><tr><td>Skip this table data</td></tr></table>"
            f"<p>{long_body}</p>"
            "<ix:nonNumeric name='dei:Entity'>Some Tag Text</ix:nonNumeric>"
            "<div>Item 1A. Risk Factors</div>"
            "<p>Risk factors must NOT be in the Item 1 extract.</p>"
            "</body></html>"
        )

        cleaned = clean_and_truncate_section(html, form_type="10-K", max_tokens=6000)

        # 1. Output must not be empty
        self.assertTrue(len(cleaned) > 0)
        # 2. Hard character stop at max_tokens * 4 = 24,000 chars
        self.assertLessEqual(len(cleaned), 24000)
        # 3. Item 1A should NOT be included
        self.assertNotIn("Risk factors must NOT", cleaned)
        # 4. Markup/tables/scripts must be stripped
        self.assertNotIn("<table", cleaned)
        self.assertNotIn("Skip this table data", cleaned)
        self.assertNotIn("<script", cleaned)
        self.assertNotIn("tracker = 'skip me'", cleaned)
        self.assertNotIn("<ix:nonNumeric", cleaned)
        # 5. Preserves complete sentences at the truncation boundary
        self.assertTrue(cleaned.endswith(".") or cleaned.endswith("!") or cleaned.endswith("?"))

    def test_section_not_found_raises_exception(self):
        """Verify SectionNotFoundError is raised if Item 1 / Item 2 cannot be found."""
        html_without_items = "<html><body><h1>Annual Report</h1><p>General intro without standard items.</p></body></html>"
        with self.assertRaises(SectionNotFoundError):
            clean_and_truncate_section(html_without_items, form_type="10-K")


if __name__ == "__main__":
    unittest.main()


def _resp(body: bytes) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = body
    resp.headers = {"Content-Encoding": "identity"}
    resp.__enter__.return_value = resp
    return resp


def _submissions(rows: list[tuple[str, str, str]]) -> bytes:
    """``rows`` of (form, accession, primary document), newest first."""
    return json.dumps({"filings": {"recent": {
        "form": [r[0] for r in rows],
        "accessionNumber": [r[1] for r in rows],
        "primaryDocument": [r[2] for r in rows],
        "filingDate": ["2026-11-25"] * len(rows),
        "reportDate": [""] * len(rows),
    }}}).encode("utf-8")


class TestBestFilingSelection(unittest.TestCase):
    """A company that has just listed has a prospectus but no annual report yet."""

    def setUp(self):
        self.fetcher = SECRuntimeFetcher(user_agent="TestApp test@example.com")

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_newly_listed_issuer_gets_its_final_prospectus(self, mock_open):
        subs = _submissions([
            ("8-K", "0001628280-26-075973", "ant-20261119.htm"),
            ("4", "0001628280-26-075000", "form4.xml"),
            ("424B4", "0001628280-26-074944", "anthropicpbc-424b4.htm"),
            ("S-1/A", "0001628280-26-074338", "anthropicpbc-sx1ax3.htm"),
            ("S-1", "0001628280-26-067168", "anthropicpbc-sx1.htm"),
        ])
        mock_open.side_effect = [_resp(subs), _resp(b"<html>prospectus</html>")]

        html, meta = self.fetcher.fetch_best_filing_html("2130357", timeout=2.0)

        self.assertEqual(html, "<html>prospectus</html>")
        self.assertEqual(meta["form"], "424B4")
        self.assertEqual(meta["accession_number"], "0001628280-26-074944")
        self.assertTrue(meta["url"].endswith("/2130357/000162828026074944/anthropicpbc-424b4.htm"))
        self.assertEqual(mock_open.call_count, 2)  # one submissions call, one document

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_annual_report_beats_newer_quarterly_and_prospectus(self, mock_open):
        subs = _submissions([
            ("10-Q", "0000000001-26-000003", "q.htm"),
            ("424B4", "0000000001-26-000002", "p.htm"),
            ("10-K", "0000000001-26-000001", "k.htm"),
        ])
        mock_open.side_effect = [_resp(subs), _resp(b"<html>k</html>")]

        _html, meta = self.fetcher.fetch_best_filing_html("JPM", timeout=2.0)

        self.assertEqual(meta["form"], "10-K")

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_foreign_private_issuer_gets_its_20f(self, mock_open):
        subs = _submissions([
            ("6-K", "0000000002-26-000002", "six.htm"),
            ("20-F", "0000000002-26-000001", "twenty.htm"),
        ])
        mock_open.side_effect = [_resp(subs), _resp(b"<html>20f</html>")]

        _html, meta = self.fetcher.fetch_best_filing_html("0000000002", timeout=2.0)

        self.assertEqual(meta["form"], "20-F")

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_no_narrative_filing_is_not_found_without_fetching_a_document(self, mock_open):
        subs = _submissions([
            ("8-K", "0000000003-26-000002", "e.htm"),
            ("4", "0000000003-26-000001", "f4.xml"),
        ])
        mock_open.side_effect = [_resp(subs)]

        with self.assertRaises(FilingNotFoundError):
            self.fetcher.fetch_best_filing_html("0000000003", timeout=2.0)
        self.assertEqual(mock_open.call_count, 1)


class TestNonAnnualReportSections(unittest.TestCase):
    """Cold start must read the narrative of whatever form the issuer filed."""

    PROSPECTUS = (
        "<html><body>"
        "<p>Subject to completion. 50,000,000 Shares Class A Common Stock</p>"
        "<p>TABLE OF CONTENTS</p>"
        "<table><tr><td>PROSPECTUS SUMMARY</td><td>5</td></tr>"
        "<tr><td>RISK FACTORS</td><td>30</td></tr>"
        "<tr><td>BUSINESS</td><td>186</td></tr></table>"
        "<p>Prospectus Summary 5 Risk Factors 30 Business 186</p>"
        "<h2>PROSPECTUS SUMMARY</h2>"
        "<p>We are an AI safety and research company that builds reliable, "
        "interpretable, and steerable AI systems.</p>"
        "<p>Our revenue grew substantially in the nine months ended September 30, 2026.</p>"
        "<h2>RISK FACTORS</h2>"
        "<p>Investing in our Class A common stock involves a high degree of risk.</p>"
        "</body></html>"
    )

    def test_final_prospectus_reads_the_summary_body_not_the_contents_page(self):
        text = clean_and_truncate_section(self.PROSPECTUS, form_type="424B4")

        self.assertIn("AI safety and research company", text)
        self.assertIn("nine months ended September 30, 2026", text)
        self.assertNotIn("Risk Factors 30", text)
        self.assertNotIn("Subject to completion", text)

    def test_registration_statement_is_read_the_same_way(self):
        text = clean_and_truncate_section(self.PROSPECTUS, form_type="S-1/A")

        self.assertTrue(text.startswith("PROSPECTUS SUMMARY"))

    def test_prospectus_without_a_summary_raises(self):
        with self.assertRaises(SectionNotFoundError):
            clean_and_truncate_section(
                "<html><body><p>Exhibit only.</p></body></html>", form_type="424B4"
            )

    def test_20f_reads_item_4_information_on_the_company(self):
        html_20f = (
            "<html><body>"
            "<div>Item 3. Key Information</div><p>Selected data.</p>"
            "<div>Item 4. Information on the Company</div>"
            "<p>We are the world's largest dedicated semiconductor foundry.</p>"
            "<div>Item 5. Operating and Financial Review and Prospects</div>"
            "<p>Revenue increased.</p>"
            "</body></html>"
        )
        text = clean_and_truncate_section(html_20f, form_type="20-F")

        self.assertIn("largest dedicated semiconductor foundry", text)
        self.assertNotIn("Selected data", text)
        self.assertNotIn("Revenue increased", text)

    def test_contents_page_with_heavy_inline_styling_is_still_skipped(self):
        # Workiva-rendered prospectuses (Anthropic's 424B4) put ~600 bytes of
        # positioned <div>/<font> markup between an entry and its page number.
        style = '<div style="left:432.75pt;position:absolute;top:12.75pt;width:35.25pt">' * 8
        html_doc = (
            "<html><body><table><tr><td><a href='#s'>PROSPECTUS SUMMARY</a></td>"
            f"<td>{style}<a href='#s'>5</a>{'</div>' * 8}</td></tr></table>"
            "<div><font>Prospectus Summary</font></div>"
            "<p>This summary highlights selected information.</p>"
            "</body></html>"
        )
        text = clean_and_truncate_section(html_doc, form_type="424B4")

        self.assertTrue(text.startswith("Prospectus Summary"))
        self.assertIn("This summary highlights", text)


def _sample_resolver():
    from pathlib import Path
    from sandbox_engine.company_resolver import CompanyIndex, CompanyResolver

    fixtures = Path(__file__).parent / "fixtures"
    index = CompanyIndex.from_sec_payload(
        json.loads((fixtures / "company_tickers_sample.json").read_text()))
    return CompanyResolver(index=index, edgar_fetch=lambda name: b"")


class TestColdStartReliability(unittest.TestCase):
    """A cold start must not fail on the network work it can avoid."""

    def setUp(self):
        from sandbox_engine.company_resolver import set_default_resolver

        set_default_resolver(_sample_resolver())
        self.addCleanup(set_default_resolver, None)
        self.fetcher = SECRuntimeFetcher(user_agent="TestApp test@example.com")

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_a_ticker_outside_the_builtin_table_resolves_from_the_local_index(self, mock_open):
        """SNOW is not in DEFAULT_TICKER_CIK. Resolving it used to download all of
        company_tickers.json inside the 2.5 s budget; when that was slow the
        error was swallowed and reported as FilingNotFoundError."""
        subs = _submissions([("10-K", "0001640147-26-000010", "snow-20260131.htm")])
        mock_open.side_effect = [_resp(subs), _resp(b"<html>10-K</html>")]

        _html, meta = self.fetcher.fetch_best_filing_html("SNOW", timeout=2.0)

        urls = [call.args[0] for call in mock_open.call_args_list]
        self.assertFalse(any("company_tickers.json" in u for u in urls), urls)
        self.assertIn("CIK0001640147.json", urls[0])
        self.assertEqual(meta["cik"], "0001640147")


class _StreamResp:
    """A response whose ``read(n)`` returns at most *n* bytes, like a socket."""

    def __init__(self, body: bytes, encoding: str = "identity"):
        self._buf = io.BytesIO(body)
        self.headers = {"Content-Encoding": encoding}
        self.status = 200
        self.requested: list = []

    def read(self, n=-1):
        self.requested.append(n)
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestBoundedDocumentRead(unittest.TestCase):
    """A 14 MB prospectus must not have to arrive whole inside the 2.5 s budget."""

    def setUp(self):
        self.fetcher = SECRuntimeFetcher(user_agent="TestApp test@example.com", max_document_bytes=1000)
        self.subs = _submissions([("424B4", "0001628280-26-074944", "big.htm")])

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_only_the_first_bytes_of_a_huge_document_are_read(self, mock_open):
        doc = _StreamResp(b"<p>Prospectus Summary</p>" + b"x" * 50_000)
        mock_open.side_effect = [_resp(self.subs), doc]

        html, meta = self.fetcher.fetch_best_filing_html("2130357", timeout=2.0)

        self.assertEqual(len(html), 1000)
        self.assertTrue(html.startswith("<p>Prospectus Summary</p>"))
        self.assertTrue(meta["truncated"])
        self.assertLessEqual(sum(n for n in doc.requested if n and n > 0), 1001)

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_a_gzip_document_is_cut_after_decompression(self, mock_open):
        import gzip

        body = b"<p>Item 1. Business</p>" + b"y" * 200_000
        doc = _StreamResp(gzip.compress(body), encoding="gzip")
        mock_open.side_effect = [_resp(self.subs), doc]

        html, meta = self.fetcher.fetch_best_filing_html("2130357", timeout=2.0)

        self.assertEqual(html.encode(), body[:1000])
        self.assertTrue(meta["truncated"])

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_a_small_document_is_read_whole(self, mock_open):
        mock_open.side_effect = [_resp(self.subs), _StreamResp(b"<html>short</html>")]
        html, meta = self.fetcher.fetch_best_filing_html("2130357", timeout=2.0)
        self.assertEqual(html, "<html>short</html>")
        self.assertFalse(meta["truncated"])


class TestFilingCache(unittest.TestCase):
    """A filing fetched once is answered from disk; it never changes once filed."""

    def setUp(self):
        import tempfile

        self.dir = tempfile.mkdtemp()
        self.subs = _submissions([("424B4", "0001628280-26-074944", "big.htm")])

    def _fetcher(self, **kw):
        return SECRuntimeFetcher(user_agent="TestApp test@example.com", cache_dir=self.dir, **kw)

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_the_second_ask_makes_no_network_call(self, mock_open):
        mock_open.side_effect = [_resp(self.subs), _resp(b"<html>prospectus</html>")]
        first = self._fetcher().fetch_best_filing_html("2130357", timeout=2.0)

        mock_open.side_effect = AssertionError("network used on a cached filing")
        second = self._fetcher().fetch_best_filing_html("2130357", timeout=2.0)

        self.assertEqual(first, second)

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_a_stale_submissions_index_is_refetched_but_the_document_is_not(self, mock_open):
        import os

        mock_open.side_effect = [_resp(self.subs), _resp(b"<html>prospectus</html>")]
        self._fetcher(submissions_ttl=60).fetch_best_filing_html("2130357", timeout=2.0)
        for name in os.listdir(self.dir):
            if name.startswith("submissions-"):
                path = os.path.join(self.dir, name)
                os.utime(path, (time.time() - 3600, time.time() - 3600))

        mock_open.side_effect = [_resp(self.subs)]
        html, _ = self._fetcher(submissions_ttl=60).fetch_best_filing_html("2130357", timeout=2.0)
        self.assertEqual(html, "<html>prospectus</html>")
        self.assertEqual(mock_open.call_count, 3)

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_cache_writes_leave_no_partial_files(self, mock_open):
        import os

        mock_open.side_effect = [_resp(self.subs), _resp(b"<html>prospectus</html>")]
        self._fetcher().fetch_best_filing_html("2130357", timeout=2.0)
        self.assertFalse([n for n in os.listdir(self.dir) if n.endswith(".tmp")])

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_without_a_cache_dir_nothing_is_written(self, mock_open):
        mock_open.side_effect = [_resp(self.subs), _resp(b"<html>p</html>")]
        SECRuntimeFetcher(user_agent="TestApp test@example.com").fetch_best_filing_html("2130357", timeout=2.0)
        mock_open.side_effect = [_resp(self.subs), _resp(b"<html>p</html>")]
        SECRuntimeFetcher(user_agent="TestApp test@example.com").fetch_best_filing_html("2130357", timeout=2.0)
        self.assertEqual(mock_open.call_count, 4)


class TestRelaxedBudgetForWarmup(unittest.TestCase):
    """The request path keeps the 2.5 s SLA; only an explicit warm-up relaxes it."""

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_the_default_fetcher_keeps_the_sla_socket_timeout(self, mock_open):
        from sandbox_engine.tier1_fetch import MAX_SOCKET_TIMEOUT_SECONDS

        subs = _submissions([("10-K", "0000320193-24-000106", "a.htm")])
        mock_open.side_effect = [_resp(subs), _resp(b"<html/>")]
        SECRuntimeFetcher(user_agent="T t@e.com").fetch_best_filing_html("2130357", timeout=30.0)
        self.assertTrue(all(c.kwargs["timeout"] <= MAX_SOCKET_TIMEOUT_SECONDS for c in mock_open.call_args_list))

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_a_warmup_fetcher_may_wait_longer(self, mock_open):
        subs = _submissions([("10-K", "0000320193-24-000106", "a.htm")])
        mock_open.side_effect = [_resp(subs), _resp(b"<html/>")]
        SECRuntimeFetcher(user_agent="T t@e.com", total_budget=20.0, socket_timeout=10.0) \
            .fetch_best_filing_html("2130357", timeout=20.0)
        self.assertTrue(any(c.kwargs["timeout"] > 5.0 for c in mock_open.call_args_list))


def _http_error(code, retry_after=None):
    hdrs = email.message.Message()
    if retry_after is not None:
        hdrs["Retry-After"] = str(retry_after)
    return urllib.error.HTTPError("https://www.sec.gov/x", code, "err", hdrs, io.BytesIO(b""))


class _TrickleResp(_StreamResp):
    """Sends a little at a time, slowly: each read is within the socket timeout."""

    def read(self, n=-1):
        time.sleep(0.15)
        return super().read(n)


class TestReviewFindings(unittest.TestCase):
    """Defects the code review found in the first version of the bounded fetch."""

    def setUp(self):
        import tempfile

        self.dir = tempfile.mkdtemp()
        self.subs = _submissions([("424B4", "0001628280-26-074944", "big.htm")])

    @patch("sandbox_engine.tier1_fetch.time.sleep", lambda s: None)
    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_a_rate_limited_retry_keeps_the_byte_cap(self, mock_open):
        big = _StreamResp(b"z" * 50_000)
        mock_open.side_effect = [_resp(self.subs), _http_error(429, 0), big]
        fetcher = SECRuntimeFetcher(user_agent="T t@e.com", max_document_bytes=1000)
        html, meta = fetcher.fetch_best_filing_html("2130357", timeout=2.0)
        self.assertEqual(len(html), 1000)
        self.assertTrue(meta["truncated"])

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_gzip_inflation_is_capped_per_chunk(self, mock_open):
        import gzip

        bomb = gzip.compress(b"\0" * 20_000_000)  # tiny on the wire, 20 MB inflated
        mock_open.side_effect = [_resp(self.subs), _StreamResp(bomb, encoding="gzip")]
        fetcher = SECRuntimeFetcher(user_agent="T t@e.com", max_document_bytes=1000)
        html, meta = fetcher.fetch_best_filing_html("2130357", timeout=2.0)
        self.assertEqual(len(html), 1000)
        self.assertTrue(meta["truncated"])

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_a_trickling_server_cannot_exceed_the_budget(self, mock_open):
        mock_open.side_effect = [_resp(self.subs), _TrickleResp(b"t" * 1_000_000)]
        fetcher = SECRuntimeFetcher(user_agent="T t@e.com", total_budget=0.5)
        started = time.monotonic()
        with self.assertRaises(FetchTimeoutError):
            fetcher.fetch_best_filing_html("2130357", timeout=0.5)
        self.assertLess(time.monotonic() - started, 0.9)

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_a_complete_cached_copy_supersedes_a_cut_one(self, mock_open):
        body = b"<p>Item 1. Business</p>" + b"b" * 5000
        mock_open.side_effect = [_resp(self.subs), _StreamResp(body)]
        SECRuntimeFetcher(user_agent="T t@e.com", cache_dir=self.dir, max_document_bytes=1000) \
            .fetch_best_filing_html("2130357", timeout=2.0)
        # A warm-up with a larger cap refetches the document and stores it whole.
        mock_open.side_effect = [_StreamResp(body)]
        SECRuntimeFetcher(user_agent="T t@e.com", cache_dir=self.dir, max_document_bytes=10_000) \
            .fetch_best_filing_html("2130357", timeout=2.0)
        # The request path then serves the complete copy from disk.
        mock_open.side_effect = AssertionError("network used")
        html, meta = SECRuntimeFetcher(user_agent="T t@e.com", cache_dir=self.dir, max_document_bytes=1000) \
            .fetch_best_filing_html("2130357", timeout=2.0)
        self.assertEqual(html.encode(), body)
        self.assertFalse(meta["truncated"])

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_an_unparseable_submissions_index_is_not_cached(self, mock_open):
        mock_open.side_effect = [_resp(b"<html>Request Rate Threshold Exceeded</html>")]
        fetcher = SECRuntimeFetcher(user_agent="T t@e.com", cache_dir=self.dir)
        with self.assertRaises(FetchError):
            fetcher.fetch_best_filing_html("2130357", timeout=2.0)
        mock_open.side_effect = [_resp(self.subs), _resp(b"<html>ok</html>")]
        html, _ = fetcher.fetch_best_filing_html("2130357", timeout=2.0)
        self.assertEqual(html, "<html>ok</html>")


class TestTickerResolutionFailures(unittest.TestCase):
    """A slow ticker list is a retryable outage, not "company not found"."""

    def setUp(self):
        import tempfile
        from sandbox_engine.company_resolver import set_default_resolver

        set_default_resolver(_sample_resolver())  # does not list ZZZQ
        self.addCleanup(set_default_resolver, None)
        self.dir = tempfile.mkdtemp()

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_a_timed_out_ticker_list_is_a_timeout(self, mock_open):
        import socket

        mock_open.side_effect = socket.timeout("timed out")
        with self.assertRaises(FetchTimeoutError):
            SECRuntimeFetcher(user_agent="T t@e.com").fetch_best_filing_html("ZZZQ", timeout=2.0)

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_a_ticker_absent_from_the_list_is_not_found(self, mock_open):
        mock_open.side_effect = [_resp(json.dumps({"0": {"cik_str": 1, "ticker": "AAA", "title": "A"}}).encode())]
        with self.assertRaises(FilingNotFoundError):
            SECRuntimeFetcher(user_agent="T t@e.com").fetch_best_filing_html("ZZZQ", timeout=2.0)

    @patch("sandbox_engine.tier1_fetch.safe_urlopen")
    def test_the_ticker_list_is_cached_across_fetchers(self, mock_open):
        tickers = json.dumps({"0": {"cik_str": 2130357, "ticker": "ZZZQ", "title": "Z"}}).encode()
        subs = _submissions([("424B4", "0001628280-26-074944", "z.htm")])
        mock_open.side_effect = [_resp(tickers), _resp(subs), _resp(b"<html/>")]
        SECRuntimeFetcher(user_agent="T t@e.com", cache_dir=self.dir).fetch_best_filing_html("ZZZQ", timeout=2.0)
        mock_open.side_effect = AssertionError("network used")
        _html, meta = SECRuntimeFetcher(user_agent="T t@e.com", cache_dir=self.dir).fetch_best_filing_html("ZZZQ", timeout=2.0)
        self.assertEqual(meta["cik"], "0002130357")


class TestRetryableErrors(unittest.TestCase):
    def test_only_transient_failures_are_retryable(self):
        from sandbox_engine.tier1_fetch import EDGARRateLimitError, TransientFetchError, is_transient

        self.assertTrue(is_transient(FetchTimeoutError("t")))
        self.assertTrue(is_transient(EDGARRateLimitError("429")))
        self.assertTrue(is_transient(TransientFetchError("HTTP 503")))
        self.assertFalse(is_transient(FetchError("SSRF validation failed for http://x")))
        self.assertFalse(is_transient(FilingNotFoundError("no 10-K")))
        self.assertFalse(is_transient(ValueError("x")))
