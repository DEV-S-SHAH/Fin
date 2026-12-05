"""Routing carries the canonical CIK, even for a company with no filings in the graph."""

import json
import unittest
from pathlib import Path

from sandbox_engine.company_resolver import CompanyIndex, CompanyResolver
from sandbox_engine.router import EntityRoute, route_query

SAMPLE = json.loads((Path(__file__).parent / "fixtures" / "company_tickers_sample.json").read_text())


class _Graph:
    """Holds AAPL only."""

    def has_company(self, ticker):
        return ticker == "AAPL"


class RouteCikTests(unittest.TestCase):
    def setUp(self):
        self.resolver = CompanyResolver(index=CompanyIndex.from_sec_payload(SAMPLE))

    def route(self, q):
        return route_query(q, _Graph(), resolver=self.resolver)

    def test_cold_start_company_has_cik_with_zero_filings(self):
        r = self.route("What are Tesla's risk factors?")
        self.assertEqual(r.route, EntityRoute.COLD_START)
        self.assertEqual(r.ticker, "TSLA")
        self.assertEqual(r.cik, "0001318605")

    def test_known_company_has_cik(self):
        r = self.route("What was Apple's revenue?")
        self.assertEqual(r.route, EntityRoute.KNOWN)
        self.assertEqual(r.cik, "0000320193")

    def test_unresolved_question_has_no_cik(self):
        self.assertIsNone(self.route("what is a 10-K?").cik)


if __name__ == "__main__":
    unittest.main()
