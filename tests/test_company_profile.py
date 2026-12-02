"""A profile question -- "what is X", "tell me about X", "is X listed?" -- is answered
from SEC's registry and the web, tagged EXTERNAL by code, without waiting on a
filing. Fetchers are injected: no test touches the network.
"""

import json
import unittest
from pathlib import Path

from sandbox_engine.company_profile import (
    PROFILE_ROUTE,
    build_profile_payload,
    is_profile_question,
)
from sandbox_engine.company_resolver import (
    KIND_LISTED,
    KIND_PRIVATE_UNLISTED,
    KIND_UNLISTED_FILER,
    CompanyIndex,
    CompanyRecord,
    CompanyResolver,
    set_default_resolver,
)
from sandbox_engine.provenance import EXTERNAL, GAP

SNOW = CompanyRecord(cik="0001640147", name="Snowflake Inc.", tickers=("SNOW",), kind=KIND_LISTED)
SEC_SNOW = {
    "name": "Snowflake Inc.", "tickers": ["SNOW"], "exchanges": ["NYSE"],
    "sic": "7372", "sicDescription": "Services-Prepackaged Software",
    "fiscalYearEnd": "0131", "stateOfIncorporation": "DE",
}
WEB_SNOW = {"exchange": "NYSE", "sector": "Technology", "industry": "Software\u2014Application"}


def _never(*_a, **_k):
    raise AssertionError("fetcher must not be called")


class TestIsProfileQuestion(unittest.TestCase):
    def test_profile_shaped_questions(self):
        for q in ("What is Snowflake?", "tell me about snowflake", "who is Tesla",
                  "what is this what doea anthropic do", "Is Snowflake listed?",
                  "is rivian a public company", "basic info on Rivian",
                  "Which exchange is Snowflake on?"):
            with self.subTest(q=q):
                self.assertTrue(is_profile_question(q))

    def test_figure_and_period_questions_are_not_profile_questions(self):
        for q in ("What was Apple's total net sales in fiscal 2026?",
                  "What is Snowflake's revenue?", "tell me about Tesla's net income",
                  "What is the P/E ratio?", "How does Apple's revenue break down?",
                  "who are Snowflake's competitors", "What did Snowflake report for R&D?"):
            with self.subTest(q=q):
                self.assertFalse(is_profile_question(q))


class TestListedCompanyProfile(unittest.TestCase):
    def setUp(self):
        self.payload = build_profile_payload(
            "what is snowflake", SNOW,
            fetch_sec=lambda cik: SEC_SNOW, fetch_summary=lambda t: WEB_SNOW)

    def test_says_it_is_listed_and_where(self):
        text = self.payload["text"]
        self.assertIn("Snowflake Inc.", text)
        self.assertRegex(text, r"listed|publicly traded")
        self.assertIn("NYSE", text)
        self.assertIn("SNOW", text)

    def test_gives_the_basics(self):
        text = self.payload["text"]
        self.assertIn("Services-Prepackaged Software", text)
        self.assertIn("January 31", text)             # fiscalYearEnd 0131, from SEC
        self.assertIn("Technology", text)
        self.assertIn("Software\u2014Application", text)

    def test_invites_a_financial_question(self):
        self.assertRegex(self.payload["text"], r"(?i)ask about .*financials|revenue")

    def test_every_sentence_is_external_so_the_verdict_is_qualified(self):
        self.assertEqual(self.payload["verdict"], "QUALIFIED")
        self.assertTrue(self.payload["provenance"])
        self.assertTrue(all(v["provenance"] == EXTERNAL for v in self.payload["provenance"]))
        self.assertFalse(self.payload["gap"])
        self.assertEqual(self.payload["used_tags"], [])

    def test_the_company_is_drawn_in_the_graph_pane(self):
        g = self.payload["graph"]
        self.assertEqual(g["seeds"], ["SNOW"])
        self.assertEqual([(n["id"], n["type"]) for n in g["nodes"]], [("SNOW", "Company")])

    def test_route_and_issuer(self):
        self.assertEqual(self.payload["route"], PROFILE_ROUTE)
        self.assertEqual(self.payload["ticker"], "SNOW")
        self.assertEqual(self.payload["intent"], "profile")

    def test_sources_name_where_it_came_from(self):
        blob = json.dumps(self.payload["sources"]).lower()
        self.assertIn("sec", blob)
        self.assertIn("yahoo", blob)

    def test_every_source_links_to_the_page_it_came_from(self):
        """The studio shows each source as a card with that site's logo, which
        needs the page's address, not just its name."""
        urls = {src["kind"]: src["url"] for src in self.payload["sources"]}
        self.assertTrue(urls["sec"].startswith("https://www.sec.gov/"), urls)
        self.assertIn("CIK=", urls["sec"])
        self.assertEqual(urls["web"], "https://finance.yahoo.com/quote/SNOW")


class TestWebOnly(unittest.TestCase):
    """SEC's own record needs a registered User-Agent; Yahoo's search does not."""

    def test_exchange_and_sector_come_from_the_web_when_sec_is_unreachable(self):
        p = build_profile_payload(
            "what is snowflake", SNOW, fetch_sec=lambda c: None,
            fetch_summary=lambda t: {"exchange": "NYSE", "sector": "Technology",
                                     "industry": "Software\u2014Application"})
        self.assertIn("NYSE", p["text"])
        self.assertIn("Technology", p["text"])
        self.assertIn("Software\u2014Application", p["text"])
        self.assertNotIn("could not be retrieved from the web", p["text"])


class TestYahooSearchParsing(unittest.TestCase):
    def test_the_matching_symbol_is_picked_and_others_ignored(self):
        from sandbox_engine.company_profile import fetch_web_summary
        payload = json.dumps({"quotes": [
            {"symbol": "SNOWX", "exchDisp": "OTC", "sector": "Wrong", "industry": "Wrong"},
            {"symbol": "SNOW", "exchDisp": "NYSE", "sector": "Technology",
             "industry": "Software\u2014Application", "longname": "Snowflake Inc."},
        ]}).encode()
        out = fetch_web_summary("SNOW", http_get=lambda url, timeout: payload)
        self.assertEqual(out["exchange"], "NYSE")
        self.assertEqual(out["sector"], "Technology")

    def test_no_matching_symbol_is_none(self):
        from sandbox_engine.company_profile import fetch_web_summary
        payload = json.dumps({"quotes": [{"symbol": "OTHER"}]}).encode()
        self.assertIsNone(fetch_web_summary("SNOW", http_get=lambda url, timeout: payload))

    def test_the_url_is_checked_against_the_ssrf_allow_list(self):
        from sandbox_engine.company_profile import fetch_web_summary
        seen = []
        fetch_web_summary("SNOW", http_get=lambda url, timeout: seen.append(url) or b"{}")
        self.assertTrue(seen[0].startswith("https://query2.finance.yahoo.com/"))


class TestCompanyIsolation(unittest.TestCase):
    def test_only_this_issuers_identifiers_are_sent_to_the_fetchers(self):
        seen = {}
        build_profile_payload(
            "what is snowflake", SNOW,
            fetch_sec=lambda cik: seen.setdefault("cik", cik) and SEC_SNOW,
            fetch_summary=lambda t: seen.setdefault("ticker", t) and WEB_SNOW)
        self.assertEqual(seen, {"cik": "0001640147", "ticker": "SNOW"})


class TestWhenTheWebIsUnavailable(unittest.TestCase):
    def test_registry_facts_still_answer_and_nothing_is_invented(self):
        p = build_profile_payload("what is snowflake", SNOW,
                                  fetch_sec=lambda cik: None, fetch_summary=lambda t: None)
        text = p["text"]
        self.assertIn("Snowflake Inc.", text)
        self.assertIn("SNOW", text)
        self.assertNotIn("Technology", text)
        self.assertIn("could not be retrieved", text)   # says so, once
        self.assertEqual(p["verdict"], "QUALIFIED")

    def test_a_fetcher_that_raises_is_treated_as_unavailable(self):
        def boom(*_a):
            raise TimeoutError("slow")
        p = build_profile_payload("what is snowflake", SNOW, fetch_sec=boom, fetch_summary=boom)
        self.assertIn("Snowflake Inc.", p["text"])


class TestNotListed(unittest.TestCase):
    def test_a_filer_with_no_ticker_is_not_listed(self):
        rec = CompanyRecord(cik="0001234567", name="Acme Holdings", tickers=(), kind=KIND_UNLISTED_FILER)
        p = build_profile_payload("what is acme holdings", rec,
                                  fetch_sec=lambda c: None, fetch_summary=_never)
        self.assertRegex(p["text"], r"(?i)not listed|no listed security|no ticker")
        self.assertNotRegex(p["text"], r"(?i)\bis listed on\b")

    def test_a_company_sec_has_never_heard_of_is_not_called_listed(self):
        rec = CompanyRecord(cik=None, name="Stealth Labs", tickers=(), kind=KIND_PRIVATE_UNLISTED)
        p = build_profile_payload("what is stealth labs", rec,
                                  fetch_sec=_never, fetch_summary=_never)
        self.assertRegex(p["text"], r"(?i)not listed|does not file|no SEC registrant")


if __name__ == "__main__":
    unittest.main()
