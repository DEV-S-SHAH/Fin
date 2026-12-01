"""Background staging reads the same filing the foreground cold start read.

An issuer that listed last month has a prospectus and no 10-K. The background
job used to ask for the 10-K only, so for such an issuer every staging record
ended ``failed`` and the company never reached the graph.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sandbox_engine.background import BackgroundIngestQueue
from sandbox_engine.tier1_fetch import FilingNotFoundError

_PROSPECTUS = (
    "<html><body>"
    "<table><tr><td>PROSPECTUS SUMMARY</td><td>5</td></tr></table>"
    "<h2>PROSPECTUS SUMMARY</h2>"
    "<p>Anthropic is an AI safety and research company that builds Claude.</p>"
    "<h2>RISK FACTORS</h2>"
    "</body></html>"
)
_META = {
    "ticker": "ANT", "cik": "0002130357", "form": "424B4",
    "accession_number": "0001628280-26-074944", "filing_date": "2026-11-19",
    "url": "https://www.sec.gov/Archives/edgar/data/2130357/000162828026074944/anthropicpbc-424b4.htm",
}


def _no_10k(*_args, **_kwargs):
    raise FilingNotFoundError("No filing with form '10-K' found in recent submissions for ANT")


class BackgroundColdStartFormTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.queue = BackgroundIngestQueue(max_workers=1, staging_dir=self.tmp.name)
        self.addCleanup(self.queue.shutdown)

    def _stage(self, ticker: str) -> dict:
        self.assertTrue(self.queue.enqueue_coldstart_sync(ticker))
        for future in self.queue.tasks:
            future.result(timeout=10)
        lines = Path(self.tmp.name, f"{ticker}.jsonl").read_text().splitlines()
        return json.loads(lines[-1])

    @patch("sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_latest_filing_html", side_effect=_no_10k)
    @patch("sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_best_filing_html",
           return_value=(_PROSPECTUS, dict(_META)))
    def test_newly_listed_issuer_is_staged_from_its_prospectus(self, _best, _latest):
        record = self._stage("ANT")

        self.assertEqual(record["status"], "extracted", record.get("error"))
        self.assertEqual(record["source_filing"]["form"], "424B4")
        self.assertEqual(record["source_filing"]["accession_number"], "0001628280-26-074944")
        self.assertEqual(record["source_filing"]["url"], _META["url"])


if __name__ == "__main__":
    unittest.main()
