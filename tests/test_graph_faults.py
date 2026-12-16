"""A failing graph read must surface as a failure, never as "no data"."""
import sqlite3
import unittest
from unittest import mock

from sandbox_engine import memory_graph
from sandbox_engine import answering, graph_store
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

    def test_company_list_question(self):
        self.assert_fault(answering._companies_in_graph)


class _Connection:
    def __init__(self, error=None):
        self.error, self.closed = error, False

    def execute(self, cypher, params=None):
        raise self.error

    def close(self):
        self.closed = True


class TestKnowledgeGraphReads(unittest.TestCase):
    """The reads the pages are built from, over a connection that always fails."""

    def setUp(self):
        self.made = []
        self.kg = graph_store.KnowledgeGraph.__new__(graph_store.KnowledgeGraph)
        self.kg.sealed, self.kg.schema = False, "engine"

        def connect():
            self.made.append(_Connection(RuntimeError("disk error")))
            return self.made[-1]

        self.kg.pool = graph_store.ConnectionPool(None, 1, connect=connect)

    def test_no_read_turns_a_failure_into_an_empty_result(self):
        reads = {
            "stats": self.kg.stats,
            "neighbourhood": lambda: self.kg.neighborhood([]),
            "entities": self.kg.all_entities,
            "report": lambda: graph_store.run_report(self.kg, graph_store.CANNED_REPORTS[0]["id"]),
        }
        with mock.patch.object(graph_store.llm_client, "get_backends"):
            for name, read in reads.items():
                with self.subTest(name), self.assertRaisesRegex(graph_store.GraphError, "disk error"):
                    read()

    def test_a_failed_connection_is_discarded(self):
        for _ in range(2):
            with self.assertRaises(graph_store.GraphError):
                self.kg.execute("MATCH (c:Company) RETURN c.ticker")
        self.assertEqual([c.closed for c in self.made], [True, True])
        self.assertEqual(self.kg.pool.in_use, 0)

    def test_a_full_pool_fails_instead_of_hanging(self):
        held = self.kg.pool.acquire(timeout=1)
        with mock.patch.object(graph_store, "GRAPH_QUERY_WAIT", 0.05):
            with self.assertRaises(graph_store.GraphBusy):
                self.kg.execute("MATCH (c:Company) RETURN c.ticker")
        self.kg.pool.release(held)


class TestQueryTimeLimit(unittest.TestCase):
    def test_a_runaway_query_is_interrupted(self):
        database = memory_graph.Database({}, timeout=0.05)
        with self.assertRaises(sqlite3.OperationalError):
            database.sql("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT sum(x) FROM n")
        database.close()


if __name__ == "__main__":
    unittest.main()
