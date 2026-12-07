"""A failing graph read must surface as a failure, never as "no data"."""
import unittest

from sandbox_engine.corpus_answers import resolve_corpus_answer
from sandbox_engine.fact_resolver import resolve_fact_answer


class _BrokenGraph:
    def execute(self, cypher, params=None):
        raise RuntimeError("graph unavailable")


class TestGraphFaultsSurface(unittest.TestCase):
    def assert_fault(self, fn, *args):
        with self.assertRaisesRegex(RuntimeError, "graph unavailable"):
            fn(_BrokenGraph(), *args)

    def test_figure_question(self):
        self.assert_fault(resolve_fact_answer, "What was revenue in fiscal 2025?", "AAPL")

    def test_8k_question(self):
        self.assert_fault(resolve_fact_answer, "What did the 8-K filed on January 29, 2026 report?", "AAPL")

    def test_corpus_question(self):
        self.assert_fault(resolve_corpus_answer, "How many 8-Ks were filed?", "AAPL", "corpus_event")


if __name__ == "__main__":
    unittest.main()
