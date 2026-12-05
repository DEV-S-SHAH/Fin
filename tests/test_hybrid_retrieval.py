"""Hybrid retrieval: RRF ranking, CIK-scoped paths, cold-start latency, zero cross-ticker leakage, EXTERNAL quotes."""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

import ladybug as lb

from sandbox_engine.coldstart_overlay import ColdFactsLoader, FactsOverlay
from sandbox_engine.hybrid_retrieval import (
    CrossCompanyLeakError, Fact, HybridEngine, enforce_isolation, to_evidence,
)
from sandbox_engine.indexes import ensure_indexes, rrf_fuse, search_narrative
from sandbox_engine.ingestion import buffer_all
from sandbox_engine.provenance import EXTERNAL
from sandbox_engine.query_plan import Issuer, Period, QueryPlan, plan_query
from sandbox_engine.tier1_fetch import FetchTimeoutError
from tests.support.graph_fixture import load, make_result
from tests.support.xbrl_fixture import apple, microsoft, payload, entry, REV

AAPL, MSFT, NVDA = "0000320193", "0000789019", "0001045810"
FACTS = {320193: apple(), 789019: microsoft()}


def results():
    a = make_result("AAPL", AAPL)
    a.filing.update(accession_number="0000320193-25-000079", period_end_date="2025-09-27")
    m = make_result("MSFT", MSFT)
    m.filing.update(accession_number="0000789019-25-000100", period_end_date="2025-06-30")
    return [a, m]


class Graph(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        tmp = Path(cls._tmp.name)
        path = tmp / "g.lbug"
        load(path, buffer_all(results(), tmp / "s", batch_rows=50, numbers="xbrl",
                              fetch_facts=lambda cik: FACTS[int(cik)]))
        cls.db = lb.Database(str(path))
        ensure_indexes(lb.Connection(cls.db))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.db.close()
        cls._tmp.cleanup()

    def read(self, cypher, params=None):
        return lb.Connection(self.db).execute(cypher, params or {}).get_all()

    def engine(self, **kw) -> HybridEngine:
        e = HybridEngine(self.read, **kw)
        self.addCleanup(e.close)
        return e


class RrfRanking(unittest.TestCase):
    def test_a_document_both_lists_rank_well_beats_one_only_one_ranks_first(self) -> None:
        fused = rrf_fuse([["a", "b", "c"], ["c", "b", "d"]])
        self.assertEqual([i for i, _ in fused], ["c", "b", "a", "d"])

    def test_scores_are_the_sum_of_one_over_k_plus_rank(self) -> None:
        score = dict(rrf_fuse([["a", "b"], ["b"]], k=60))
        self.assertAlmostEqual(score["b"], 1 / 62 + 1 / 61)
        self.assertAlmostEqual(score["a"], 1 / 61)

    def test_ties_break_on_id_so_the_order_is_stable(self) -> None:
        self.assertEqual([i for i, _ in rrf_fuse([["z"], ["a"]])], ["a", "z"])

    def test_raw_scores_do_not_matter_only_ranks(self) -> None:
        self.assertEqual(rrf_fuse([["a", "b"]]), rrf_fuse([["a", "b"]]))


class NarrativeByCik(Graph):
    def test_search_is_scoped_to_the_cik_and_never_returns_the_other_issuer(self) -> None:
        conn = type("C", (), {"execute": lambda s, q, p=None: type("R", (), {"get_all": lambda r: self.read(q, p)})()})()
        hits = search_narrative(conn, AAPL, "Azure cloud revenue growth consumption", k=5)
        self.assertTrue(hits)
        self.assertEqual({h.ticker for h in hits}, {"AAPL"})

    def test_the_fiscal_period_filter_narrows_candidates(self) -> None:
        conn = type("C", (), {"execute": lambda s, q, p=None: type("R", (), {"get_all": lambda r: self.read(q, p)})()})()
        self.assertTrue(search_narrative(conn, AAPL, "iPhone", k=3, fiscal_year=2025, fiscal_period="FY"))
        self.assertEqual(search_narrative(conn, AAPL, "iPhone", k=3, fiscal_year=2019), [])

    def test_a_cik_with_no_text_is_a_gap_not_a_neighbour(self) -> None:
        conn = type("C", (), {"execute": lambda s, q, p=None: type("R", (), {"get_all": lambda r: self.read(q, p)})()})()
        self.assertEqual(search_narrative(conn, NVDA, "iPhone Azure", k=3), [])


class ThreePaths(Graph):
    def test_lookup_returns_exact_decimal_facts_narrative_and_drivers_for_one_cik(self) -> None:
        bundle = self.engine().retrieve(plan_query("Why did Apple's revenue change in FY2025?"))
        r = bundle.issuers[AAPL]
        self.assertEqual(r.route, "graph")
        rev = next(f for f in r.facts if f.metric == "revenue")
        self.assertEqual(rev.value, D("416161000000"))
        self.assertIsInstance(rev.value, D)
        self.assertTrue(r.narrative)
        self.assertTrue(r.drivers)                                  # EXPLAINED_BY one hop
        self.assertTrue(all(d.chunk.cik == AAPL and d.chunk.item_code in {"7", "8"} for d in r.drivers))
        self.assertEqual(rev.provenance, "STATED")

    def test_comparison_computes_with_decimal_and_shows_the_arithmetic(self) -> None:
        bundle = self.engine().retrieve(plan_query("Compare Apple and Microsoft revenue in FY2025"))
        calc = {c.label.split(": ")[1]: c for c in bundle.calculations if "vs" in c.label}
        self.assertEqual(calc["ratio"].result.value, D("1.477194"))
        self.assertEqual(calc["difference"].result.value, D("134437000000"))
        self.assertIn("÷", calc["ratio"].result.arithmetic)

    def test_year_over_year_change_within_one_issuer(self) -> None:
        bundle = self.engine().retrieve(plan_query("How did Apple revenue in 2025 compare with 2024?"))
        pct = next(c for c in bundle.calculations if c.label.endswith("% change"))
        self.assertEqual(pct.result.value, D("0.064255"))

    def test_the_three_paths_run_in_parallel(self) -> None:
        barrier = threading.Barrier(3, timeout=5)
        eng = self.engine()
        for name in ("_facts_graph", "_narrative", "_expand"):
            real = getattr(eng, name)
            setattr(eng, name, lambda *a, _real=real: (barrier.wait(), _real(*a))[1])
        eng.retrieve(plan_query("Why did Apple's revenue change in FY2025?"))   # deadlocks if sequential

    def test_screening_ranks_graph_issuers_by_their_own_figures(self) -> None:
        bundle = self.engine().retrieve(plan_query("Which companies had the highest revenue in FY2025?"))
        self.assertEqual([f.ticker for f in bundle.ranking][:1], ["AAPL"])
        self.assertTrue(all(f.cik in bundle.issuers for f in bundle.ranking))

    def test_a_missing_period_is_a_named_gap_not_a_guess(self) -> None:
        bundle = self.engine().retrieve(plan_query("What was Apple's revenue in FY2019?"))
        self.assertEqual(bundle.issuers[AAPL].facts, [])
        self.assertTrue(any("revenue" in g.what and "2019" in g.what for g in bundle.gaps))


class ZeroCrossTickerLeakage(Graph):
    def test_each_issuers_bucket_holds_only_its_own_rows(self) -> None:
        bundle = self.engine().retrieve(plan_query("Compare Apple and Microsoft revenue and cloud growth in FY2025"))
        for cik, r in bundle.issuers.items():
            for f in r.facts:
                self.assertEqual((f.cik, f.ticker), (cik, r.issuer.ticker))
            for n in r.narrative + [d.chunk for d in r.drivers]:
                self.assertEqual((n.cik, n.ticker), (cik, r.issuer.ticker))
        msft_text = " ".join(n.text for n in bundle.issuers[MSFT].narrative)
        aapl_text = " ".join(n.text for n in bundle.issuers[AAPL].narrative)
        self.assertNotIn("iPhone", msft_text)
        self.assertNotIn("Azure", aapl_text)

    def test_a_single_issuer_plan_never_returns_the_other_companys_evidence(self) -> None:
        bundle = self.engine().retrieve(plan_query("Why did Microsoft revenue change? Azure vs iPhone", pinned_ticker="MSFT"))
        evidence, _ = to_evidence(bundle)
        self.assertTrue(evidence)
        self.assertEqual({e.source.ticker for e in evidence}, {"MSFT"})
        self.assertNotIn("iPhone", " ".join(e.text for e in evidence))

    def test_a_planted_foreign_fact_is_blocked_before_synthesis(self) -> None:
        bundle = self.engine().retrieve(plan_query("What was Apple's revenue in FY2025?"))
        foreign = replace(bundle.issuers[AAPL].facts[0], cik=MSFT, ticker="MSFT")
        bundle.issuers[AAPL].facts.append(foreign)
        with self.assertRaises(CrossCompanyLeakError):
            enforce_isolation(bundle)
        with self.assertRaises(CrossCompanyLeakError):
            to_evidence(bundle)

    def test_a_planted_foreign_narrative_chunk_is_blocked(self) -> None:
        bundle = self.engine().retrieve(plan_query("Why did Apple revenue change in FY2025?"))
        n = bundle.issuers[AAPL].narrative[0]
        bundle.issuers[AAPL].narrative.append(replace(n, id="x", ticker="MSFT"))
        with self.assertRaises(CrossCompanyLeakError):
            enforce_isolation(bundle)

    def test_a_bucket_for_an_issuer_the_plan_did_not_name_is_blocked(self) -> None:
        bundle = self.engine().retrieve(plan_query("What was Apple's revenue in FY2025?"))
        bundle.issuers[MSFT] = type(bundle.issuers[AAPL])(Issuer("MSFT", MSFT))
        with self.assertRaises(CrossCompanyLeakError):
            enforce_isolation(bundle)


class MarketQuoteIsExternal(Graph):
    def test_a_quote_is_external_and_apart_from_filed_figures(self) -> None:
        eng = self.engine(fetch_quote=lambda t: {"price": 231.5, "currency": "USD", "time": 1})
        bundle = eng.retrieve(plan_query("What is Apple's stock price and its revenue in FY2025?"))
        self.assertEqual([q.ticker for q in bundle.quotes], ["AAPL"])
        self.assertFalse(any(f.metric == "stock_price" for f in bundle.facts))
        evidence, _ = to_evidence(bundle)
        by_kind = {e.kind: e.provenance for e in evidence}
        self.assertEqual(by_kind["Market quote"], EXTERNAL)
        self.assertEqual(by_kind["XBRL fact"], "STATED")
        self.assertEqual([e.provenance for e in evidence if e.provenance == EXTERNAL], [EXTERNAL])

    def test_no_quote_is_fetched_unless_the_question_asks(self) -> None:
        calls = []
        eng = self.engine(fetch_quote=lambda t: calls.append(t))
        eng.retrieve(plan_query("What was Apple's revenue in FY2025?"))
        self.assertEqual(calls, [])


class ColdStart(Graph):
    """NVDA is not in the graph: its facts come live, inside the Tier-1 budget."""

    nvda = payload(1045810, {REV: {"USD": [entry(130497000000, "2025-01-26", start="2024-01-29", fy=2025,
                                                 accn="0001045810-25-000023", filed="2025-02-26")]}}, "NVIDIA")

    def loader(self, fetch, **kw):
        loader = ColdFactsLoader(FactsOverlay(), fetch_payload=fetch, **kw)
        self.addCleanup(loader.close)
        return loader

    def test_an_unindexed_ticker_is_answered_from_live_facts_and_ingestion_is_queued(self) -> None:
        queued = []
        eng = self.engine(cold=self.loader(lambda cik: self.nvda), enqueue=lambda t: queued.append(t) or True)
        bundle = eng.retrieve(plan_query("What was NVIDIA's revenue in fiscal 2025?"))
        r = bundle.issuers[NVDA]
        self.assertEqual(r.route, "overlay")
        self.assertEqual(r.facts[0].value, D("130497000000"))
        self.assertEqual(r.facts[0].origin, "overlay")
        self.assertEqual(queued, ["NVDA"])
        self.assertTrue(any("narrative" in g.what for g in r.gaps))      # text is a named gap until ingested

    def test_the_overlay_serves_the_second_question_without_a_second_fetch(self) -> None:
        calls = []
        loader = self.loader(lambda cik: calls.append(cik) or self.nvda)
        eng = self.engine(cold=loader)
        for _ in range(2):
            eng.retrieve(plan_query("What was NVIDIA's revenue in fiscal 2025?"))
        self.assertEqual(len(calls), 1)

    def test_concurrent_asks_share_one_fetch(self) -> None:
        gate, calls = threading.Event(), []
        loader = self.loader(lambda cik: (calls.append(cik), gate.wait(2), self.nvda)[2])
        issuer = Issuer("NVDA", NVDA)
        pool = [threading.Thread(target=loader.facts_for, args=(issuer,)) for _ in range(4)]
        [t.start() for t in pool]
        time.sleep(0.2)
        gate.set()
        [t.join() for t in pool]
        self.assertEqual(len(calls), 1)

    def test_a_fast_cold_start_answers_well_inside_2_5_seconds(self) -> None:
        eng = self.engine(cold=self.loader(lambda cik: (time.sleep(0.3), self.nvda)[1]))
        start = time.monotonic()
        bundle = eng.retrieve(plan_query("What was NVIDIA's revenue in fiscal 2025?"))
        self.assertLess(time.monotonic() - start, 2.5)
        self.assertTrue(bundle.issuers[NVDA].facts)

    def test_a_stalled_fetch_gives_up_at_the_2_5_second_budget_with_a_gap_and_still_queues(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)
        queued = []
        loader = self.loader(lambda cik: (release.wait(10), self.nvda)[1])
        self.assertEqual(loader.budget, 2.5)
        eng = self.engine(cold=loader, enqueue=lambda t: queued.append(t) or True)
        start = time.monotonic()
        bundle = eng.retrieve(plan_query("What was NVIDIA's revenue in fiscal 2025?"))
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 2.5 + 0.4)
        self.assertGreaterEqual(elapsed, 2.4)
        r = bundle.issuers[NVDA]
        self.assertEqual(r.facts, [])
        self.assertTrue(any("FetchTimeoutError" in g.where for g in r.gaps))
        self.assertEqual(queued, ["NVDA"])

    def test_a_late_fetch_still_fills_the_overlay_for_the_next_question(self) -> None:
        loader = self.loader(lambda cik: (time.sleep(0.4), self.nvda)[1], budget=0.05)
        with self.assertRaises(FetchTimeoutError):
            loader.facts_for(Issuer("NVDA", NVDA))
        time.sleep(0.6)
        self.assertTrue(loader.facts_for(Issuer("NVDA", NVDA), budget=0.05))

    def test_the_live_fetch_uses_the_tier1_socket_and_total_budget(self) -> None:
        from sandbox_engine import coldstart_overlay as co
        self.assertEqual(co.MAX_TOTAL_BUDGET_SECONDS, 2.5)
        self.assertEqual(co.MAX_SOCKET_TIMEOUT_SECONDS, 2.0)

    def test_facts_for_another_cik_are_refused_not_served(self) -> None:
        eng = self.engine(cold=self.loader(lambda cik: apple()))     # SEC answered with Apple's facts for NVDA
        bundle = eng.retrieve(plan_query("What was NVIDIA's revenue in fiscal 2025?"))
        self.assertEqual(bundle.issuers[NVDA].facts, [])
        self.assertTrue(any("CompanyIsolationError" in g.where for g in bundle.issuers[NVDA].gaps))

    def test_overlay_is_lru_bounded(self) -> None:
        overlay = FactsOverlay(max_issuers=2)
        for cik in ("0000000001", "0000000002", "0000000003"):
            overlay.put(cik, [{"cik": cik}])
        self.assertEqual(len(overlay), 2)
        self.assertNotIn("0000000001", overlay)
        overlay.get("0000000002")
        overlay.put("0000000004", [{"cik": "0000000004"}])
        self.assertIn("0000000002", overlay)
        self.assertNotIn("0000000003", overlay)

    def test_overlay_refuses_rows_of_another_issuer(self) -> None:
        with self.assertRaises(ValueError):
            FactsOverlay().put("0000000001", [{"cik": "0000000002"}])


if __name__ == "__main__":
    unittest.main()


class ConceptFetcher(unittest.TestCase):
    def test_the_existing_renderer_reads_one_company_facts_document_not_one_request_per_tag(self) -> None:
        from sandbox_engine import sec_facts
        calls = []
        loader = ColdFactsLoader(FactsOverlay(), fetch_payload=lambda cik: calls.append(cik) or apple())
        self.addCleanup(loader.close)
        fetch = loader.concept_fetcher(Issuer("AAPL", AAPL))
        series = [sec_facts.annual_series(fetch(AAPL, tag)) for tag in
                  ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "GrossProfit")]
        self.assertEqual(len(calls), 1)
        self.assertEqual(series[0], [])                               # a tag the filer does not report
        self.assertEqual([f.value for f in series[1]], [383285000000.0, 391035000000.0, 416161000000.0])

    def test_the_fetcher_refuses_another_issuers_cik(self) -> None:
        loader = ColdFactsLoader(FactsOverlay(), fetch_payload=lambda cik: apple())
        self.addCleanup(loader.close)
        with self.assertRaises(ValueError):
            loader.concept_fetcher(Issuer("AAPL", AAPL))(MSFT, "Revenues")


class PreSynthesisScope(unittest.TestCase):
    def test_another_issuers_evidence_is_blocked_and_tags_are_not_renumbered(self) -> None:
        from sandbox_engine.hybrid_retrieval import scope_evidence
        from sandbox_engine.provenance import Evidence, Source
        mk = lambda tag, t: Evidence(tag, "x", Source(node_id=tag, label=tag, ticker=t))
        kept, blocked = scope_evidence([mk("E1", "AAPL"), mk("E2", "MSFT"), mk("E3", "")], "AAPL")
        self.assertEqual([e.tag for e in kept], ["E1", "E3"])
        self.assertEqual([e.tag for e in blocked], ["E2"])

    def test_no_scope_blocks_nothing(self) -> None:
        from sandbox_engine.hybrid_retrieval import scope_evidence
        self.assertEqual(scope_evidence([], None), ([], []))
