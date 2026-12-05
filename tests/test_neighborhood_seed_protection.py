"""Seed protection when ``neighborhood()`` trims a dense subgraph.

``GraphStore._trim`` is private; its contract is what ``neighborhood()``
returns once the context budget bites. A question's own subject (the seed)
must keep its relationships (AGENTS.md section 2, graph + retrieval), whatever
else is nearby.
"""

from __future__ import annotations

import os
import tempfile
import unittest

from graphrag.config import GraphRAGConfig
from graphrag.store import GraphStore


class SeedProtectionTests(unittest.TestCase):
    def store(self, max_nodes: int, max_edges: int) -> GraphStore:
        path = os.path.join(tempfile.mkdtemp(), "t.lbug")
        store = GraphStore(path, GraphRAGConfig(max_context_nodes=max_nodes, max_context_edges=max_edges))
        self.addCleanup(store.close)
        store.ensure_schema()
        return store

    @staticmethod
    def link(store, a, b, rel="links"):
        for name in (a, b):
            store.upsert_entity(name, "t", "")
        store.upsert_edge(a, b, rel, "")

    def test_under_budget_nothing_is_dropped(self):
        store = self.store(50, 50)
        for i in range(5):
            self.link(store, "Seed", f"N{i}")
        graph = store.neighborhood(["seed"], hops=1)
        self.assertEqual(len(graph.nodes), 6)
        self.assertEqual(len(graph.edges), 5)

    def test_a_seeds_neighbours_outrank_nodes_two_hops_out(self):
        store = self.store(8, 100)
        for i in range(4):
            self.link(store, "Seed", f"Near{i}")
            for j in range(6):
                self.link(store, f"Near{i}", f"Far{i}x{j}")
        graph = store.neighborhood(["seed"], hops=2)
        self.assertLessEqual(len(graph.nodes), 8)
        self.assertTrue({"seed", "near0", "near1", "near2", "near3"} <= set(graph.nodes))

    def test_every_seed_survives_even_when_each_has_a_hub_neighbour(self):
        store = self.store(10, 30)
        for seed in ("Alpha", "Beta"):
            self.link(store, seed, f"{seed}Hub")
            for i in range(40):
                self.link(store, f"{seed}Hub", f"{seed}Leaf{i}")
        graph = store.neighborhood(["alpha", "beta"], hops=2)
        self.assertLessEqual(len(graph.nodes), 10)
        self.assertTrue({"alpha", "beta", "alphahub", "betahub"} <= set(graph.nodes))
        incident = {(e.from_id, e.to_id) for e in graph.edges}
        self.assertIn(("alpha", "alphahub"), incident | {(b, a) for a, b in incident})
        self.assertIn(("beta", "betahub"), incident | {(b, a) for a, b in incident})

    def test_the_edge_budget_goes_to_seed_edges_first(self):
        store = self.store(100, 6)
        for i in range(4):
            self.link(store, "Seed", f"Near{i}")
        for i in range(30):
            self.link(store, f"Near{i % 4}", f"Far{i}")
        graph = store.neighborhood(["seed"], hops=2)
        self.assertLessEqual(len(graph.edges), 6)
        touching_seed = [e for e in graph.edges if "seed" in (e.from_id, e.to_id)]
        self.assertEqual(len(touching_seed), 4)

    def test_no_edge_survives_without_both_endpoints(self):
        store = self.store(6, 12)
        for i in range(30):
            self.link(store, "Seed", f"N{i}")
            self.link(store, f"N{i}", f"M{i}")
        graph = store.neighborhood(["seed"], hops=2)
        for e in graph.edges:
            self.assertIn(e.from_id, graph.nodes)
            self.assertIn(e.to_id, graph.nodes)

    def test_seed_edges_beyond_the_node_budget_are_cut_without_losing_the_seed(self):
        store = self.store(5, 100)
        for i in range(20):
            self.link(store, "Seed", f"N{i:02d}")
        graph = store.neighborhood(["seed"], hops=1)
        self.assertIn("seed", graph.nodes)
        self.assertLessEqual(len(graph.nodes), 5)
        for e in graph.edges:
            self.assertIn(e.from_id, graph.nodes)
            self.assertIn(e.to_id, graph.nodes)
        self.assertTrue(graph.edges)


if __name__ == "__main__":
    unittest.main()
