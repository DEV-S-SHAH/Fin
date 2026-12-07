"""Graph wiring and ingestion hygiene (ADR-0011).

Unit tests pin each rule on small inputs; ``RebuiltGraphTest`` rebuilds the
committed corpus from scratch into a throwaway data directory and asserts the
invariants on the real graph: no orphan facts, no escaped entities, valid 8-K
dates, one period vocabulary, and live fact -> prose links.
"""
from __future__ import annotations

import datetime as dt
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import ladybug as lb

from sandbox_engine.explain import explained_by_filing_rows
from sandbox_engine.parser import FilingParser, chunk_body, decode_entities
from sandbox_engine.period_codes import PERIOD_CODES, classify_span, table_period_code
from sandbox_engine.xbrl_companyfacts import _period_code as api_period_code

ROOT = Path(__file__).resolve().parent.parent
ENTITY = re.compile(r"&#?[A-Za-z0-9]+;")


class EntityTests(unittest.TestCase):
    def test_named_numeric_and_hex_references_decode(self):
        self.assertEqual(decode_entities("AT&amp;T&#8217;s &#x201C;plan&#x201D;&nbsp;now"),
                         "AT&T’s “plan” now")

    def test_a_double_escaped_reference_is_fully_decoded(self):
        self.assertEqual(decode_entities("Management&amp;#8217;s"), "Management’s")

    def test_chunks_and_their_section_carry_no_references(self):
        body = ("<div>Item 7.&#160;Management&#8217;s Discussion &amp; Analysis</div>"
                "<p>Revenue rose &amp; margins held &#8212; see Note&nbsp;3 for the detail of it all here.</p>")
        for block in chunk_body(body):
            self.assertIsNone(ENTITY.search(block.text), block.text)
            self.assertIsNone(ENTITY.search(block.section), block.section)


class CoverBoilerplateTests(unittest.TestCase):
    BODY = ("<div>(Exact name of Registrant as specified in its charter)</div>"
            "<div>Item 9.01 Financial Statements and Exhibits.</div>"
            "<div>Item 7. Management's Discussion and Analysis of Financial Condition</div>"
            "<div>Operating income included a favorable foreign currency impact of 2%.</div>")

    def test_short_cover_and_heading_chunks_are_not_indexed(self):
        texts = [b.text for b in chunk_body(self.BODY)]
        self.assertFalse([t for t in texts if t.startswith("(Exact name")])
        self.assertFalse([t for t in texts if t.startswith("Item 9.01")])

    def test_short_prose_inside_an_item_is_kept(self):
        texts = [b.text for b in chunk_body(self.BODY)]
        self.assertIn("Operating income included a favorable foreign currency impact of 2%.", texts)


class EightKDateTests(unittest.TestCase):
    def test_every_committed_8k_has_a_real_event_date_and_no_annual_label(self):
        parser = FilingParser()
        files = sorted(ROOT.glob("sandbox_engine/data/*/*/8k/*.htm"))
        self.assertTrue(files)
        for path in files:
            meta = parser.extract_metadata(path.read_text(encoding="utf-8", errors="replace"), path)
            event = dt.date.fromisoformat(meta["period_end"])
            filed = dt.date.fromisoformat(meta["filing_date"])
            self.assertLessEqual(event, filed, path.name)
            self.assertLess((filed - event).days, 14, path.name)
            self.assertNotEqual(meta["fiscal_period"], "FY", path.name)

    def test_the_event_year_follows_the_issuers_own_fiscal_calendar(self):
        parser = FilingParser()
        path = next(ROOT.glob("sandbox_engine/data/apple/*/8k/8-K_2026-01-02_*.htm"))
        meta = parser.extract_metadata(path.read_text(encoding="utf-8", errors="replace"), path)
        # Event 2025-12-30 is in Apple's fiscal 2026 (year ends in September).
        self.assertEqual((meta["period_end"], meta["fiscal_year"]), ("2025-12-30", 2026))


class PeriodCodeTests(unittest.TestCase):
    def test_span_classification(self):
        self.assertEqual(classify_span("2025-09-29", "2025-12-27"), "3M")
        self.assertEqual(classify_span("2024-09-29", "2025-09-27"), "FY")
        self.assertEqual(classify_span("", "2025-09-27"), "instant")
        self.assertEqual(classify_span("2025-10-27", "2025-11-14"), "other")
        self.assertEqual(classify_span("", ""), "other")

    def test_bands_agree_with_the_api_loader(self):
        for days in (60, 91, 120, 182, 273, 364, 371, 500):
            start = dt.date(2024, 1, 1)
            ours = classify_span(start.isoformat(), (start + dt.timedelta(days=days)).isoformat())
            theirs = api_period_code(days) or "other"
            self.assertEqual(ours, theirs, days)

    def test_table_cells_never_get_a_blank_code(self):
        cases = [("3M", "3M-2025-12-27", "income_statement", "10-Q"),
                 ("", "FY2025", "income_statement", "10-K"),
                 ("", "3M-FY2026", "other", "10-Q"),
                 ("", "2025-09-27", "balance_sheet", "10-K"),
                 ("", "2025-09-27", "income_statement", "10-K"),
                 ("", "2025-09-27", "cash_flow", "10-Q"),
                 ("12M", "FY-2025-09-27", "income_statement", "10-K"),
                 ("", "garbage", "other", "10-K")]
        for case in cases:
            self.assertIn(table_period_code(*case), PERIOD_CODES, case)


class LinkerTests(unittest.TestCase):
    FILING = {"form_type": "10-K", "period_end_date": "2025-09-27", "fiscal_year": 2025}
    CHUNKS = [
        {"id": "c1", "item_code": "7", "chunk_index": 0, "text": "Total revenue increased on iPhone demand."},
        {"id": "c2", "item_code": "1A", "chunk_index": 1, "text": "Revenue risk factors."},
        {"id": "c3", "item_code": "8", "chunk_index": 2, "text": "Note 2: revenue recognition. Revenue is recognised on delivery."},
    ]

    def fact(self, **kw):
        base = {"id": "f", "canonical_name": "revenue", "fact_origin": "xbrl",
                "period_end": "2025-09-27", "period_code": "FY", "fiscal_year": 2025}
        return {**base, **kw}

    def test_an_xbrl_fact_links_to_mdna_and_notes_of_its_own_period_by_topic(self):
        rows = explained_by_filing_rows([self.fact()], self.CHUNKS, self.FILING)
        self.assertEqual({r["to"] for r in rows}, {"c1", "c3"})        # not Item 1A
        self.assertEqual({r["method"] for r in rows}, {"topic-match"})

    def test_a_prior_year_comparative_is_not_linked(self):
        self.assertEqual(explained_by_filing_rows([self.fact(period_end="2024-09-28")], self.CHUNKS, self.FILING), [])

    def test_a_dimensional_fact_is_not_named_like_a_total(self):
        # Unmapped / dimensional tags keep their tag name and have no prose vocabulary.
        self.assertEqual(explained_by_filing_rows([self.fact(canonical_name="Revenues")], self.CHUNKS, self.FILING), [])

    def test_a_statement_line_links_by_its_label(self):
        fact = {"id": "t", "canonical_name": "Total revenue", "fact_origin": "table",
                "period_end": "2025-09-27", "period_code": "FY", "fiscal_year": 2025}
        rows = explained_by_filing_rows([fact], self.CHUNKS, self.FILING)
        self.assertEqual([(r["to"], r["method"]) for r in rows], [("c1", "label-match")])

    def test_links_are_deterministic(self):
        a = explained_by_filing_rows([self.fact()], self.CHUNKS, self.FILING)
        b = explained_by_filing_rows([self.fact()], list(reversed(self.CHUNKS)), self.FILING)
        self.assertEqual(a, b)


class RebuiltGraphTest(unittest.TestCase):
    """The committed corpus, rebuilt from scratch."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        data = Path(cls.tmp.name)
        env = {**os.environ, "FINGRAPH_DATA_DIR": str(data)}
        done = subprocess.run(
            [sys.executable, "-m", "sandbox_engine", "--reset",
             "--db", str(data / "g.lbug"), "--staging", str(data / "staging")],
            cwd=ROOT, env=env, capture_output=True, text=True)
        if done.returncode:
            raise AssertionError(done.stdout[-2000:] + done.stderr[-2000:])
        cls.db = lb.Database(str(data / "g.lbug"), read_only=True)
        cls.conn = lb.Connection(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        cls.tmp.cleanup()

    def q(self, cypher):
        r = self.conn.execute(cypher)
        out = []
        while r.has_next():
            out.append(r.get_next())
        return out

    def scalar(self, cypher):
        return self.q(cypher)[0][0]

    def test_zero_orphan_facts(self):
        self.assertGreater(self.scalar("MATCH (m:MetricFact) RETURN count(m)"), 0)
        self.assertEqual(self.scalar(
            "MATCH (m:MetricFact) WHERE NOT EXISTS { MATCH (:Filing)-[:REPORTS_METRIC]->(m) } RETURN count(m)"), 0)

    def test_a_fact_belongs_to_one_issuer(self):
        self.assertEqual(self.scalar(
            "MATCH (c:Company)-[:SUBMITTED]->(:Filing)-[:REPORTS_METRIC]->(m:MetricFact) "
            "WHERE c.cik <> m.cik RETURN count(m)"), 0)

    def test_period_vocabulary_is_closed_and_never_empty(self):
        codes = {r[0] for r in self.q("MATCH (m:MetricFact) RETURN DISTINCT m.period_code")}
        self.assertLessEqual(codes, set(PERIOD_CODES))
        self.assertIn("instant", codes)

    def test_table_names_carry_no_period_and_xbrl_names_are_canonical_with_raw_tag_kept(self):
        suffixed = re.compile(r"\((?:(?:FY|3M|6M|9M)-?)?[0-9-]+\)\s*$")
        names = [r[0] for r in self.q("MATCH (m:MetricFact) WHERE m.fact_origin = 'table' RETURN m.canonical_name")]
        self.assertFalse([n for n in names if suffixed.search(n)])
        rows = self.q("MATCH (m:MetricFact) WHERE m.fact_origin = 'xbrl' AND m.canonical_name = 'revenue' "
                      "RETURN DISTINCT m.raw_tag")
        self.assertTrue(rows)
        self.assertTrue(all(r[0].startswith("us-gaap:") for r in rows))

    def test_no_escaped_entities_in_chunks(self):
        for col in ("text", "section", "section_path"):
            texts = [r[0] for r in self.q(f"MATCH (n:NarrativeChunk) RETURN n.{col}")]
            self.assertFalse([t for t in texts if ENTITY.search(t)], col)

    def test_no_cover_boilerplate_chunks(self):
        short = [r[0] for r in self.q("MATCH (n:NarrativeChunk) WHERE size(n.text) < 80 RETURN n.text")]
        self.assertFalse([t for t in short if re.match(r"(?i)item \d", t) or "Exact name of" in t])
        self.assertEqual(self.scalar(
            "MATCH (n:NarrativeChunk) WHERE size(n.text) < 80 AND n.item_code = '' RETURN count(n)"), 0)

    def test_8k_dates_are_real(self):
        rows = self.q("MATCH (f:Filing) WHERE f.form_type = '8-K' "
                      "RETURN f.filing_date, f.period_end_date, f.fiscal_period, f.reporting_lag_in_days")
        self.assertGreater(len(rows), 0)
        floor = dt.date(1, 1, 1)
        for filed, event, period, lag in rows:
            self.assertNotEqual(filed, floor)
            self.assertNotEqual(event, floor)
            self.assertLessEqual(event, filed)
            self.assertEqual(lag, (filed - event).days)
            self.assertNotEqual(period, "FY")

    def test_facts_link_to_prose_of_their_own_filing_and_period(self):
        self.assertGreater(self.scalar("MATCH (m:MetricFact)-[:EXPLAINED_BY]->(:NarrativeChunk) "
                                       "RETURN count(DISTINCT m)"), 100)
        methods = {r[0] for r in self.q("MATCH (:MetricFact)-[e:EXPLAINED_BY]->(:NarrativeChunk) "
                                        "RETURN DISTINCT e.method")}
        self.assertEqual(methods, {"label-match", "topic-match"})
        self.assertEqual(self.scalar("MATCH (m:MetricFact)-[:EXPLAINED_BY]->(n:NarrativeChunk) "
                                     "WHERE m.cik <> n.cik RETURN count(*)"), 0)
        # Every link lands in a filing whose own period is the fact's period (8-Ks excepted).
        self.assertEqual(self.scalar(
            "MATCH (f:Filing)-[:HAS_CHUNK]->(n:NarrativeChunk)<-[:EXPLAINED_BY]-(m:MetricFact) "
            "WHERE f.form_type <> '8-K' AND m.period_end <> date('0001-01-01') "
            "AND m.period_end <> f.period_end_date RETURN count(*)"), 0)
        # Topic links reach narrative that is MD&A or notes, never risk factors.
        self.assertEqual(self.scalar(
            "MATCH (:MetricFact)-[:EXPLAINED_BY]->(n:NarrativeChunk) WHERE n.item_code = '1A' RETURN count(n)"), 0)


if __name__ == "__main__":
    unittest.main()
