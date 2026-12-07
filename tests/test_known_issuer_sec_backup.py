"""An issuer already in the graph is backed up by SEC XBRL where the graph is silent or stale.

The graph holds the filings it ingested: Apple's stops at fiscal 2025 while SEC has
fiscal 2026, and a question the resolver cannot place used to fall to a table of
unrelated lines. SEC XBRL answers both, scoped to the issuer's own CIK.
"""

import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from sandbox_engine import answering
from sandbox_engine import coldstart_flow
from sandbox_engine import llm_client
from sandbox_engine.company_resolver import CompanyIndex, CompanyResolver, set_default_resolver
from tests.test_sec_facts import DATA

_FIXTURE = Path(__file__).parent / "fixtures" / "company_tickers_sample.json"


def setUpModule():
    index = CompanyIndex.from_sec_payload(json.loads(_FIXTURE.read_text()))
    set_default_resolver(CompanyResolver(index=index, edgar_fetch=lambda n: (_ for _ in ()).throw(
        AssertionError("no EDGAR"))))


def tearDownModule():
    set_default_resolver(None)


def _known_kg():
    kg = MagicMock()
    kg.has_company.return_value = True
    del kg.execute
    return kg


def _concept(cik, tag):
    return DATA.get(tag)


class TestKnownIssuer(unittest.TestCase):
    def _ask(self, question, resolver_result=None):
        with patch("sandbox_engine.sec_facts.fetch_concept", _concept), \
                patch.object(answering, "resolve_fact_answer", return_value=resolver_result) as resolver, \
                patch.object(coldstart_flow.background_queue, "enqueue_coldstart_sync", lambda t: True):
            res = answering.ask_rag(_known_kg(), question)
        return res, resolver

    def test_latest_is_read_from_sec_so_it_is_never_older_than_the_graph(self):
        res, resolver = self._ask("What were Microsoft's total revenues in its latest fiscal year?")
        resolver.assert_not_called()
        self.assertEqual((res["route"], res["verdict"], res["ticker"]), ("KNOWN", "SUPPORTED", "MSFT"))
        self.assertIn("$281.72 billion", res["text"])

    def test_a_named_year_the_graph_cannot_place_falls_back_to_sec(self):
        res, resolver = self._ask("What was Microsoft's total revenue in fiscal 2024?")
        resolver.assert_called_once()
        self.assertIn("$245.12 billion", res["text"])
        self.assertEqual(res["route"], "KNOWN")

    def test_yahoo_never_displaces_the_graph_for_an_issuer_in_it(self):
        yahoo = MagicMock(side_effect=AssertionError("Yahoo must not be asked for a KNOWN issuer"))
        with patch("sandbox_engine.sec_facts.fetch_concept", lambda c, t: None), \
                patch("sandbox_engine.sec_facts.fetch_yahoo_series", yahoo), \
                patch.object(answering, "resolve_fact_answer", return_value=None), \
                patch.object(llm_client, "answer_mode", return_value="resolver"), \
                patch.object(answering, "resolver_declined_payload",
                             return_value={"route": "KNOWN", "answer": "graph quotes"}):
            res = answering.ask_rag(_known_kg(), "What were Microsoft's total revenues in its latest fiscal year?")
        self.assertEqual(res["answer"], "graph quotes")

    def test_the_graph_still_answers_when_it_can(self):
        graded = MagicMock(gap=False, verdict="SUPPORTED", mix={}, verdicts=[], invented_tags=[],
                           ungrounded_figures=[], misattributed=[])
        graded.violations.return_value = []
        resolved = MagicMock(graded=graded, text="Net sales were X [E1].", tag_map={"E1": "n1"},
                             nodes=[], edges=[], facts=[1], operation="value", evidence_refs=[])
        with patch.object(answering, "resolved_payload", return_value={"route": "KNOWN", "answer": "graph"}):
            res, _ = self._ask("What was Microsoft's revenue in fiscal 2025?", resolver_result=resolved)
        self.assertEqual(res["answer"], "graph")


if __name__ == "__main__":
    unittest.main()
