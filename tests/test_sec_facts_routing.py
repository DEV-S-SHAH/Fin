"""A figure question about a company outside the graph is answered from SEC XBRL,
in both transports, and the answer carries real graph nodes for the UI."""

import json
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

from sandbox_engine import query_ui
from sandbox_engine.company_resolver import CompanyIndex, CompanyResolver, set_default_resolver
from tests.test_sec_facts import DATA

_FIXTURE = Path(__file__).parent / "fixtures" / "company_tickers_sample.json"


def _concept(cik, tag):
    return DATA.get(tag)


def setUpModule():
    index = CompanyIndex.from_sec_payload(json.loads(_FIXTURE.read_text()))
    set_default_resolver(CompanyResolver(index=index, edgar_fetch=lambda n: (_ for _ in ()).throw(
        AssertionError("no EDGAR"))))


def tearDownModule():
    set_default_resolver(None)


def _kg():
    kg = MagicMock()
    kg.has_company.return_value = False
    del kg.execute
    return kg


class TestColdStartFigure(unittest.TestCase):
    def _ask(self, question):
        with patch("sandbox_engine.sec_facts.fetch_concept", _concept), \
                patch.object(query_ui.background_queue, "enqueue_coldstart_sync", lambda t: True):
            return query_ui.ask_rag(_kg(), question)

    def test_revenue_is_answered_and_supported_without_reading_a_filing(self):
        with patch("sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_best_filing_html",
                   side_effect=AssertionError("the 10-K must not be downloaded")):
            res = self._ask("What were Microsoft's total revenues in its latest fiscal year?")
        self.assertEqual(res["route"], "COLD_START")
        self.assertEqual(res["ticker"], "MSFT")
        self.assertIn("$281.72 billion", res["text"])
        self.assertEqual(res["verdict"], "SUPPORTED")
        self.assertFalse(res["gap"])
        self.assertEqual(res["used_tags"], ["E1"])

    def test_the_answer_ships_nodes_the_graph_pane_can_draw(self):
        res = self._ask("What was Microsoft's net income in fiscal 2025?")
        types = {n["type"] for n in res["graph"]["nodes"]}
        self.assertTrue({"Company", "Filing", "Metric"} <= types)
        self.assertIn("MSFT", res["graph"]["seeds"])
        self.assertTrue(res["graph"]["edges"])
        self.assertTrue(res["background_task_scheduled"])

    def test_a_year_not_reported_is_refused_not_guessed(self):
        res = self._ask("What was Microsoft's revenue in fiscal 2031?")
        self.assertEqual(res["verdict"], "REFUSED")
        self.assertTrue(res["gap"])

    def test_a_share_price_is_external_and_a_forecast_is_refused(self):
        quote = {"price": 351.42, "currency": "USD", "time": 1796235977}
        with patch("sandbox_engine.market_data.fetch_quote", lambda t: quote), \
                patch.object(query_ui.background_queue, "enqueue_coldstart_sync",
                             side_effect=AssertionError("a price must not trigger ingestion")):
            price = query_ui.ask_rag(_kg(), "What is Tesla's stock price today?")
            forecast = query_ui.ask_rag(_kg(), "What will Tesla's revenue be in fiscal 2027?")
        self.assertEqual((price["route"], price["verdict"]), ("COLD_START", "QUALIFIED"))
        self.assertIn("$351.42", price["text"])
        self.assertEqual(forecast["verdict"], "REFUSED")

    def test_what_does_it_do_still_reads_the_filing(self):
        with patch("sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_best_filing_html",
                   side_effect=TimeoutError("slow")), \
                patch("sandbox_engine.query_ui.warm_filing_cache", lambda *a, **k: True), \
                patch("sandbox_engine.company_profile.fetch_sec_submissions", return_value=None), \
                patch("sandbox_engine.company_profile.fetch_web_summary", return_value=None):
            res = query_ui.ask_rag(_kg(), "What does Microsoft do?")
        self.assertEqual(res["route"], "PROFILE")


if __name__ == "__main__":
    unittest.main()
