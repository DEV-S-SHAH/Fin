"""The catalogue is the only place the UI's graph-schema queries live.

Tested against a real temporary graph so a
column renamed in ``buffer.py`` fails here rather than as a blank page.
"""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests import graphfix as lb

from sandbox_engine import catalogue
from sandbox_engine.graph_store import KnowledgeGraph


def _graph(tmp: str) -> KnowledgeGraph:
    path = Path(tmp) / "g.db"
    db = lb.Database(str(path))
    conn = lb.Connection(db)
    try:
        for ticker, name in (("AAPL", "Apple Inc."), ("MSFT", "Microsoft Corp"), ("EMPTY", "No Filings Inc")):
            conn.execute("CREATE (:Company {ticker: $t, name: $n})", {"t": ticker, "n": name})
        filings = (
            ("AAPL", "a-24", "10-K", 2024, "FY"),
            ("AAPL", "a-23", "10-K", 2023, "FY"),
            ("AAPL", "a-25q1", "10-Q", 2025, "Q1"),
            ("MSFT", "m-24", "10-K", 2024, "FY"),
        )
        for ticker, fid, form, fy, fp in filings:
            conn.execute(
                "CREATE (:Filing {id: $i, form_type: $f, fiscal_year: $y, fiscal_period: $p})",
                {"i": fid, "f": form, "y": fy, "p": fp},
            )
            conn.execute(
                "MATCH (c:Company {ticker: $t}), (f:Filing {id: $i}) CREATE (c)-[:SUBMITTED]->(f)",
                {"t": ticker, "i": fid},
            )
    finally:
        conn.close()
        db.close()
    return KnowledgeGraph(path, read_only=True)


class CatalogueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = TemporaryDirectory(prefix="catalogue-")
        cls.kg = _graph(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.kg.close()
        cls.tmp.cleanup()

    def test_companies_summarise_each_issuer_with_newest_filing_first(self):
        by = {c["ticker"]: c for c in catalogue.companies(self.kg)}

        self.assertEqual(set(by), {"AAPL", "MSFT"})  # no filings, no row
        self.assertEqual(by["AAPL"]["name"], "Apple Inc.")
        self.assertEqual(by["AAPL"]["filings"], 3)
        self.assertEqual(by["AAPL"]["forms"], ["10-K", "10-Q"])
        self.assertEqual(by["AAPL"]["latest"]["fiscal_year"], 2025)

    def test_loaded_tickers_lists_every_company_node(self):
        self.assertEqual(catalogue.loaded_tickers(self.kg), frozenset({"AAPL", "MSFT", "EMPTY"}))

    def test_recent_filings_are_scoped_to_one_issuer_and_limited(self):
        rows = catalogue.recent_filings(self.kg, "AAPL", limit=2)

        self.assertEqual([(r["form"], r["fiscal_year"]) for r in rows], [("10-Q", 2025), ("10-K", 2024)])
        self.assertEqual(catalogue.recent_filings(self.kg, "ZZZZ"), [])

    def test_a_failing_read_raises_instead_of_looking_empty(self):
        class Broken:
            def execute(self, *_a, **_k):
                raise RuntimeError("no such table")

        for read in (catalogue.companies, catalogue.loaded_tickers,
                     lambda kg: catalogue.recent_filings(kg, "AAPL")):
            with self.assertRaisesRegex(RuntimeError, "no such table"):
                read(Broken())

    def test_scope_report_pins_the_issuer_with_a_parameter(self):
        cypher, params = catalogue.scope_to_company(
            "MATCH (c:Company)-[:SUBMITTED]->(f:Filing) RETURN f.form_type", "AAPL")

        self.assertIn("MATCH (c:Company {ticker: $ticker})-[:SUBMITTED]->(f:Filing)", cypher)
        self.assertEqual(params, {"ticker": "AAPL"})
        self.assertEqual(catalogue.scope_to_company("MATCH (n) RETURN n", None), ("MATCH (n) RETURN n", {}))


if __name__ == "__main__":
    unittest.main()
