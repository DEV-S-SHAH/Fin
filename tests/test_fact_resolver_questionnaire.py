"""Fact-resolver behaviours found by the 50-question questionnaire.

Pure tests on a stub FactStore (no DB); the figures are the issuers' own,
read from data/sandbox.lbug when the questionnaire was written.
"""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import date

from sandbox_engine import fact_resolver as fr
from sandbox_engine.fact_resolver import Fact, FactStore, parse_fact_query


def _fact(base, value, end, dur, **kw):
    suffix = f"{dur}-{end.isoformat()}" if dur in ("FY", "3M", "6M", "9M") else end.isoformat()
    return Fact(metric_id=kw.pop("mid", f"{base}-{end}-{dur}-{value}"), canonical=f"{base} ({suffix})",
                base=base, value=float(value), currency="USD",
                statement=kw.pop("statement", "income_statement"), end=end, duration=dur,
                form_type=kw.pop("form", "10-K"), filing_id=kw.pop("fid", "F1"),
                filing_period_end=kw.pop("filed_end", end), **kw)


class _EmptyGraph:
    def execute(self, cypher, params=None):
        return []


class _Store(FactStore):
    def __init__(self, facts, year_end):
        super().__init__(kg=_EmptyGraph())
        self._facts = {"TEST": facts}
        self._ye = year_end

    def year_end_fn(self, ticker):
        return self._ye


DEC = lambda fy: date(fy, 12, 31)


def _compose(store, question):
    fq = parse_fact_query(question, "TEST", store)
    ev = fr._EvidenceBuilder("TEST", "Test Co", store.facts("TEST"), store)
    return fr._compose(fq, store.facts("TEST"), ev)


class InferredDurationTests(unittest.TestCase):
    def test_stated_period_wins_over_inferred_one(self):
        # Tesla's FY2025 10-K: the annual R&D column states its period (6,411);
        # a bare-dated "Research and Development (2025-12-31)" = 2,030 only had
        # FY inferred for it. The conflict made the resolver decline.
        end = date(2025, 12, 31)
        store = _Store([
            _fact("Research and Development", 6411, end, "FY"),
            replace(_fact("Research and Development", 2030, end, "FY"),
                    canonical="Research and Development (2025-12-31)", duration_inferred=True),
        ], DEC)
        text, used = _compose(store, "How much did Test spend on research and development in 2025?")
        self.assertIsNotNone(text)
        self.assertEqual(used[0].value, 6411)


JUNE = lambda fy: date(fy, 6, 30)


class ChangeDirectionTests(unittest.TestCase):
    def setUp(self):
        self.store = _Store([
            _fact("Net Sales", 331839, date(2026, 6, 30), "FY"),
            _fact("Net Sales", 281724, date(2025, 6, 30), "FY"),
        ], JUNE)

    def test_later_year_named_first_still_reads_old_to_new(self):
        # Was: "declined from $331,839 million in FY2026 to $281,724 million in FY2025".
        text, _ = _compose(self.store, "By what percentage did Test's revenue grow in fiscal year 2026 "
                                       "compared with fiscal 2025?")
        self.assertIn("grew", text)
        self.assertIn("+17.8%", text)
        self.assertLess(text.index("281,724"), text.index("331,839"))


class YearOverYearQuarterTests(unittest.TestCase):
    def test_year_over_year_on_a_quarter_compares_the_prior_year_quarter(self):
        # NVIDIA, three months ended July 26, 2026 vs July 27, 2025.
        jan = lambda fy: date(fy, 1, 25)
        store = _Store([
            _fact("Net Sales", 96221, date(2026, 7, 26), "3M", form="10-Q"),
            _fact("Net Sales", 46743, date(2025, 7, 27), "3M", form="10-Q", filed_end=date(2026, 7, 26)),
        ], jan)
        text, used = _compose(store, "How much did Test's revenue grow year over year in the three months "
                                     "ended July 26, 2026?")
        self.assertIsNotNone(text)
        self.assertIn("+105.9%", text)
        self.assertEqual([f.value for f in used], [46743, 96221])


if __name__ == "__main__":
    unittest.main()
