"""Cold start through ``ask_rag``: one live Company Facts fetch, inside the Tier-1 budget, then the overlay."""

from __future__ import annotations

import json
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from sandbox_engine import coldstart_overlay
from sandbox_engine import answering
from sandbox_engine import coldstart_flow
from sandbox_engine.company_resolver import CompanyIndex, CompanyResolver, set_default_resolver
from sandbox_engine.coldstart_overlay import ColdFactsLoader, FactsOverlay
from tests.support.xbrl_fixture import microsoft

_FIXTURE = Path(__file__).parent / "fixtures" / "company_tickers_sample.json"


def setUpModule():
    index = CompanyIndex.from_sec_payload(json.loads(_FIXTURE.read_text()))
    set_default_resolver(CompanyResolver(index=index, edgar_fetch=lambda n: (_ for _ in ()).throw(
        AssertionError("no EDGAR"))))


def tearDownModule():
    set_default_resolver(None)


def _kg():
    kg = MagicMock()
    kg.has_company.return_value = False
    del kg.execute
    return kg


class ColdStartOverlay(unittest.TestCase):
    def ask(self, fetch, question="What were Microsoft's total revenues in fiscal 2025?"):
        loader = ColdFactsLoader(FactsOverlay(), fetch_payload=fetch)
        self.addCleanup(loader.close)
        queued = []
        with patch.object(coldstart_overlay, "default_loader", lambda: loader), \
                patch.object(coldstart_flow.background_queue, "enqueue_coldstart_sync", lambda t: queued.append(t) or True), \
                patch("sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_best_filing_html",
                      side_effect=AssertionError("the 10-K must not be downloaded")):
            start = time.monotonic()
            res = answering.ask_rag(_kg(), question)
            return res, time.monotonic() - start, queued, loader

    def test_a_cold_start_is_answered_stated_and_cited_in_under_2_5_seconds(self) -> None:
        calls = []
        res, elapsed, queued, _ = self.ask(lambda cik: (calls.append(cik), time.sleep(0.2), microsoft())[2])
        self.assertLess(elapsed, 2.5)
        self.assertEqual(res["route"], "COLD_START")
        self.assertIn("$281.72 billion", res["text"])
        self.assertEqual(res["verdict"], "SUPPORTED")
        self.assertEqual(len(calls), 1)                       # one document, not one request per tag
        self.assertEqual(queued, ["MSFT"])                    # narrative ingestion continues in the background

    def test_the_second_question_is_served_from_the_overlay_with_no_fetch(self) -> None:
        calls = []
        loader = ColdFactsLoader(FactsOverlay(), fetch_payload=lambda cik: calls.append(cik) or microsoft())
        self.addCleanup(loader.close)
        with patch.object(coldstart_overlay, "default_loader", lambda: loader), \
                patch.object(coldstart_flow.background_queue, "enqueue_coldstart_sync", lambda t: True):
            answering.ask_rag(_kg(), "What were Microsoft's total revenues in fiscal 2025?")
            answering.ask_rag(_kg(), "What were Microsoft's total revenues in fiscal 2024?")
        self.assertEqual(len(calls), 1)

    def test_a_stalled_sec_gives_up_at_the_budget_and_reads_as_an_outage(self) -> None:
        import threading
        from sandbox_engine import sec_facts
        release = threading.Event()
        self.addCleanup(release.set)
        loader = ColdFactsLoader(FactsOverlay(), fetch_payload=lambda cik: (release.wait(10), microsoft())[1], budget=0.3)
        self.addCleanup(loader.close)
        with patch.object(coldstart_overlay, "default_loader", lambda: loader):
            start = time.monotonic()
            concept = sec_facts.fetch_concept("0000789019", "Revenues")
        self.assertIsNone(concept)                       # the answer path's existing "unavailable" case
        self.assertLess(time.monotonic() - start, 0.3 + 0.3)


if __name__ == "__main__":
    unittest.main()


class TestOverlayMemoryBound(unittest.TestCase):
    """The overlay's issuer cap bounds resident memory (a normalised issuer is ~8-10 MB)."""

    def test_default_cap_keeps_server_under_500mb(self):
        from sandbox_engine.coldstart_overlay import DEFAULT_MAX_ISSUERS

        self.assertLessEqual(DEFAULT_MAX_ISSUERS, 8)
