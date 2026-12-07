"""Company-scoped retrieval, tested at its interface.

``Retriever.retrieve`` is the whole contract: a question, an issuer and optional
fiscal filters in; the nodes, edges, tags and seeds the prompt is built from
out. The bugs ADR-0002 recorded (the fiscal filter comparing the wrong date,
segments and events leaking across issuers) lived in how the helpers combine,
so these tests run the whole retrieval over a real two-issuer ``.lbug`` built
from ``ddl.ensure_schema`` rather than over each helper.
"""

from __future__ import annotations

import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import ladybug as lb

from sandbox_engine import ddl
from sandbox_engine.graph_store import KnowledgeGraph
from sandbox_engine.retrieval import Retriever, retriever_for

#: (ticker, filing id, fiscal year, period end, metric id, value, segment, event id)
_ISSUERS = (
    ("AAPL", "a-25", 2025, "2025-09-27", "aapl-rev", 416161.0, "Americas", "aapl-ev"),
    ("MSFT", "m-25", 2025, "2025-06-30", "msft-rev", 281724.0, "Intelligent Cloud", "msft-ev"),
)


def _build_graph(tmp: str) -> KnowledgeGraph:
    path = Path(tmp) / "g.lbug"
    db = lb.Database(str(path))
    conn = lb.Connection(db)
    try:
        ddl.ensure_schema(conn)
        for tick, fid, fy, end, mid, value, segment, event in _ISSUERS:
            conn.execute("CREATE (:Company {ticker: $t, name: $n, cik: $c})",
                         {"t": tick, "n": f"{tick} Inc", "c": "0"})
            conn.execute(
                "CREATE (:Filing {id: $i, accession_number: $i, form_type: '10-K', "
                "fiscal_year: $y, fiscal_period: 'FY', period_end_date: date($e)})",
                {"i": fid, "y": fy, "e": end})
            conn.execute("MATCH (c:Company {ticker: $t}), (f:Filing {id: $i}) "
                         "CREATE (c)-[:SUBMITTED]->(f)", {"t": tick, "i": fid})
            conn.execute(
                "CREATE (:MetricFact {id: $m, canonical_name: 'Net sales', "
                "statement_category: 'income', period_code: 'FY', "
                "period_end: date($e), reported_label: 'Net sales'})",
                {"m": mid, "e": end})
            conn.execute("MATCH (f:Filing {id: $i}), (m:MetricFact {id: $m}) "
                         "CREATE (f)-[:REPORTS_METRIC {value: $v, currency: 'USD'}]->(m)",
                         {"i": fid, "m": mid, "v": value})
            conn.execute("CREATE (:Segment {name: $s, segment_type: 'geographic'})", {"s": segment})
            conn.execute("MATCH (m:MetricFact {id: $m}), (s:Segment {name: $s}) "
                         "CREATE (m)-[:HAS_SEGMENT {value: 1.0, period: 'FY'}]->(s)",
                         {"m": mid, "s": segment})
            conn.execute("CREATE (:Event {id: $e, item_code: '2.02', "
                         "item_title: 'Results', summary: 'quarterly results'})", {"e": event})
            conn.execute("MATCH (f:Filing {id: $i}), (e:Event {id: $e}) "
                         "CREATE (f)-[:DISCLOSES_EVENT]->(e)", {"i": fid, "e": event})
    finally:
        conn.close()
        db.close()
    return KnowledgeGraph(path, read_only=True)


QUESTION = "net sales by segment and 8-K event items"


class CompanyIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = TemporaryDirectory(prefix="retrieval-")
        cls.kg = _build_graph(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.kg.close()
        cls.tmp.cleanup()

    def ids(self, ticker, **kw):
        nodes, edges, tag_map, seeds = Retriever(self.kg).retrieve(QUESTION, ticker=ticker, **kw)
        return {n["id"] for n in nodes}, edges, tag_map, seeds

    def test_a_scoped_question_carries_none_of_another_issuers_evidence(self):
        for ticker, other_prefix, other_ticker in (("AAPL", "m", "MSFT"), ("MSFT", "a", "AAPL")):
            ids, edges, _tags, _seeds = self.ids(ticker)
            leaked = {i for i in ids if i.startswith(other_prefix) or i == other_ticker
                      or i == "Intelligent Cloud" and ticker == "AAPL"
                      or i == "Americas" and ticker == "MSFT"}
            self.assertEqual(leaked, set(), f"{ticker} answer carried {other_ticker} evidence")
            for e in edges:
                self.assertIn(e["source"], ids)
                self.assertIn(e["target"], ids)

    def test_the_issuers_own_figure_segment_and_event_are_retrieved(self):
        ids, _edges, _tags, _seeds = self.ids("AAPL")
        self.assertTrue({"a-25", "aapl-rev", "Americas", "aapl-ev"} <= ids, ids)

    def test_fiscal_year_filter_compares_the_period_end_not_the_filing_date(self):
        # AAPL FY2025 ends 2025-09-27 (calendar Oct 2024 - Sep 2025).
        ids, *_ = self.ids("AAPL", fiscal_year=2025)
        self.assertIn("a-25", ids)
        ids, *_ = self.ids("AAPL", fiscal_year=2024)
        self.assertNotIn("a-25", ids)


class _CountingGraph:
    """Delegates to a real graph and counts the queries it is asked."""

    def __init__(self, kg):
        self._kg = kg
        self.queries = 0

    def execute(self, cypher, params=None):
        self.queries += 1
        return self._kg.execute(cypher, params)


class CacheTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = TemporaryDirectory(prefix="retrieval-cache-")
        cls.kg = _build_graph(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.kg.close()
        cls.tmp.cleanup()

    def test_a_repeated_ask_is_served_without_touching_the_graph(self):
        graph = _CountingGraph(self.kg)
        retriever = Retriever(graph)
        first = retriever.retrieve(QUESTION, ticker="AAPL")
        spent = graph.queries
        self.assertGreater(spent, 0)
        self.assertEqual(retriever.retrieve(QUESTION, ticker="AAPL"), first)
        self.assertEqual(graph.queries, spent)

    def test_the_cache_is_keyed_by_issuer_and_filters(self):
        graph = _CountingGraph(self.kg)
        retriever = Retriever(graph)
        retriever.retrieve(QUESTION, ticker="AAPL")
        spent = graph.queries
        retriever.retrieve(QUESTION, ticker="MSFT")
        retriever.retrieve(QUESTION, ticker="AAPL", fiscal_year=2025)
        self.assertGreater(graph.queries, spent)
        nodes, *_ = retriever.retrieve(QUESTION, ticker="MSFT")
        self.assertNotIn("a-25", {n["id"] for n in nodes})

    def test_a_caller_cannot_corrupt_the_next_answer(self):
        retriever = Retriever(self.kg)
        nodes, edges, tag_map, seeds = retriever.retrieve(QUESTION, ticker="AAPL")
        want = (list(nodes), list(edges), dict(tag_map), list(seeds))
        nodes.clear(); edges.clear(); tag_map.clear(); seeds.clear()
        self.assertEqual(tuple(retriever.retrieve(QUESTION, ticker="AAPL")), want)

    def test_each_retriever_owns_its_cache(self):
        a, b = _CountingGraph(self.kg), _CountingGraph(self.kg)
        Retriever(a).retrieve(QUESTION, ticker="AAPL")
        Retriever(b).retrieve(QUESTION, ticker="AAPL")
        self.assertGreater(b.queries, 0)  # b was not served from a's cache

    def test_the_shared_entry_point_is_bound_to_one_graph(self):
        a, b = _CountingGraph(self.kg), _CountingGraph(self.kg)
        self.assertIs(retriever_for(a), retriever_for(a))
        retriever_for(a).retrieve(QUESTION, ticker="AAPL")
        retriever_for(b).retrieve(QUESTION, ticker="AAPL")
        self.assertGreater(b.queries, 0)

    def test_the_cache_is_bounded_and_evicts_the_least_recently_used(self):
        graph = _CountingGraph(self.kg)
        retriever = Retriever(graph, cache_size=2)
        retriever.retrieve("net sales one", ticker="AAPL")
        retriever.retrieve("net sales two", ticker="AAPL")
        retriever.retrieve("net sales one", ticker="AAPL")   # touch: "two" is now oldest
        retriever.retrieve("net sales three", ticker="AAPL")  # evicts "two"
        spent = graph.queries
        retriever.retrieve("net sales one", ticker="AAPL")
        self.assertEqual(graph.queries, spent)
        retriever.retrieve("net sales two", ticker="AAPL")
        self.assertGreater(graph.queries, spent)

    def test_concurrent_asks_do_not_corrupt_a_small_cache(self):
        retriever = Retriever(self.kg, cache_size=2)
        errors: list[BaseException] = []

        def hammer(n):
            try:
                for i in range(30):
                    retriever.retrieve(f"net sales {(n + i) % 5}", ticker="AAPL")
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=hammer, args=(n,)) for n in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
