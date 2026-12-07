"""A profile question reaches the profile answer; filing questions still reach the graph."""

import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from sandbox_engine import answering
from sandbox_engine import coldstart_flow
from sandbox_engine.company_resolver import CompanyIndex, CompanyResolver, set_default_resolver
from sandbox_engine.router import EntityRoute

_FIXTURE = Path(__file__).parent / "fixtures" / "company_tickers_sample.json"
_SEC = {"name": "Snowflake Inc.", "tickers": ["SNOW"], "exchanges": ["NYSE"],
        "sicDescription": "Services-Prepackaged Software", "sic": "7372"}


def setUpModule():
    index = CompanyIndex.from_sec_payload(json.loads(_FIXTURE.read_text()))
    set_default_resolver(CompanyResolver(index=index, edgar_fetch=lambda n: (_ for _ in ()).throw(
        AssertionError("no EDGAR in routing"))))


def tearDownModule():
    set_default_resolver(None)


def _kg(has: bool):
    kg = MagicMock()
    kg.has_company.return_value = has
    del kg.execute            # route on has_company, as the router does
    return kg


class TestRouteIntent(unittest.TestCase):
    def test_a_profile_question_about_a_company_not_in_the_graph(self):
        for q in ("tell me about snowflake", "What is Snowflake?", "is snowflake listed?"):
            with self.subTest(q=q):
                decision = answering.route_scope(q, _kg(False))
                intent, routing = decision.intent, decision.routing
                self.assertEqual(intent.kind, "profile")
                self.assertEqual(intent.ticker, "SNOW")
                self.assertEqual(routing.route, EntityRoute.COLD_START)

    def test_figure_questions_still_go_to_the_graph(self):
        for q in ("What was Snowflake's total revenue in fiscal 2025?", "snowflake's net income"):
            with self.subTest(q=q):
                decision = answering.route_scope(q, _kg(False))
                intent, routing = decision.intent, decision.routing
                self.assertIsNone(intent)
                self.assertEqual(routing.route, EntityRoute.COLD_START)

    def test_what_does_it_do_stays_with_the_filing_overview(self):
        decision = answering.route_scope("what does snowflake do", _kg(False))
        intent, routing = decision.intent, decision.routing
        self.assertIsNone(intent)
        self.assertEqual(routing.route, EntityRoute.COLD_START)

    def test_a_company_already_in_the_graph_is_answered_from_the_graph(self):
        decision = answering.route_scope("tell me about snowflake", _kg(True))
        intent, routing = decision.intent, decision.routing
        self.assertIsNone(intent)
        self.assertEqual(routing.route, EntityRoute.KNOWN)


class TestProfileResponse(unittest.TestCase):
    def test_direct_response_is_the_profile_payload(self):
        decision = answering.route_scope("What is Snowflake?", _kg(False))
        intent = decision.intent
        timer = MagicMock(elapsed_ms=12.0)
        with patch("sandbox_engine.company_profile.fetch_sec_submissions", return_value=_SEC), \
                patch("sandbox_engine.company_profile.fetch_web_summary", return_value=None):
            res = answering.direct_response(_kg(False), "What is Snowflake?", intent, timer)
        self.assertEqual(res["route"], "PROFILE")
        self.assertEqual(res["ticker"], "SNOW")
        self.assertIn("NYSE", res["text"])
        self.assertEqual(res["verdict"], "QUALIFIED")
        self.assertIn("stage_latencies_ms", res)


class TestColdStartFallsBackToTheProfile(unittest.TestCase):
    def test_a_filing_that_will_not_load_still_answers_who_the_company_is(self):
        with patch("sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_best_filing_html",
                   side_effect=TimeoutError("EDGAR slow")), \
                patch.object(coldstart_flow.background_queue, "enqueue_coldstart_sync", lambda t: None), \
                patch("sandbox_engine.coldstart_flow.warm_filing_cache", lambda *a, **k: True), \
                patch("sandbox_engine.company_profile.fetch_sec_submissions", return_value=None), \
                patch("sandbox_engine.company_profile.fetch_web_summary", return_value=None):
            res = answering.ask_rag(_kg(False), "what does snowflake do")
        self.assertEqual(res["route"], "PROFILE")
        self.assertIn("Snowflake", res["text"])


if __name__ == "__main__":
    unittest.main()
