"""XBRL-first ingestion: CIK stamping, HTML limited to narrative, fact-to-prose links, idempotent re-ingestion."""

from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from tests import graphfix as lb

from sandbox_engine.buffer import CIK_TABLES, NODE_TABLES, CompanyIsolationError, StageBuffer
from sandbox_engine.ingestion import buffer_all, stage_xbrl_facts
from sandbox_engine import memory_graph
from sandbox_engine.parser import chunk_body
from tests.support.graph_fixture import load, make_result, stage
from tests.support.xbrl_fixture import apple, microsoft

AAPL_CIK, MSFT_CIK = "0000320193", "0000789019"
FACTS = {320193: apple(), 789019: microsoft()}


def fetch(cik):
    return FACTS[int(cik)]


def aapl_result(year: int = 2025):
    r = make_result("AAPL", AAPL_CIK, year)
    r.filing["accession_number"] = "0000320193-25-000079"   # the accession the facts fixture reports under
    r.filing["period_end_date"] = "2025-09-27"
    return r


def msft_result():
    r = make_result("MSFT", MSFT_CIK)
    r.filing["accession_number"] = "0000789019-24-000100"   # the accession the facts fixture reports under
    return r


def with_segment_fact(result):
    """A segment-table figure: one fact hanging on a Segment node."""
    mid = f"m-{result.company['ticker']}-seg"
    result.metrics[mid] = {**next(iter(result.metrics.values())), "id": mid,
                           "canonical_name": "Greater China net sales (FY-2025-09-27)"}
    result.segments["Greater China"] = {"name": "Greater China", "segment_type": "geographic"}
    result.edges["REPORTS_METRIC"].append({"from": result.filing["id"], "to": mid, "value": 66952.0, "currency": "USD"})
    result.edges["HAS_SEGMENT"] = [{"from": mid, "to": "Greater China", "value": 66952.0, "period": "FY"}]
    return result


class Graph(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.db = self.tmp / "g.db"

    def q(self, cypher: str):
        db = lb.Database(str(self.db))
        try:
            return lb.Connection(db).execute(cypher).get_all()
        finally:
            db.close()

    def ingest(self, name: str, *results, numbers: str = "xbrl", fetch_facts=fetch):
        buffer = buffer_all(list(results), self.tmp / name, batch_rows=50, numbers=numbers, fetch_facts=fetch_facts)
        return buffer, load(self.db, buffer)


# -- 3. every staged record and graph node carries the canonical CIK ------------

class CikStamping(Graph):
    def test_every_issuer_owned_table_has_a_cik_column(self) -> None:
        self.assertEqual(CIK_TABLES, {"Company", "Filing", "FiscalPeriod", "MetricFact", "NarrativeChunk",
                                      "Event", "Section", "RiskFactor", "CausalRelation"})
        self.assertNotIn("Segment", CIK_TABLES)       # keyed by member name, shared across issuers
        for table in CIK_TABLES:
            self.assertEqual(NODE_TABLES[table].count("cik"), 1, table)

    def test_every_staged_row_of_every_issuer_table_is_stamped_with_its_own_cik(self) -> None:
        buffer, _ = self.ingest("a", aapl_result(), msft_result())
        for table in CIK_TABLES:
            arrow = buffer.load_table(table)
            for row in arrow.to_pylist():
                self.assertRegex(row["cik"], r"^\d{10}$", table)
        by_ticker = {(r["ticker"], r["cik"]) for t in ("MetricFact", "NarrativeChunk")
                     for r in buffer.load_table(t).to_pylist()}
        self.assertEqual(by_ticker, {("AAPL", AAPL_CIK), ("MSFT", MSFT_CIK)})

    def test_every_loaded_node_carries_the_cik_and_no_issuer_has_anothers(self) -> None:
        self.ingest("a", aapl_result(), msft_result())
        for label in ("MetricFact", "NarrativeChunk"):
            got = set(map(tuple, self.q(f"MATCH (n:{label}) RETURN n.ticker, n.cik")))
            self.assertEqual(got, {("AAPL", AAPL_CIK), ("MSFT", MSFT_CIK)}, label)
        self.assertEqual(self.q("MATCH (f:Filing) WHERE f.cik = '' RETURN count(f)")[0][0], 0)
        self.assertEqual(self.q(
            "MATCH (c:Company)-[:SUBMITTED]->(f:Filing) WHERE c.cik <> f.cik RETURN count(f)")[0][0], 0)
        self.assertEqual(self.q(
            "MATCH (f:Filing)-[:HAS_CHUNK]->(n:NarrativeChunk) WHERE n.cik <> f.cik RETURN count(n)")[0][0], 0)
        self.assertEqual(self.q(
            "MATCH (f:Filing)-[:REPORTS_METRIC]->(m:MetricFact) WHERE m.cik <> f.cik RETURN count(m)")[0][0], 0)

    def test_a_cik_written_without_leading_zeros_is_stored_canonically(self) -> None:
        r = make_result("AAPL", "320193")
        buffer = stage(self.tmp, r)
        self.assertEqual({row["cik"] for row in buffer.load_table("Filing").to_pylist()}, {AAPL_CIK})

    def test_a_filing_without_a_resolvable_cik_is_refused(self) -> None:
        for cik in ("", "not-a-cik"):
            with self.assertRaises(CompanyIsolationError):
                StageBuffer(self.tmp / "s", batch_rows=10).add_result(make_result("AAPL", cik))

    def test_a_row_without_a_cik_is_refused_by_the_buffer(self) -> None:
        with self.assertRaises(CompanyIsolationError):
            StageBuffer(self.tmp / "s", batch_rows=10).add("MetricFact", [{"id": "x", "ticker": "AAPL"}])

    def test_one_key_cannot_be_staged_for_two_issuers(self) -> None:
        buffer = StageBuffer(self.tmp / "s", batch_rows=10)
        buffer.add_result(make_result("AAPL", AAPL_CIK))
        clash = make_result("AAPL", MSFT_CIK)     # same ticker and ids, another issuer
        with self.assertRaises(CompanyIsolationError):
            buffer.add_result(clash)

    def test_staging_does_not_mutate_the_parsed_result(self) -> None:
        r = make_result("AAPL", AAPL_CIK)
        before = copy.deepcopy(r)
        stage(self.tmp, r)
        self.assertEqual(r, before)


# -- 1+2. XBRL-first numbers, HTML for narrative and segment tables only --------

class XbrlFirst(Graph):
    def test_statement_figures_come_from_the_api_not_from_the_html(self) -> None:
        self.ingest("a", aapl_result())
        origins = {r[0] for r in self.q("MATCH (m:MetricFact) RETURN DISTINCT m.fact_origin")}
        self.assertEqual(origins, {"xbrl-api", "derived"})
        self.assertEqual(self.q("MATCH (m:MetricFact) WHERE m.fact_origin IN ['table','xbrl'] RETURN count(m)")[0][0], 0)

    def test_the_default_mode_is_unchanged(self) -> None:
        self.ingest("a", aapl_result(), numbers="html")
        self.assertEqual({r[0] for r in self.q("MATCH (m:MetricFact) RETURN DISTINCT m.fact_origin")}, {"table", "xbrl"})

    def test_prose_and_segment_tables_still_come_from_the_html(self) -> None:
        self.ingest("a", with_segment_fact(aapl_result()))
        self.assertEqual(self.q("MATCH (n:NarrativeChunk) RETURN count(n)")[0][0], 2)
        kept = self.q("MATCH (m:MetricFact)-[:HAS_SEGMENT]->(s:Segment) RETURN m.fact_origin, s.name, m.cik")
        self.assertEqual(kept, [["table", "Greater China", AAPL_CIK]])
        # ...and the ordinary statement line from the same HTML is gone.
        self.assertEqual(self.q("MATCH (m:MetricFact) WHERE m.fact_origin = 'table' RETURN count(m)")[0][0], 1)

    def test_no_arc_is_left_dangling_on_a_dropped_html_figure(self) -> None:
        buffer, _ = self.ingest("a", aapl_result())
        staged_ids = {r["id"] for r in buffer.load_table("MetricFact").to_pylist()}
        for rel, col in (("REPORTS_METRIC", "to"), ("EXPLAINED_BY", "from")):
            for arc in buffer.load_table(rel).to_pylist():
                self.assertIn(arc[{"to": "to", "from": "from"}[col]], staged_ids, rel)

    def test_provenance_keeps_the_raw_tag_unit_scale_and_period_dates(self) -> None:
        self.ingest("a", aapl_result())
        got = self.q("MATCH (m:MetricFact) WHERE m.canonical_name = 'revenue' AND m.period_end = date('2025-09-27') "
                     "AND m.period_code = 'FY' RETURN m.raw_tag, m.unit, m.scale, m.decimals, m.period_start, "
                     "m.value, m.provenance_tag, m.fiscal_year, m.fiscal_period, m.accession_number")
        self.assertEqual(len(got), 1)
        tag, unit, scale, decimals, start, value, prov, fy, fp, accn = got[0]
        self.assertEqual((tag, unit, scale, decimals, value, prov, fy, fp, accn), (
            "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax", "USD", 6, -6, 416161000000.0,
            "STATED", 2025, "FY", "0000320193-25-000079"))
        self.assertEqual(str(start), "2024-09-29")

    def test_derived_rows_are_tagged_derived_and_show_their_arithmetic(self) -> None:
        self.ingest("a", aapl_result())
        got = self.q("MATCH (m:MetricFact) WHERE m.canonical_name = 'revenue.yoy_growth' AND m.fiscal_year = 2025 "
                     "AND m.period_code = 'FY' RETURN m.provenance_tag, m.value, m.reported_label")
        self.assertEqual(got[0][0], "DERIVED")
        self.assertAlmostEqual(got[0][1], 0.064255, places=6)
        self.assertIn("416161000000 − 391035000000", got[0][2])

    def test_a_failed_fetch_leaves_a_gap_and_never_falls_back_to_html_numbers(self) -> None:
        def down(cik):
            raise OSError("SEC unreachable")

        buffer, _ = self.ingest("a", aapl_result(), fetch_facts=down)
        self.assertIn("AAPL", buffer.xbrl_report["failed"])
        self.assertEqual(self.q("MATCH (m:MetricFact) RETURN count(m)")[0][0], 0)
        self.assertEqual(self.q("MATCH (n:NarrativeChunk) RETURN count(n)")[0][0], 2)   # prose unaffected

    def test_one_issuers_outage_does_not_lose_the_other(self) -> None:
        def flaky(cik):
            if int(cik) == 320193:
                raise OSError("down")
            return fetch(cik)

        buffer, _ = self.ingest("a", aapl_result(), msft_result(), fetch_facts=flaky)
        self.assertEqual(set(buffer.xbrl_report["issuers"]), {"MSFT"})
        self.assertEqual({r[0] for r in self.q("MATCH (m:MetricFact) RETURN DISTINCT m.cik")}, {MSFT_CIK})

    def test_facts_for_another_issuer_are_refused_not_staged(self) -> None:
        buffer, _ = self.ingest("a", aapl_result(), fetch_facts=lambda cik: FACTS[789019])
        self.assertIn("AAPL", buffer.xbrl_report["failed"])
        self.assertEqual(self.q("MATCH (m:MetricFact) RETURN count(m)")[0][0], 0)


# -- 2. chunks connect to the MetricFacts of the same CIK and fiscal period -----

class FactToProseLinks(Graph):
    def links(self):
        return self.q("MATCH (m:MetricFact)-[e:EXPLAINED_BY]->(c:NarrativeChunk) "
                      "RETURN m.canonical_name, m.fiscal_year, m.period_code, m.cik, c.cik, c.item_code, e.method")

    def test_a_fact_links_to_the_mdna_passage_that_names_it_for_the_same_period(self) -> None:
        self.ingest("a", aapl_result())
        got = [r for r in self.links() if r[0] == "revenue"]
        self.assertEqual(got, [["revenue", 2025, "FY", AAPL_CIK, AAPL_CIK, "7", "xbrl-label-match"]])

    def test_prior_year_comparatives_and_other_periods_are_not_linked_to_this_filings_prose(self) -> None:
        self.ingest("a", aapl_result())
        self.assertEqual({r[1] for r in self.links()}, {2025})

    def test_risk_factor_prose_explains_nothing(self) -> None:
        self.ingest("a", aapl_result())
        self.assertNotIn("1A", {r[5] for r in self.links()})

    def test_no_link_ever_crosses_issuers(self) -> None:
        msft = make_result("MSFT", MSFT_CIK)
        msft.filing["accession_number"] = "0000789019-25-000100"
        msft.filing["period_end_date"] = "2025-06-30"
        self.ingest("a", aapl_result(), msft)
        links = self.links()
        self.assertTrue(links)
        self.assertTrue(all(m == c for _, _, _, m, c, *_ in links))

    def test_a_fact_is_filed_under_the_filing_that_reported_it(self) -> None:
        self.ingest("a", aapl_result())
        got = self.q("MATCH (f:Filing)-[:REPORTS_METRIC]->(m:MetricFact) WHERE m.fact_origin = 'xbrl-api' "
                     "RETURN DISTINCT f.accession_number, m.accession_number")
        self.assertTrue(got and all(a == b for a, b in got))

    def test_a_filing_with_no_accession_is_matched_by_form_and_reporting_period(self) -> None:
        r = aapl_result()
        r.filing["accession_number"] = ""
        self.ingest("a", r)
        self.assertGreater(self.q("MATCH (:Filing)-[:REPORTS_METRIC]->(m:MetricFact) "
                                  "WHERE m.fact_origin = 'xbrl-api' RETURN count(m)")[0][0], 0)

    def test_a_filing_is_only_given_the_facts_of_its_own_reporting_period(self) -> None:
        r = aapl_result()
        r.filing["accession_number"] = ""
        r.filing["period_end_date"] = "2023-09-30"     # the FY2023 10-K, not the FY2025 one
        self.ingest("a", r)
        got = self.q("MATCH (:Filing)-[:REPORTS_METRIC]->(m:MetricFact) WHERE m.fact_origin = 'xbrl-api' "
                     "RETURN m.canonical_name, m.accession_number")
        self.assertEqual(got, [["revenue", "0000320193-23-000106"]])


# -- idempotent re-ingestion ----------------------------------------------------

class IdempotentReingestion(Graph):
    def counts(self):
        database = memory_graph.Database(self.db)
        return memory_graph.counts(database)

    def test_loading_the_same_staging_twice_inserts_nothing(self) -> None:
        buffer, first = self.ingest("a", aapl_result(), msft_result())
        before = self.counts()
        second = load(self.db, buffer)
        self.assertEqual(sum(second["report"]["inserted"].values()), 0)
        self.assertEqual(self.counts(), before)

    def test_restaging_from_scratch_yields_identical_ids_and_adds_no_rows(self) -> None:
        a, _ = self.ingest("a", aapl_result(), msft_result())
        before = self.counts()
        b, again = self.ingest("b", aapl_result(), msft_result())
        for table in ("MetricFact", "NarrativeChunk", "Filing", "EXPLAINED_BY", "REPORTS_METRIC"):
            ids = lambda buf: sorted(map(str, buf.load_table(table).to_pylist()))
            self.assertEqual(ids(a), ids(b), table)
        self.assertEqual(sum(again["report"]["inserted"].values()), 0)
        self.assertEqual(self.counts(), before)

    def test_a_fact_repeated_in_later_filings_is_still_one_node(self) -> None:
        self.ingest("a", aapl_result())
        n = self.q("MATCH (m:MetricFact) WHERE m.canonical_name = 'revenue' AND m.period_code = 'FY' "
                   "AND m.period_end = date('2024-09-28') RETURN count(m)")[0][0]
        self.assertEqual(n, 1)

    def test_staging_the_facts_twice_in_one_run_loads_one_node_each(self) -> None:
        buffer = StageBuffer(self.tmp / "s", batch_rows=50)
        buffer.add_result(aapl_result(), numbers="xbrl")
        stage_xbrl_facts(buffer, [("AAPL", AAPL_CIK)], fetch)
        stage_xbrl_facts(buffer, [("AAPL", AAPL_CIK)], fetch)
        buffer.spill()
        load(self.db, buffer)
        total = self.q("MATCH (m:MetricFact) RETURN count(m)")[0][0]
        self.assertEqual(total, self.q("MATCH (m:MetricFact) RETURN count(DISTINCT m.id)")[0][0])


# -- chunking: by SEC item, never through a table ------------------------------

PROSE = "Net sales increased during the year because of higher demand for products and services. " * 3


class Chunking(unittest.TestCase):
    TABLE = ("<table><tr><td>Net sales</td><td>391,035</td></tr>"
             "<tr><td>Cost of sales</td><td>210,352</td></tr><tr><td>Gross margin</td><td>180,683</td></tr></table>")

    def test_a_financial_table_is_never_split_into_chunks_or_leaked_into_prose(self) -> None:
        html = (f"<div><div>Item 7. Management's Discussion and Analysis</div></div><div><div>{PROSE}before.</div></div>"
                f"{self.TABLE}<div><div>{PROSE}after.</div></div>")
        chunks = chunk_body(html)
        text = " ".join(c.text for c in chunks)
        for fragment in ("391,035", "210,352", "180,683", "Cost of sales"):
            self.assertNotIn(fragment, text)
        self.assertEqual({c.section.split(".")[0] for c in chunks}, {"Item 7"})

    def test_chunks_follow_the_item_they_sit_under(self) -> None:
        html = (f"<div><div>Item 1A. Risk Factors</div></div><div><div>{PROSE}risk.</div></div>"
                f"<div><div>Item 7. Management's Discussion</div></div><div><div>{PROSE}mdna.</div></div>")
        sections = {("risk" if "risk." in c.text else "mdna"): c.section for c in chunk_body(html)}
        self.assertTrue(sections["risk"].startswith("Item 1A") and sections["mdna"].startswith("Item 7"))

    def test_a_long_passage_is_split_at_sentence_ends_not_mid_word(self) -> None:
        long = " ".join(f"Sentence {i} explains why net sales changed in segment {i}." for i in range(60))
        html = f"<div><div>Item 7. MD&A</div></div><div><div>{long}</div></div>"
        pieces = [c.text for c in chunk_body(html, max_chars=500)]
        self.assertGreater(len(pieces), 1)
        self.assertTrue(all(p.endswith(".") for p in pieces))
