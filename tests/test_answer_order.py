"""The order the known route tries its answerers in, as a decision.

``ask_rag`` used to encode this as a run of nested ``if`` blocks, so the order
(corpus query, SEC's newest figure, the graph's fact resolver, SEC's XBRL backup,
and only then the model) could be read only by following the control flow.
``answer_plan`` states it, and ``run_plan`` walks it: the first answerer that
produces a payload wins, and a decline falls through to the next.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from sandbox_engine.answer_order import Step, answer_plan, run_plan
from sandbox_engine.router import EntityRoute

KNOWN, COLD = EntityRoute.KNOWN, EntityRoute.COLD_START


def ask(op="lookup", fy=None):
    return SimpleNamespace(op=op, fy=fy)


def plan(mode="hybrid", route=KNOWN, ticker="AAPL", qtype=None, known_ask=None):
    return answer_plan(mode=mode, route=route, ticker=ticker,
                       question_type=qtype, known_ask=known_ask)


class PlanTests(unittest.TestCase):
    def test_a_figure_for_the_latest_year_tries_sec_before_and_after_the_graph(self):
        self.assertEqual(
            plan(known_ask=ask(fy=None)),
            (Step.SEC_LATEST, Step.RESOLVER, Step.SEC_BACKUP, Step.MODEL),
        )

    def test_a_figure_for_a_named_year_asks_the_graph_first(self):
        self.assertEqual(plan(known_ask=ask(fy=2024)),
                         (Step.RESOLVER, Step.SEC_BACKUP, Step.MODEL))

    def test_a_fiscal_year_end_question_never_asks_sec(self):
        self.assertEqual(plan(known_ask=ask(op="year_end")), (Step.RESOLVER, Step.MODEL))

    def test_corpus_questions_are_answered_from_the_graph_first(self):
        for qtype in ("corpus_event", "structural"):
            self.assertEqual(plan(qtype=qtype), (Step.CORPUS, Step.RESOLVER, Step.MODEL))

    def test_other_question_types_skip_the_corpus_answerer(self):
        self.assertEqual(plan(qtype="narrative"), (Step.RESOLVER, Step.MODEL))

    def test_llm_mode_goes_straight_to_the_model(self):
        self.assertEqual(plan(mode="llm", qtype="structural", known_ask=ask()), (Step.MODEL,))

    def test_resolver_mode_never_reaches_the_model(self):
        self.assertEqual(plan(mode="resolver"), (Step.RESOLVER, Step.QUOTE_ONLY))
        self.assertEqual(plan(mode="resolver", ticker=None), (Step.QUOTE_ONLY,))

    def test_no_issuer_means_no_structured_answer(self):
        self.assertEqual(plan(ticker=None), (Step.MODEL,))

    def test_a_degraded_cold_start_still_asks_the_resolver_but_not_the_known_only_steps(self):
        self.assertEqual(plan(route=COLD, qtype="structural", known_ask=None),
                         (Step.RESOLVER, Step.MODEL))


class RunTests(unittest.TestCase):
    def run_it(self, steps, results):
        calls = []

        def handler(step):
            def call():
                calls.append(step)
                return results.get(step)
            return call

        out = run_plan(steps, {s: handler(s) for s in Step})
        return out, calls

    def test_the_first_answerer_with_a_payload_wins_and_the_rest_never_run(self):
        out, calls = self.run_it(
            (Step.CORPUS, Step.RESOLVER, Step.MODEL),
            {Step.CORPUS: None, Step.RESOLVER: {"answer": "x"}})
        self.assertEqual(out, {"answer": "x"})
        self.assertEqual(calls, [Step.CORPUS, Step.RESOLVER])

    def test_declines_fall_through_to_the_model_which_is_signalled_by_none(self):
        out, calls = self.run_it((Step.RESOLVER, Step.SEC_BACKUP, Step.MODEL), {})
        self.assertIsNone(out)
        self.assertEqual(calls, [Step.RESOLVER, Step.SEC_BACKUP])

    def test_an_sec_payload_that_is_a_gap_does_not_end_the_search(self):
        out, calls = self.run_it(
            (Step.SEC_LATEST, Step.RESOLVER, Step.MODEL),
            {Step.SEC_LATEST: {"gap": True}, Step.RESOLVER: {"answer": "graph", "gap": False}})
        self.assertEqual(out["answer"], "graph")
        self.assertEqual(calls, [Step.SEC_LATEST, Step.RESOLVER])

    def test_a_gap_payload_from_the_resolver_is_still_an_answer(self):
        out, _ = self.run_it((Step.RESOLVER, Step.MODEL), {Step.RESOLVER: {"gap": True}})
        self.assertEqual(out, {"gap": True})

    def test_quote_only_always_ends_the_walk(self):
        out, calls = self.run_it((Step.RESOLVER, Step.QUOTE_ONLY),
                                 {Step.QUOTE_ONLY: {"answer": "quotes"}})
        self.assertEqual(out, {"answer": "quotes"})
        self.assertEqual(calls, [Step.RESOLVER, Step.QUOTE_ONLY])


if __name__ == "__main__":
    unittest.main()
