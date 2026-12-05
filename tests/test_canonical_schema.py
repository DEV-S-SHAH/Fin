"""The canonical US SEC graph schema (ADR-0007): creation and legacy rejection.

Tests go through ``ensure_schema`` and ``table_info``, the public schema seam.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import ladybug as lb

from sandbox_engine.ddl import LegacySchemaError, ensure_schema, table_info

CORE_NODES = {"Company", "Filing", "FiscalPeriod", "MetricFact", "NarrativeChunk"}
CORE_EDGES = {"SUBMITTED", "REPORTS_METRIC", "HAS_CHUNK", "EXPLAINED_BY", "REPORTS_FOR"}
DROPPED = {
    "Metric", "Chunk", "RawFact", "Insider", "InstitutionalHolder", "Supplier",
    "Component", "Exhibit", "FiscalYear", "FiscalQuarter", "StandardizedConcept",
    "FILED", "NORMALIZES_TO", "SUPPLIES",
}


def _tables(conn) -> set[str]:
    return {row[1] for row in conn.execute("CALL show_tables() RETURN *").get_all()}


class SchemaCreationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "g.lbug"
        self.db = lb.Database(str(self.path))
        self.conn = lb.Connection(self.db)

    def test_creates_the_five_core_nodes_and_edges(self) -> None:
        ensure_schema(self.conn)
        self.assertTrue((CORE_NODES | CORE_EDGES) <= _tables(self.conn))

    def test_no_legacy_or_write_only_table_is_created(self) -> None:
        ensure_schema(self.conn)
        self.assertEqual(DROPPED & _tables(self.conn), set())

    def test_metric_fact_carries_the_spec_columns(self) -> None:
        ensure_schema(self.conn)
        info = table_info(self.conn, "MetricFact")
        for column in ("canonical_name", "raw_tag", "value", "unit", "scale",
                       "period_start", "period_end", "provenance_tag"):
            self.assertIn(column, info)
        self.assertEqual(info["value"], "DOUBLE")
        self.assertEqual(info["scale"], "INT64")
        self.assertEqual(info["period_end"], "DATE")

    def test_narrative_chunk_has_item_hierarchy_and_a_vector(self) -> None:
        ensure_schema(self.conn)
        info = table_info(self.conn, "NarrativeChunk")
        for column in ("text", "item_code", "section_path", "ticker", "embedding"):
            self.assertIn(column, info)
        self.assertTrue(info["embedding"].startswith("FLOAT["), info["embedding"])

    def test_company_and_filing_carry_the_identity_columns(self) -> None:
        ensure_schema(self.conn)
        company = table_info(self.conn, "Company")
        for column in ("ticker", "cik", "name", "fiscal_year_end_month"):
            self.assertIn(column, company)
        filing = table_info(self.conn, "Filing")
        for column in ("accession_number", "form_type", "filing_date", "period_end_date"):
            self.assertIn(column, filing)
        self.assertEqual(filing["filing_date"], "DATE")

    def test_ensure_schema_is_idempotent(self) -> None:
        ensure_schema(self.conn)
        before = _tables(self.conn)
        report = ensure_schema(self.conn)
        self.assertEqual(before, _tables(self.conn))
        self.assertEqual(report["rebuilt"], [])

    def test_a_database_built_with_the_old_schema_is_rejected(self) -> None:
        self.conn.execute("CREATE NODE TABLE Metric(id STRING, PRIMARY KEY(id))")
        with self.assertRaises(LegacySchemaError) as ctx:
            ensure_schema(self.conn)
        self.assertIn("--reset", str(ctx.exception))
        self.assertIn("Metric", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
