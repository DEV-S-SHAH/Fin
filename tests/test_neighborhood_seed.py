"""Seed protection for the US graph's ``neighborhood()`` (AGENTS.md section 2).

The trimming guarantee used to be tested against ``graphrag``'s store, which
ADR-0007 removed. The US path's own ``KnowledgeGraph.neighborhood`` must keep
it: when the edge budget bites, the question's own seed keeps its relationships
and another issuer's edges never displace them.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from sandbox_engine.graph_store import KnowledgeGraph
from tests.support.graph_fixture import load, make_result, stage


class SeedProtectionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        path = root / "g.lbug"
        load(path, stage(root, make_result("AAPL", "0000320193"),
                         make_result("MSFT", "0000789019")))
        cls.kg = KnowledgeGraph(path, read_only=True)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.kg.close()
        cls.tmp.cleanup()

    def test_under_budget_nothing_is_dropped(self) -> None:
        graph = self.kg.neighborhood(["AAPL"], hops=2, limit=50)
        self.assertEqual({e["relation"] for e in graph["edges"]}, {"SUBMITTED", "REPORTS_METRIC"})

    def test_the_seeds_own_edge_survives_a_tight_budget(self) -> None:
        graph = self.kg.neighborhood(["AAPL"], hops=2, limit=1)
        self.assertEqual(len(graph["edges"]), 1)
        self.assertEqual(graph["edges"][0]["source"], "AAPL")

    def test_a_seeded_neighborhood_never_contains_another_issuer(self) -> None:
        graph = self.kg.neighborhood(["AAPL"], hops=3, limit=50)
        ids = {n["id"] for n in graph["nodes"]}
        self.assertIn("AAPL", ids)
        self.assertNotIn("MSFT", ids)


if __name__ == "__main__":
    unittest.main()
