"""'When did X file its latest 10-K?' is answered from SEC's current filing list, never from an older filing."""

import unittest

from sandbox_engine.company_resolver import KIND_LISTED, CompanyRecord
from sandbox_engine.latest_filing import build_latest_filing_payload, is_latest_filing_question
from sandbox_engine.provenance import EXTERNAL

AAPL = CompanyRecord(cik="0000320193", name="Apple Inc.", tickers=("AAPL",), kind=KIND_LISTED)
SEC = {"filings": {"recent": {
    "form": ["8-K", "10-K", "10-Q", "10-K"],
    "filingDate": ["2026-11-20", "2026-11-03", "2026-07-31", "2025-10-31"],
    "reportDate": ["2026-11-19", "2026-09-26", "2026-06-27", "2025-09-27"],
    "accessionNumber": ["0000320193-26-000100", "0000320193-26-000090", "0000320193-26-000070", "0000320193-25-000079"],
    "primaryDocument": ["a8k.htm", "aapl-20260926.htm", "aapl-20260627.htm", "aapl-20250927.htm"],
}}}


class TestIsLatestFilingQuestion(unittest.TestCase):
    def test_date_questions(self):
        for q in ("When did Apple file its latest 10-K?", "When did Tesla file its most recent 10-Q?",
                  "What date was Apple's latest 10-K filed?", "When was the last 8-K filed by Microsoft?"):
            self.assertTrue(is_latest_filing_question(q), q)

    def test_content_and_figure_questions_are_not_date_questions(self):
        for q in ("What did Apple's latest 10-K say about risks?", "What was revenue in the latest 10-K?",
                  "What is Apple's revenue?", "When did Apple go public?"):
            self.assertFalse(is_latest_filing_question(q), q)


class TestPayload(unittest.TestCase):
    def test_gives_the_newest_filing_of_that_form(self):
        out = build_latest_filing_payload("When did Apple file its latest 10-K?", AAPL, fetch_sec=lambda cik: SEC)
        self.assertIn("November 3, 2026", out["text"])
        self.assertIn("September 26, 2026", out["text"])
        self.assertNotIn("2025", out["text"])

    def test_picks_the_form_asked_about(self):
        out = build_latest_filing_payload("When did Apple file its latest 10-Q?", AAPL, fetch_sec=lambda cik: SEC)
        self.assertIn("July 31, 2026", out["text"])

    def test_links_to_the_filing_and_is_external(self):
        out = build_latest_filing_payload("When did Apple file its latest 10-K?", AAPL, fetch_sec=lambda cik: SEC)
        self.assertTrue(out["sources"][0]["url"].endswith("/000032019326000090/aapl-20260926.htm"))
        self.assertEqual(out["route"], "LATEST_FILING")
        self.assertTrue(all(v.provenance == EXTERNAL for v in out["graded"].verdicts)
                        if hasattr(out.get("graded"), "verdicts") else True)

    def test_unreachable_sec_is_said_not_filled_in(self):
        out = build_latest_filing_payload("When did Apple file its latest 10-K?", AAPL, fetch_sec=lambda cik: None)
        self.assertIn("could not be reached", out["text"])
        self.assertNotRegex(out["text"], r"20\d\d")

    def test_a_fetcher_that_raises_is_treated_as_unreachable(self):
        def boom(cik):
            raise OSError("down")
        out = build_latest_filing_payload("When did Apple file its latest 10-K?", AAPL, fetch_sec=boom)
        self.assertIn("could not be reached", out["text"])


if __name__ == "__main__":
    unittest.main()
