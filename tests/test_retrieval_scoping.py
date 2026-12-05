"""Regression tests for prompt-scoping in :mod:`sandbox_engine.query_ui`.

Retrieval decisions here are pure functions, tested without a database. The
layout they pin: "Compare Apple and Microsoft revenue in the most recent
quarter" used to carry 251 metric nodes and 84k characters of prompt, because
every period of every issuer matched "revenue" -- and a model that has to pick
an answer out of that wall reliably picks the wrong quarter. The fix is scoping.

Run with::

    .venv/bin/python -m unittest sandbox_engine.test_retrieval_scoping
"""

from __future__ import annotations

import unittest

from sandbox_engine.query_ui import (
    _bound_metric_periods,
    _names_issuer,
    _owned_risk_ids,
    _prune_filings,
    _wants_section_index,
)
from sandbox_engine.ufgs_extract import extract_risk_factors


def _risk_section(*headers: str) -> str:
    """An Item 1A slice with one bold header and a paragraph per risk factor."""
    body = (
        " Our suppliers and the supply chain could reduce our gross margin "
        "and adversely affect our results of operations in future periods."
    ) * 2
    return "".join(
        f'<p style="font-weight:bold">{h}</p><p>{body}</p>' for h in headers
    )


class WantsSectionIndexTests(unittest.TestCase):
    """Section nodes are the filing's table of contents. They answer questions
    about the document's structure; for anything else they are hundreds of
    header lines (222 for one Microsoft risk question) the model has to read."""

    def test_structural_questions_get_the_index(self) -> None:
        for q in ("what is the title of 10-k item 7?",
                  "which section covers cybersecurity in the 10-k?",
                  "what does item 1a contain?",
                  "summarize management's discussion and analysis"):
            self.assertTrue(_wants_section_index(q), q)

    def test_a_risk_question_does_not_pull_the_index(self) -> None:
        # Risk factors have their own layer; the contents table adds nothing.
        self.assertFalse(_wants_section_index("what are microsoft's main risk factors around ai?"))

    def test_a_figure_question_does_not_pull_the_index(self) -> None:
        self.assertFalse(_wants_section_index("what was apple's net income in fiscal 2025?"))


class PruneFilingsTests(unittest.TestCase):
    """A general question used to carry every filing an issuer ever made (97
    for Microsoft), each one an evidence line saying only "Form 8-K, filed
    ...". A filing stays when retrieved content hangs off it, or when it is
    one of the issuer's newest few of its form."""

    def setUp(self) -> None:
        self.nodes = [{"id": "MSFT", "type": "Company"}]
        self.edges: list[dict] = []
        self.meta: dict[str, tuple[str, str]] = {}
        # Five 8-Ks, newest last, none reporting anything retrieved.
        for i in range(1, 6):
            self._filing(f"8k-{i}", "8-K", f"2026-0{i}-01")
        # An old 10-K that reports the metric the question is about.
        self._filing("10k-2020", "10-K", "2020-06-30")
        self.nodes.append({"id": "rev-2020", "type": "FinancialMetric"})
        self.edges.append({"source": "10k-2020", "target": "rev-2020", "relation": "REPORTS_METRIC"})

    def _filing(self, fid: str, form: str, period_end: str) -> None:
        self.nodes.append({"id": fid, "type": "Filing"})
        self.edges.append({"source": "MSFT", "target": fid, "relation": "SUBMITTED"})
        self.meta[fid] = (form, period_end)

    def test_keeps_anchoring_filings_and_newest_per_form(self) -> None:
        nodes, _ = _prune_filings(self.nodes, self.edges, self.meta, keep_per_form=2)
        self.assertEqual(
            [n["id"] for n in nodes],
            ["MSFT", "8k-4", "8k-5", "10k-2020", "rev-2020"],
        )

    def test_edges_to_dropped_filings_are_dropped(self) -> None:
        _, edges = _prune_filings(self.nodes, self.edges, self.meta, keep_per_form=2)
        self.assertEqual(
            sorted((e["source"], e["target"]) for e in edges),
            [("10k-2020", "rev-2020"), ("MSFT", "10k-2020"),
             ("MSFT", "8k-4"), ("MSFT", "8k-5")],
        )


class OwnedRiskIdsTests(unittest.TestCase):
    """RiskFactor and CausalRelation carry no edge to a filing, so the issuer
    has to be read back out of their content-addressed ids. A Microsoft
    question must never be handed Tesla's risk factors."""

    def setUp(self) -> None:
        # Two issuers disclosing the *same* risk header: only the filing id
        # tells them apart, which is the case a keyword ranker cannot.
        shared = "Supply chain disruption could materially harm our business"
        self.msft_rf, self.msft_cr, _, _ = extract_risk_factors(
            "", "10-K", "filing-msft-2025", "MSFT",
            item_slice=_risk_section(shared, "Cloud outages could damage our reputation"),
        )
        self.tsla_rf, self.tsla_cr, _, _ = extract_risk_factors(
            "", "10-K", "filing-tsla-2025", "TSLA",
            item_slice=_risk_section(shared),
        )
        self.risk_rows = [
            (rid, rf["rf_header"])
            for rf_map in (self.msft_rf, self.tsla_rf)
            for rid, rf in rf_map.items()
        ]
        self.causal_rows = [
            (cid, c["relation_type"], c["subject_type"], c["subject_name"], c["object_name"])
            for cr_map in (self.msft_cr, self.tsla_cr)
            for cid, c in cr_map.items()
        ]
        # The fixture is only meaningful if both issuers produced nodes.
        self.assertTrue(self.msft_rf and self.tsla_rf and self.msft_cr and self.tsla_cr)

    def test_only_the_scoped_issuers_risk_factors_are_owned(self) -> None:
        rf_ids, _ = _owned_risk_ids(["filing-msft-2025"], self.risk_rows, self.causal_rows)
        self.assertEqual(rf_ids, set(self.msft_rf))

    def test_only_the_scoped_issuers_causal_relations_are_owned(self) -> None:
        _, cr_ids = _owned_risk_ids(["filing-tsla-2025"], self.risk_rows, self.causal_rows)
        self.assertEqual(cr_ids, set(self.tsla_cr))

    def test_no_filings_owns_nothing(self) -> None:
        self.assertEqual(_owned_risk_ids([], self.risk_rows, self.causal_rows), (set(), set()))


class NamesIssuerTests(unittest.TestCase):
    def test_named_by_ticker(self) -> None:
        # q_low is lowercased at the call site, so the helper receives it so.
        self.assertTrue(_names_issuer("how did msft do?", "MSFT", "MICROSOFT CORPORATION"))

    def test_named_by_trading_name_after_suffix_strip(self) -> None:
        # "Apple Inc" never appears verbatim in "Compare Apple and Microsoft",
        # but "apple" does after the corporate suffix falls away.
        self.assertTrue(_names_issuer("compare apple and microsoft", "AAPL", "Apple Inc"))

    def test_corporate_suffix_is_not_required(self) -> None:
        self.assertTrue(_names_issuer("nvidia versus apple", "NVDA", "NVIDIA CORPORATION"))

    def test_unrelated_question_names_no_issuer(self) -> None:
        self.assertFalse(_names_issuer("what is the inflation outlook", "AAPL", "Apple Inc"))
        self.assertFalse(_names_issuer("how stable is the market", "MSFT", "MICROSOFT CORPORATION"))

    def test_short_names_do_not_match_ordinary_words(self) -> None:
        # A two-letter remainder is too likely to be a real word.
        self.assertFalse(_names_issuer("traveled 3M miles", "MMM", "3M Company"))


class BoundMetricPeriodsTests(unittest.TestCase):
    def setUp(self) -> None:
        # accession -> ticker for every filing that reports something below.
        self.filer: dict[str, str] = {}

    def _filer(self, acc: str, tick: str) -> None:
        self.filer[acc] = tick

    def _candidate(self, mid: str, name: str, pend: str) -> tuple:
        return (mid, name, "income_statement", "lin", pend, "net sales")

    def test_issuers_do_not_crowd_each_other_out(self) -> None:
        # Apple and Microsoft must both survive a comparison query: the cap
        # applies per issuer, not to the concept as a whole.
        self._filer("a1", "AAPL")
        self._filer("m1", "MSFT")
        metric_filers = {"qa": {"a1"}, "qm": {"m1"}}
        candidates = [
            self._candidate("qa", "Net Sales (3M-2026-06-27)", "2026-06-27"),
            self._candidate("qm", "Net Sales (3M-2026-03-31)", "2026-03-31"),
        ]
        kept = _bound_metric_periods(candidates, "most recent quarter", self.filer, metric_filers)
        self.assertEqual({k[0] for k in kept}, {"qa", "qm"})

    def test_only_newest_periods_of_an_issuer_are_kept(self) -> None:
        self._filer("f1", "AAPL")
        self._filer("f2", "AAPL")
        self._filer("f3", "AAPL")
        self._filer("f4", "AAPL")
        metric_filers = {f"q{i}": {f"f{i}"} for i in (1, 2, 3, 4)}
        candidates = [
            self._candidate("q1", "Net Sales (3M-2026-06-27)", "2026-06-27"),
            self._candidate("q2", "Net Sales (3M-2026-03-28)", "2026-03-28"),
            self._candidate("q3", "Net Sales (3M-2025-12-27)", "2025-12-27"),
            self._candidate("q4", "Net Sales (3M-2025-09-27)", "2025-09-27"),
        ]
        kept = _bound_metric_periods(candidates, "latest quarter", self.filer, metric_filers)
        self.assertEqual([k[0] for k in kept], ["q1", "q2", "q3"])

    def test_a_series_question_gets_a_larger_cap(self) -> None:
        for i in range(20):
            self._filer(f"f{i}", "AAPL")
        metric_filers = {f"q{i}": {f"f{i}"} for i in range(20)}
        candidates = [
            self._candidate(f"q{i}", f"Net Sales (3M-202{i}-06-2{i})", f"202{i}-06-2{i}")
            for i in range(20)
        ]
        kept_narrow = _bound_metric_periods(candidates, "latest quarter", self.filer, metric_filers)
        kept_series = _bound_metric_periods(candidates, "quarterly revenue trend", self.filer, metric_filers)
        self.assertEqual(len(kept_narrow), 3)
        self.assertGreater(len(kept_series), 3)

    def test_undated_periods_sort_last(self) -> None:
        # With five periods for one issuer and a cap of three, the undated and
        # the oldest dated periods are the ones cut -- the newest first, the
        # open-ended one last of all.
        for i in range(1, 6):
            self._filer(f"f{i}", "AAPL")
        metric_filers = {f"q{i}": {f"f{i}"} for i in range(1, 5)} | {"qn": {"f5"}}
        candidates = [
            self._candidate("qn", "Net Sales (FY2024)", None),
            self._candidate("q1", "Net Sales (3M-2026-06-27)", "2026-06-27"),
            self._candidate("q2", "Net Sales (3M-2026-03-28)", "2026-03-28"),
            self._candidate("q3", "Net Sales (3M-2025-12-27)", "2025-12-27"),
            self._candidate("q4", "Net Sales (3M-2025-09-27)", "2025-09-27"),
        ]
        kept = _bound_metric_periods(candidates, "latest quarter", self.filer, metric_filers)
        self.assertEqual([k[0] for k in kept], ["q1", "q2", "q3"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()