"""Registry coverage: what the SEC company directory holds and where it came from."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from sandbox_engine.company_resolver import CompanyIndex, CompanyResolver

FIXTURES = Path(__file__).parent / "fixtures"
SAMPLE = (FIXTURES / "company_tickers_sample.json").read_bytes()


def pinned() -> CompanyResolver:
    return CompanyResolver(index=CompanyIndex.from_sec_payload(json.loads(SAMPLE)))


class CoverageReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_counts_companies_and_tickers(self):
        report = pinned().coverage()
        # 24 SEC rows; GOOGL/GOOG share one CIK, so fewer companies than tickers.
        self.assertGreater(report["tickers"], report["companies"])
        self.assertEqual(report["tickers"], 24)

    def test_listed_ticker_reports_ten_digit_cik(self):
        (check,) = pinned().coverage(["aapl"])["checks"]
        self.assertEqual(check["status"], "resolved")
        self.assertEqual(check["ticker"], "AAPL")
        self.assertEqual(check["cik"], "0000320193")
        self.assertEqual(check["name"], "Apple Inc.")

    def test_unknown_ticker_is_not_found_not_an_error(self):
        (check,) = pinned().coverage(["ZZZZZ"])["checks"]
        self.assertEqual(check["status"], "not_found")
        self.assertIsNone(check["cik"])

    def test_source_is_cache_when_downloaded_file_is_readable(self):
        path = self.dir / "company_tickers.json"
        path.write_bytes(SAMPLE)
        report = CompanyResolver(path).coverage()
        self.assertEqual(report["source"], "cache")
        self.assertLess(report["cache_age_seconds"], 60)
        self.assertFalse(report["stale"])

    def test_source_is_seed_offline_and_cache_older_than_a_day_is_stale(self):
        seed = self.dir / "seed.json"
        seed.write_bytes(SAMPLE)
        report = CompanyResolver(self.dir / "absent.json", seed_path=seed).coverage()
        self.assertEqual(report["source"], "seed")
        self.assertIsNone(report["cache_age_seconds"])

        old = self.dir / "old.json"
        old.write_bytes(SAMPLE)
        past = time.time() - 2 * 86400
        os.utime(old, (past, past))
        report = CompanyResolver(old).coverage()
        self.assertTrue(report["stale"])

    def test_source_is_empty_when_nothing_loads(self):
        report = CompanyResolver(self.dir / "absent.json", seed_path=None).coverage()
        self.assertEqual(report["source"], "empty")
        self.assertEqual(report["companies"], 0)


if __name__ == "__main__":
    unittest.main()
