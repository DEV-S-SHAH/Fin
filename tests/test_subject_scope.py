"""A pinned subject: the company a session has selected, so questions need not name it."""

import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from sandbox_engine.company_resolver import (
    CompanyIndex, InMemoryResolver,
)
from sandbox_engine.router import EntityRoute
from sandbox_engine.scope import pinned_route as _pinned_route

_FIXTURE = Path(__file__).parent / "fixtures" / "company_tickers_sample.json"


def _directory() -> InMemoryResolver:
    index = CompanyIndex.from_sec_payload(json.loads(_FIXTURE.read_text()))
    return InMemoryResolver(index.records)


_RESOLVER = _directory()


def pinned_route(query, kg, scope_ticker):
    """The pinned route with the in-memory directory injected: no process-global to swap."""
    return _pinned_route(query, kg, scope_ticker, _RESOLVER)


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
