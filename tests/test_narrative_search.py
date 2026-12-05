"""HNSW + BM25 search over NarrativeChunk, scoped to one issuer (ADR-0005/0007)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import ladybug as lb

from sandbox_engine.indexes import ensure_indexes, index_status, search_chunks
from sandbox_engine.scope import CompanyScope
from tests.support.graph_fixture import load, make_result, stage


class NarrativeSearchTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.path = self.tmp / "g.lbug"
        load(self.path, stage(self.tmp, make_result("AAPL", "0000320193"),
                              make_result("MSFT", "0000789019")))
        self.db = lb.Database(str(self.path))
        self.addCleanup(self.db.close)
        self.conn = lb.Connection(self.db)
        ensure_indexes(self.conn)

    def tickers(self, scope: CompanyScope, query: str, **kw) -> set[str]:
        return {h.ticker for h in search_chunks(self.conn, scope, query, **kw)}

    def test_both_native_indexes_exist_after_ensure(self) -> None:
        status = index_status(self.conn)
        self.assertTrue(status["bm25"])
        self.assertTrue(status["hnsw"])

    def test_ensure_indexes_is_idempotent(self) -> None:
        ensure_indexes(self.conn)
        ensure_indexes(self.conn)
        self.assertTrue(index_status(self.conn)["hnsw"])

    def test_a_single_company_scope_never_returns_another_issuer(self) -> None:
        # "cloud revenue" is MSFT's best match by far; AAPL's scope must not see it.
        hits = search_chunks(self.conn, CompanyScope(ticker="AAPL"), "Azure cloud revenue growth", k=5)
        self.assertTrue(hits)
        self.assertEqual({h.ticker for h in hits}, {"AAPL"})
        self.assertNotIn("Azure", " ".join(h.text for h in hits))

    def test_each_issuer_finds_its_own_best_passage(self) -> None:
        msft = search_chunks(self.conn, CompanyScope(ticker="MSFT"), "Azure cloud revenue growth", k=1)
        self.assertIn("Azure", msft[0].text)
        aapl = search_chunks(self.conn, CompanyScope(ticker="AAPL"), "iPhone demand Greater China", k=1)
        self.assertIn("iPhone", aapl[0].text)

    def test_cross_company_scope_reaches_exactly_the_listed_issuers(self) -> None:
        both = self.tickers(CompanyScope(tickers=("AAPL", "MSFT")), "risk", k=10)
        self.assertEqual(both, {"AAPL", "MSFT"})

    def test_global_scope_needs_explicit_opt_in(self) -> None:
        hits = search_chunks(self.conn, CompanyScope(all_companies=True), "risk", k=10)
        self.assertEqual({h.ticker for h in hits}, {"AAPL", "MSFT"})

    def test_an_issuer_with_no_text_returns_nothing_not_a_neighbour(self) -> None:
        self.assertEqual(search_chunks(self.conn, CompanyScope(ticker="TSLA"), "risk", k=5), [])

    def test_hits_carry_the_item_hierarchy_and_never_a_provenance_tag(self) -> None:
        hit = search_chunks(self.conn, CompanyScope(ticker="AAPL"), "supply chain Asia", k=1)[0]
        self.assertEqual(hit.item_code, "1A")
        self.assertIn("Item 1A", hit.section_path)
        self.assertFalse(hasattr(hit, "provenance"))

    def test_k_bounds_the_result_and_empty_query_is_empty(self) -> None:
        self.assertEqual(len(search_chunks(self.conn, CompanyScope(ticker="AAPL"), "risk", k=1)), 1)
        self.assertEqual(search_chunks(self.conn, CompanyScope(ticker="AAPL"), "  ", k=3), [])

    def test_a_chunk_loaded_later_is_found_after_refresh(self) -> None:
        self.conn.close()
        self.db.close()
        load(self.path, stage(self.tmp, make_result("AAPL", "0000320193", year=2024), name="again"))
        self.db = lb.Database(str(self.path))
        self.addCleanup(self.db.close)
        self.conn = lb.Connection(self.db)
        ensure_indexes(self.conn, refresh=True)
        hits = search_chunks(self.conn, CompanyScope(ticker="AAPL"), "iPhone Greater China", k=10)
        self.assertEqual(len(hits), 4)


if __name__ == "__main__":
    unittest.main()
