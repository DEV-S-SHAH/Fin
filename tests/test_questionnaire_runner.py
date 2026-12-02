"""The questionnaire runner: ten question chains, each follow-up chosen from the
previous answer's own suggestions, and a report that shows what links each step.

Tested offline through its seams with a stub ``ask`` and ``followups``.
"""

from __future__ import annotations

import unittest

from benchmarks import questionnaire as qn


def _ask(question):
    ticker = "AMZN" if "Amazon" in question else "AAPL"
    return {
        "question": question,
        "text": f"Answer to: {question}",
        "verdict": "SUPPORTED",
        "route": "KNOWN",
        "ticker": ticker,
        "tag_map": {"E1": ticker, "E2": "filing:0001", "E3": f"node-{question}"},
    }


def _followups(result):
    name = "Amazon" if result["ticker"] == "AMZN" else "Apple"
    return [f"What are {name}'s main risk factors?", f"Who are {name}'s main competitors?",
            f"What were {name}'s total revenues in its latest fiscal year?"]


class ChainTests(unittest.TestCase):
    def test_there_are_ten_chains_each_with_a_root_and_topics(self):
        self.assertEqual(len(qn.CHAINS), 10)
        for chain in qn.CHAINS:
            self.assertTrue(chain.root.endswith("?"))
            self.assertGreaterEqual(len(chain.then), 2)

    def test_each_follow_up_is_picked_from_the_previous_answers_suggestions(self):
        chain = qn.Chain("amzn", "What does Amazon do?", ("risk", "competitor"))
        steps = qn.run_chain(chain, _ask, _followups)
        self.assertEqual([s.question for s in steps], [
            "What does Amazon do?",
            "What are Amazon's main risk factors?",
            "Who are Amazon's main competitors?",
        ])
        self.assertIsNone(steps[0].asked_because)
        self.assertEqual(steps[1].asked_because, "What does Amazon do?")

    def test_a_topic_nobody_suggested_is_skipped_not_invented(self):
        chain = qn.Chain("x", "What does Apple do?", ("dividend", "risk"))
        steps = qn.run_chain(chain, _ask, _followups)
        self.assertEqual([s.question for s in steps][-1], "What are Apple's main risk factors?")
        self.assertEqual(len(steps), 2)

    def test_a_failing_ask_is_recorded_and_stops_the_chain(self):
        def boom(question):
            raise RuntimeError("endpoint down")
        steps = qn.run_chain(qn.Chain("x", "What does Apple do?", ("risk",)), boom, _followups)
        self.assertEqual(len(steps), 1)
        self.assertIn("endpoint down", steps[0].error)


class ConnectionTests(unittest.TestCase):
    def test_link_names_the_company_and_the_graph_nodes_two_answers_share(self):
        a, b = _ask("What does Apple do?"), _ask("What are Apple's risks?")
        link = qn.connection(a, b)
        self.assertTrue(link.same_company)
        self.assertEqual(link.company, "AAPL")
        self.assertEqual(link.shared_nodes, ("filing:0001",))  # the company node itself is not "shared evidence"

    def test_answers_about_different_companies_are_not_connected(self):
        link = qn.connection(_ask("What does Amazon do?"), _ask("What does Apple do?"))
        self.assertFalse(link.same_company)
        self.assertEqual(link.shared_nodes, ())


class RenderTests(unittest.TestCase):
    def test_report_shows_each_question_its_verdict_and_why_it_was_asked(self):
        chain = qn.Chain("amzn", "What does Amazon do?", ("risk",))
        report = qn.render([qn.ChainResult(chain, qn.run_chain(chain, _ask, _followups))])
        self.assertIn("What does Amazon do?", report)
        self.assertIn("What are Amazon's main risk factors?", report)
        self.assertIn("SUPPORTED", report)
        self.assertIn("suggested after", report)
        self.assertIn("same company: AMZN", report)


if __name__ == "__main__":
    unittest.main()
