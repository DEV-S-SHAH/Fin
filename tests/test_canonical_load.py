"""Staged, idempotent loading into the canonical schema (ADR-0007)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests import graphfix as lb

from tests.support.graph_fixture import load, make_result, stage


def rows(path: Path, cypher: str):
    db = lb.Database(str(path))
    try:
        return lb.Connection(db).execute(cypher).get_all()
    finally:
        db.close()


class CanonicalLoadTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.db = self.tmp / "g.db"

    def test_a_filing_loads_into_the_canonical_tables(self) -> None:
        out = load(self.db, stage(self.tmp, make_result("AAPL", "0000320193")))
        counts = out["counts"]
        self.assertEqual(counts["Company"], 1)
        self.assertEqual(counts["Filing"], 1)
        self.assertEqual(counts["MetricFact"], 2)       # one table row, one XBRL fact
        self.assertEqual(counts["NarrativeChunk"], 2)
        self.assertEqual(counts["SUBMITTED"], 1)
        self.assertEqual(counts["REPORTS_METRIC"], 2)   # every fact, table or XBRL, has its filing
        self.assertEqual(counts["HAS_CHUNK"], 2)

    def test_table_and_xbrl_facts_share_one_table_with_provenance(self) -> None:
        load(self.db, stage(self.tmp, make_result("AAPL", "0000320193")))
        got = {r[0]: r[1:] for r in rows(self.db,
            "MATCH (m:MetricFact) RETURN m.fact_origin, m.raw_tag, m.value, m.unit, m.provenance_tag")}
        self.assertEqual(got["xbrl"], ["us-gaap:Revenues", 391035000000.0, "USD", "STATED"])
        self.assertEqual(got["table"], ["", 391035.0, "USD", "STATED"])

    def test_chunk_carries_item_hierarchy_and_a_vector(self) -> None:
        load(self.db, stage(self.tmp, make_result("AAPL", "0000320193")))
        item, path, ticker, dim = rows(self.db,
            "MATCH (c:NarrativeChunk) WHERE c.item_code = '1A' "
            "RETURN c.item_code, c.section_path, c.ticker, c.embedding")[0]
        self.assertEqual((item, ticker), ("1A", "AAPL"))
        self.assertEqual(path, "10-K > Item 1A > Risk Factors")
        self.assertEqual(len(dim.split(",")), 256)

    def test_reloading_the_same_staging_changes_nothing(self) -> None:
        buffer = stage(self.tmp, make_result("AAPL", "0000320193"))
        first = load(self.db, buffer)
        second = load(self.db, buffer)
        self.assertEqual(first["counts"], second["counts"])
        self.assertEqual(sum(second["report"]["inserted"].values()), 0)

    def test_restaging_the_same_filing_changes_nothing(self) -> None:
        load(self.db, stage(self.tmp, make_result("AAPL", "0000320193"), name="a"))
        again = load(self.db, stage(self.tmp, make_result("AAPL", "0000320193"), name="b"))
        self.assertEqual(again["counts"]["MetricFact"], 2)
        self.assertEqual(again["counts"]["REPORTS_METRIC"], 2)

    def test_a_second_company_adds_only_its_own_rows(self) -> None:
        load(self.db, stage(self.tmp, make_result("AAPL", "0000320193"), name="a"))
        out = load(self.db, stage(self.tmp, make_result("AAPL", "0000320193"),
                                  make_result("MSFT", "0000789019"), name="b"))
        self.assertEqual(out["counts"]["Company"], 2)
        self.assertEqual(out["counts"]["NarrativeChunk"], 4)
        self.assertEqual(out["report"]["inserted"]["Company"], 1)


if __name__ == "__main__":
    unittest.main()


class ExplainedByTest(unittest.TestCase):
    """EXPLAINED_BY: a number linked to the prose that discusses it."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.db = self.tmp / "g.db"
        load(self.db, stage(self.tmp, make_result("AAPL", "0000320193"),
                            make_result("MSFT", "0000789019")))

    def edges(self):
        return rows(self.db,
            "MATCH (m:MetricFact)-[e:EXPLAINED_BY]->(c:NarrativeChunk) "
            "RETURN m.ticker, c.ticker, c.item_code, e.method, e.score, m.fact_origin")

    def test_a_metric_links_to_the_mdna_passage_that_names_it(self) -> None:
        table = [e for e in self.edges() if e[5] == "table"]
        self.assertEqual(len(table), 1)
        m_ticker, c_ticker, item, method, score, origin = table[0]
        self.assertEqual((m_ticker, c_ticker, item), ("AAPL", "AAPL", "7"))
        self.assertEqual((method, origin), ("label-match", "table"))
        self.assertGreaterEqual(score, 1.0)

    def test_an_xbrl_fact_links_by_its_canonical_metric(self) -> None:
        xbrl = [e for e in self.edges() if e[5] == "xbrl"]
        self.assertTrue(xbrl)
        self.assertEqual({e[3] for e in xbrl}, {"topic-match"})
        self.assertEqual({(e[0], e[1]) for e in xbrl}, {("AAPL", "AAPL"), ("MSFT", "MSFT")})

    def test_no_edge_ever_crosses_issuers(self) -> None:
        self.assertTrue(all(m == c for m, c, *_ in self.edges()))

    def test_risk_factor_prose_is_not_an_explanation(self) -> None:
        self.assertNotIn("1A", {item for _, _, item, *_ in self.edges()})

    def test_reloading_adds_no_duplicate_links(self) -> None:
        before = self.edges()
        load(self.db, stage(self.tmp, make_result("AAPL", "0000320193"), name="again"))
        self.assertEqual(self.edges(), before)
