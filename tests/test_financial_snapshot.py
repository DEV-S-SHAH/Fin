"""The reported figures offered as evidence for any cold-start question, whatever its wording."""

import unittest

from sandbox_engine.financial_snapshot import snapshot_evidence
from sandbox_engine.provenance import DERIVED, EXTERNAL, STATED

_TAGS = {
    "Revenues": {2024: 100e9, 2025: 120e9},
    "OperatingIncomeLoss": {2024: 40e9, 2025: 45e9},
    "NetIncomeLoss": {2024: 35e9, 2025: 40e9},
    "NetCashProvidedByUsedInOperatingActivities": {2024: 50e9, 2025: 60e9},
    "PaymentsToAcquirePropertyPlantAndEquipment": {2024: 30e9, 2025: 70e9},
}


def _fetch(cik, tag):
    values = _TAGS.get(tag)
    if values is None:
        return None
    rows = [{"start": f"{y}-01-01", "end": f"{y}-12-31", "val": v, "accn": f"0001-{y}", "fy": y, "fp": "FY",
             "form": "10-K", "filed": f"{y + 1}-02-01"} for y, v in values.items()]
    return {"tag": tag, "units": {"USD": rows}}


def _quote(ticker):
    return {"price": 687.5, "currency": "USD", "time": 1765000000}


class TestSnapshot(unittest.TestCase):
    def _refs(self, **kw):
        return snapshot_evidence("META", "1326801", "Meta Platforms", 5,
                                 **{"fetch_concept": _fetch, "fetch_quote": _quote, **kw})

    def test_tags_continue_from_where_the_evidence_stopped(self):
        refs = self._refs()
        self.assertEqual([r.tag for r in refs], [f"E{5 + i}" for i in range(len(refs))])
        self.assertEqual(len({r.tag for r in refs}), len(refs))

    def test_each_kind_of_figure_carries_its_own_provenance(self):
        by_kind = {}
        for r in self._refs():
            by_kind.setdefault(r.provenance, []).append(r.text)
        self.assertTrue(any("total revenue of $120,000,000,000" in t for t in by_kind[STATED]))
        self.assertTrue(any("free cash flow" in t and "computed as" in t for t in by_kind[DERIVED]))
        (quote,) = by_kind[EXTERNAL]
        self.assertIn("$687.50", quote)
        self.assertIn("not an SEC filing", quote)

    def test_the_latest_two_fiscal_years_are_offered(self):
        revenue = [r.text for r in self._refs() if "total revenue" in r.text]
        self.assertEqual(len(revenue), 2)
        self.assertTrue(any("fiscal 2024" in t for t in revenue) and any("fiscal 2025" in t for t in revenue))

    def test_a_missing_quote_leaves_the_filed_figures(self):
        refs = self._refs(fetch_quote=lambda t: None)
        self.assertTrue(refs)
        self.assertNotIn(EXTERNAL, {r.provenance for r in refs})

    def test_a_failing_fetch_gives_no_evidence_rather_than_an_error(self):
        def boom(*a):
            raise OSError("down")
        self.assertEqual(self._refs(fetch_concept=boom, fetch_quote=boom), [])

    def test_no_cik_gives_only_the_quote(self):
        refs = snapshot_evidence("NEWCO", "", "Newco", 1, fetch_concept=_fetch, fetch_quote=_quote)
        self.assertEqual([r.provenance for r in refs], [EXTERNAL])


if __name__ == "__main__":
    unittest.main()
