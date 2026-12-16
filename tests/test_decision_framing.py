"""Questions that ask the answerer to decide for the asker are answered by declining first."""

import unittest

from sandbox_engine.coldstart_flow import DECISION_PREFACE, decision_framing
from sandbox_engine.provenance import REFUSED, EvidenceRef, SECGradingAdapter, Evidence, Source, STATED

_FIGURES = "Meta reported revenue of $200.97 billion in fiscal 2025 [E1]."


class TestDecisionFraming(unittest.TestCase):
    def test_a_decision_question_is_opened_by_declining(self):
        for q in ("should i buy the meta stocks based on the current data", "Is it smart to sell Apple now?",
                  "Would you invest in Nvidia?"):
            with self.subTest(q=q):
                self.assertTrue(decision_framing(q, _FIGURES).startswith(DECISION_PREFACE))

    def test_an_answer_that_already_declines_is_left_alone(self):
        text = "I cannot recommend whether to buy Meta stock, as that depends on your goals. " + _FIGURES
        self.assertEqual(decision_framing("Should I buy Meta?", text), text)

    def test_a_question_about_the_company_is_left_alone(self):
        for q in ("Why did Meta buy back its stock?", "What does Meta sell?", "How much did Apple invest in R&D?"):
            with self.subTest(q=q):
                self.assertEqual(decision_framing(q, _FIGURES), _FIGURES)

    def test_the_preface_does_not_make_the_answer_refused(self):
        ev = Evidence(tag="E1", text="Meta reported total revenue of $200,970,000,000 for fiscal 2025.",
                      source=Source(node_id="META:revenue", label="META 10-K", form_type="10-K", ticker="META"),
                      provenance=STATED, kind="Reported metric")
        graded = SECGradingAdapter().grade(decision_framing("Should I buy Meta?", _FIGURES),
                                           [EvidenceRef.from_evidence(ev)], "Should I buy Meta?")
        self.assertNotEqual(graded.verdict, REFUSED)


if __name__ == "__main__":
    unittest.main()
