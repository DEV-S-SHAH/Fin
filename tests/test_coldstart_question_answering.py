"""Cold start without a model answers the question asked, or says it cannot.

Before: every cold-start question got the business overview, so "What was
Costco's net income?" was answered with what Costco does.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from sandbox_engine import provenance
from sandbox_engine import answering
from sandbox_engine import coldstart_flow
from sandbox_engine import llm_client
from tests.test_coldstart_overview import _META, _TENK, _StubGraph


def _ask(question):
    with patch("sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_best_filing_html",
               return_value=(_TENK, dict(_META))), \
            patch.object(coldstart_flow.background_queue, "enqueue_coldstart_sync", lambda t: None), \
            patch.object(llm_client, "model_client", lambda *a, **k: None):
        return answering.ask_rag(_StubGraph(), question)


class ColdStartWithoutModel(unittest.TestCase):
    def test_overview_question_still_quotes_the_business(self):
        res = _ask("What does $EXRB do?")
        self.assertIn("warehouse robots", res["answer"])
        self.assertEqual(res["verdict"], provenance.SUPPORTED)

    def test_figure_the_filing_text_does_not_state_is_a_gap_not_an_overview(self):
        res = _ask("What was $EXRB's net income for its latest fiscal year?")
        self.assertNotIn("in its own words", res["answer"])
        self.assertNotIn("warehouse robots", res["answer"])
        self.assertEqual(res["verdict"], provenance.REFUSED)

    def test_topical_question_quotes_the_passage_that_addresses_it(self):
        res = _ask("Does $EXRB sell warehouse robots to retailers?")
        self.assertIn("> Example Robotics, Inc. designs, manufactures and sells warehouse robots", res["answer"])
        self.assertNotEqual(res["verdict"], provenance.REFUSED)

    def test_a_topic_in_a_later_item_is_quoted_and_cited_to_that_item(self):
        # Cold start used to read Item 1 only, so a risk-factor question was a GAP.
        # It now reads every narrative Item: the fixture's risk sentence is in 1A.
        res = _ask("Is $EXRB exposed to supply chain risk?")
        self.assertNotEqual(res["verdict"], provenance.REFUSED)
        self.assertIn("supply chain", res["answer"].lower())
        self.assertTrue(any("1A" in str(s.get("section", "")) for s in res["sources"]), res["sources"])

    def test_a_topic_in_no_item_is_still_a_gap(self):
        res = _ask("Is $EXRB exposed to submarine cable risk?")
        self.assertEqual(res["verdict"], provenance.REFUSED)

    def test_a_question_whose_answer_is_another_document_names_it(self):
        res = _ask("Are insiders buying or selling $EXRB shares?")
        self.assertEqual(res["verdict"], provenance.REFUSED)
        self.assertIn("Form", res["answer"])


    def test_a_named_financial_concept_must_be_in_the_quoted_sentence(self):
        # Shares "warehouse robots" and "retailers" with the business sentence,
        # but asks for net income, which that sentence does not state. (Costco:
        # "net income" was answered with a sentence about net sales.)
        res = _ask("What was $EXRB's net income from warehouse robots sold to retailers?")
        self.assertEqual(res["verdict"], provenance.REFUSED)


if __name__ == "__main__":
    unittest.main()
