"""A pinned subject: the company a session has selected, so questions need not name it."""

import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from sandbox_engine.company_resolver import (
    CompanyIndex, CompanyResolver, get_default_resolver, set_default_resolver,
)
from sandbox_engine.router import EntityRoute
from sandbox_engine.subject_scope import pinned_route

_FIXTURE = Path(__file__).parent / "fixtures" / "company_tickers_sample.json"


def _no_network(name):
    raise AssertionError(f"scope must not call EDGAR (asked for {name!r})")


def setUpModule():
    global _saved
    _saved = get_default_resolver()
    index = CompanyIndex.from_sec_payload(json.loads(_FIXTURE.read_text()))
    set_default_resolver(CompanyResolver(index=index, edgar_fetch=_no_network))


def tearDownModule():
    set_default_resolver(_saved)


def _kg(present: set[str]):
    kg = MagicMock()
    kg.has_company.side_effect = lambda t: t in present
    del kg.execute
    return kg


class PinnedRouteTest(unittest.TestCase):
    def test_a_question_with_no_company_routes_to_the_pinned_issuer(self):
        r = pinned_route("What is its operating profit margin?", _kg(set()), "META")
        self.assertEqual((r.route, r.ticker), (EntityRoute.COLD_START, "META"))
        self.assertIn("Meta", r.entity_name)

    def test_an_issuer_in_the_graph_is_known(self):
        r = pinned_route("How much cash?", _kg({"AAPL"}), "aapl")
        self.assertEqual((r.route, r.ticker), (EntityRoute.KNOWN, "AAPL"))

    def test_other_companies_named_in_the_question_do_not_move_the_subject(self):
        r = pinned_route("How does Meta compete with Alphabet and TikTok?", _kg(set()), "AAPL")
        self.assertEqual(r.ticker, "AAPL")

    def test_temporal_filters_still_come_from_the_question(self):
        r = pinned_route("What was revenue in 2023 per the 10-K?", _kg(set()), "META")
        self.assertEqual((r.fiscal_year, r.form_type), (2023, "10-K"))

    def test_an_unknown_ticker_fails_closed_rather_than_routing_by_name(self):
        r = pinned_route("What is Apple's revenue?", _kg(set()), "ZZZZNOPE")
        self.assertEqual((r.route, r.ticker), (EntityRoute.AMBIGUOUS, None))

    def test_blank_scope_is_no_scope(self):
        self.assertIsNone(pinned_route("revenue?", _kg(set()), "  "))
        self.assertIsNone(pinned_route("revenue?", _kg(set()), None))


if __name__ == "__main__":
    unittest.main()
