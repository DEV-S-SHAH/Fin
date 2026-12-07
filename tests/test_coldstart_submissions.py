"""Cold start from SEC's two live JSON documents: submissions (identity, fiscal year-end,
recent accessions) and Company Facts (figures), fetched in parallel inside the Tier-1 budget."""

from __future__ import annotations

import json
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from sandbox_engine.coldstart_overlay import ColdFactsLoader, FactsOverlay
from sandbox_engine.query_plan import Issuer
from sandbox_engine.tier1_fetch import FetchTimeoutError, FilingNotFoundError, SECRuntimeFetcher
from sandbox_engine.xbrl_companyfacts import normalize_company_facts
from tests.support.xbrl_fixture import REV, entry, payload

_UNREGISTERED = "ZZZZ"


def _facts(end: str, start: str, cik: int = 1234567, **kw):
    """One FY revenue fact, filed as a 10-K."""
    return payload(cik, {REV: {"USD": [entry(1000000, end, start=start, **kw)]}}, "Zed Corp")


class FiscalYearEndFromSubmissions(unittest.TestCase):
    """SEC's ``fiscalYearEnd`` ("MMDD") sets the fiscal calendar of an issuer not in the registry."""

    def _fy(self, fye: str, end: str, start: str) -> tuple[int, str]:
        rows = normalize_company_facts(_facts(end, start), ticker=_UNREGISTERED,
                                       expected_cik="1234567", fiscal_year_end=fye)
        row = next(r for r in rows if r["canonical_name"] == "revenue")
        return row["fiscal_year"], row["fiscal_period"]

    def test_a_june_year_end_names_the_year_it_ends_in(self) -> None:
        # July 2024 - June 2025 is FY2025 for a June filer; a December default would say FY2025 too
        # for the end date, so also check the first quarter, which a December default gets wrong.
        self.assertEqual(self._fy("0630", "2025-06-30", "2024-07-01"), (2025, "FY"))
        rows = normalize_company_facts(
            payload(1234567, {REV: {"USD": [entry(5, "2024-09-30", start="2024-07-01", form="10-Q", fp="Q1")]}}),
            ticker=_UNREGISTERED, expected_cik="1234567", fiscal_year_end="0630")
        q1 = next(r for r in rows if r["canonical_name"] == "revenue")
        self.assertEqual((q1["fiscal_year"], q1["fiscal_period"]), (2025, "Q1"))

    def test_a_52_53_week_year_ending_just_before_month_end_stays_in_its_year(self) -> None:
        # SEC lists "1228"; the year actually closed Dec 31 2022 (a 53-week year). Still FY2022.
        self.assertEqual(self._fy("1228", "2022-12-31", "2022-01-02"), (2022, "FY"))

    def test_a_52_53_week_year_ending_days_into_january_belongs_to_the_prior_year(self) -> None:
        self.assertEqual(self._fy("0103", "2023-01-03", "2022-01-02")[0], 2022)

    def test_a_retail_year_closing_days_into_the_next_month_is_named_for_the_month_it_belongs_to(self) -> None:
        # Listed "0131"; the 53-week year closed Saturday Feb 3 2018. Fiscal years are named by the
        # calendar year they end in, and this one belongs to January 2018: FY2018, not FY2019.
        self.assertEqual(self._fy("0131", "2018-02-03", "2017-01-29")[0], 2018)
        self.assertEqual(self._fy("0131", "2019-02-02", "2018-02-04")[0], 2019)
        # Listed "1031"; the year closed Saturday Nov 3 2018: FY2018.
        self.assertEqual(self._fy("1031", "2018-11-03", "2017-10-29")[0], 2018)

    def test_a_filer_with_no_annual_facts_still_gets_its_calendar(self) -> None:
        only_q = payload(1234567, {REV: {"USD": [entry(5, "2024-09-30", start="2024-07-01", form="10-Q", fp="Q1")]}})
        rows = normalize_company_facts(only_q, ticker=_UNREGISTERED, expected_cik="1234567", fiscal_year_end="0630")
        self.assertTrue(rows)

    def test_the_registry_still_wins_for_a_registered_issuer(self) -> None:
        from tests.support.xbrl_fixture import apple
        rows = normalize_company_facts(apple(), ticker="AAPL", expected_cik="320193", fiscal_year_end="1231")
        fy = {r["fiscal_year"] for r in rows if r["canonical_name"] == "revenue" and r["period_end"] == "2024-09-28"}
        self.assertEqual(fy, {2024})          # Apple's registered Sep calendar, not SEC's bogus 1231


def _submissions(cik: str = "0001234567", fye: str = "0630") -> dict:
    """The shape of data.sec.gov/submissions/CIK##########.json (newest filing first)."""
    forms = ["8-K", "10-Q", "4", "10-K", "10-Q", "8-K", "10-Q"]
    n = len(forms)
    return {
        "cik": cik.lstrip("0"), "name": "Zed Corp", "tickers": [_UNREGISTERED], "exchanges": ["Nasdaq"],
        "sic": "7372", "sicDescription": "Services-Prepackaged Software", "stateOfIncorporation": "DE",
        "fiscalYearEnd": fye,
        "filings": {"recent": {
            "form": forms,
            "accessionNumber": [f"0001234567-25-{i:06d}" for i in range(n)],
            "filingDate": [f"2025-0{9 - i}-15" for i in range(n)],
            "reportDate": [f"2025-0{9 - i}-01" for i in range(n)],
            "primaryDocument": [f"d{i}.htm" for i in range(n)],
        }},
    }


class SubmissionsProfile(unittest.TestCase):
    def test_the_profile_carries_identity_fiscal_year_end_and_recent_accessions(self) -> None:
        from sandbox_engine.edgar_submissions import entity_profile
        p = entity_profile(_submissions(), expected_cik="1234567")
        self.assertEqual((p["name"], p["cik"], p["fiscal_year_end"]), ("Zed Corp", "0001234567", "0630"))
        self.assertEqual(p["sic"], "7372")
        by_form = {f: [x["accession_number"] for x in p["recent_filings"] if x["form"] == f]
                   for f in ("10-K", "10-Q", "8-K")}
        self.assertEqual(by_form["10-K"], ["0001234567-25-000003"])
        self.assertEqual(by_form["10-Q"], ["0001234567-25-000001", "0001234567-25-000004", "0001234567-25-000006"])
        self.assertEqual(by_form["8-K"], ["0001234567-25-000000", "0001234567-25-000005"])

    def test_other_forms_are_left_out_and_the_list_is_bounded(self) -> None:
        from sandbox_engine.edgar_submissions import entity_profile
        p = entity_profile(_submissions(), expected_cik="1234567")
        self.assertNotIn("4", {x["form"] for x in p["recent_filings"]})
        s = _submissions()
        s["filings"]["recent"] = {k: v * 20 for k, v in s["filings"]["recent"].items()}
        self.assertLessEqual(len(entity_profile(s, expected_cik="1234567")["recent_filings"]), 15)

    def test_a_document_for_another_issuer_is_refused(self) -> None:
        from sandbox_engine.edgar_submissions import entity_profile
        from sandbox_engine.xbrl_companyfacts import CompanyIsolationError
        with self.assertRaises(CompanyIsolationError):
            entity_profile(_submissions(cik="0000320193"), expected_cik="1234567")

    def test_a_missing_or_malformed_fiscal_year_end_is_absent_not_guessed(self) -> None:
        from sandbox_engine.edgar_submissions import entity_profile
        for bad in ("", None, "13XX", "0230x"):
            s = _submissions()
            s["fiscalYearEnd"] = bad
            self.assertIsNone(entity_profile(s, expected_cik="1234567")["fiscal_year_end"])


class OverlayLRU(unittest.TestCase):
    """The overlay holds at most ``max_issuers`` issuers, dropping the least recently used."""

    @staticmethod
    def _put(overlay, n: int) -> str:
        cik = str(n).zfill(10)
        overlay.put(cik, [{"cik": cik, "canonical_name": "revenue"}], {}, entity={"cik": cik, "name": f"Co {n}"})
        return cik

    def test_the_least_recently_stored_issuer_is_evicted_past_the_cap(self) -> None:
        from sandbox_engine.coldstart_overlay import FactsOverlay
        ov = FactsOverlay(max_issuers=3)
        ciks = [self._put(ov, n) for n in (1, 2, 3, 4)]
        self.assertEqual(len(ov), 3)
        self.assertIsNone(ov.get(ciks[0]))
        self.assertTrue(all(ov.get(c) for c in ciks[1:]))

    def test_reading_an_issuer_protects_it_from_eviction(self) -> None:
        from sandbox_engine.coldstart_overlay import FactsOverlay
        ov = FactsOverlay(max_issuers=3)
        c1, c2, c3 = (self._put(ov, n) for n in (1, 2, 3))
        ov.get(c1)                                  # c2 is now the oldest
        self._put(ov, 4)
        self.assertIsNotNone(ov.get(c1))
        self.assertIsNone(ov.get(c2))
        self.assertIsNotNone(ov.get(c3))

    def test_the_entity_record_is_evicted_with_its_rows(self) -> None:
        from sandbox_engine.coldstart_overlay import FactsOverlay
        ov = FactsOverlay(max_issuers=1)
        c1 = self._put(ov, 1)
        self.assertEqual(ov.entity(c1)["name"], "Co 1")
        self._put(ov, 2)
        self.assertIsNone(ov.entity(c1))

    def test_a_stale_issuer_is_dropped_with_its_entity(self) -> None:
        from sandbox_engine.coldstart_overlay import FactsOverlay
        now = [0.0]
        ov = FactsOverlay(max_issuers=3, ttl=10, clock=lambda: now[0])
        c1 = self._put(ov, 1)
        now[0] = 11.0
        self.assertIsNone(ov.entity(c1))
        self.assertEqual(len(ov), 0)

    def test_an_entity_for_another_issuer_is_refused(self) -> None:
        from sandbox_engine.coldstart_overlay import FactsOverlay
        ov = FactsOverlay()
        with self.assertRaises(ValueError):
            ov.put("0000000001", [{"cik": "0000000001"}], {}, entity={"cik": "0000000002"})

    def test_a_long_run_of_issuers_never_exceeds_the_cap(self) -> None:
        from sandbox_engine.coldstart_overlay import FactsOverlay
        ov = FactsOverlay(max_issuers=4)
        for n in range(1, 60):
            self._put(ov, n)
            self.assertLessEqual(len(ov), 4)
        self.assertEqual([bool(ov.get(str(n).zfill(10))) for n in (55, 56, 57, 58, 59)],
                         [False, True, True, True, True])


# ---------------------------------------------------------------------------
# ColdFactsLoader: the two documents in parallel, inside the Tier-1 budget
# ---------------------------------------------------------------------------


#: conftest turns this off for every test; the live-guard test below puts the real one back and
#: patches only ``safe_urlopen``, so the SSRF check, headers and timeouts run for real.
_REAL_GET_BUDGETED = SECRuntimeFetcher.get_budgeted

_ISSUER = Issuer(_UNREGISTERED, "0001234567", "Zed Corp")


def _quarterly_only() -> dict:
    """Only 10-Q facts: nothing in the payload reveals the fiscal year-end, so only SEC's does."""
    return payload(1234567, {REV: {"USD": [
        entry(5, "2024-09-30", start="2024-07-01", form="10-Q", fp="Q1"),
        entry(7, "2024-12-31", start="2024-10-01", form="10-Q", fp="Q2"),
    ]}}, "Zed Corp")


def _annual() -> dict:
    return _facts("2025-06-30", "2024-07-01")


class ParallelColdFetch(unittest.TestCase):
    def loader(self, facts, subs, **kw) -> ColdFactsLoader:
        loader = ColdFactsLoader(FactsOverlay(), fetch_payload=facts, fetch_submissions=subs, **kw)
        self.addCleanup(loader.close)
        return loader

    def test_both_documents_are_fetched_in_parallel_and_answer_inside_2_5_seconds(self) -> None:
        starts: list[tuple[str, float]] = []

        def slow(name, doc):
            def fetch(cik):
                starts.append((name, time.monotonic()))
                time.sleep(0.5)
                return doc
            return fetch

        loader = self.loader(slow("facts", _quarterly_only()), slow("subs", _submissions()))
        t0 = time.monotonic()
        rows = loader.facts_for(_ISSUER)
        elapsed = time.monotonic() - t0
        self.assertTrue(rows)
        self.assertLess(elapsed, 0.9)                          # 0.5 + 0.5 in series would be 1.0
        self.assertLess(elapsed, 2.5)
        self.assertEqual(len(starts), 2)
        self.assertLess(abs(starts[0][1] - starts[1][1]), 0.25)  # both requests left together

    def test_the_fiscal_year_end_in_the_submissions_sets_the_fiscal_year_of_every_fact(self) -> None:
        loader = self.loader(lambda c: _quarterly_only(), lambda c: _submissions(fye="0630"))
        by_end = {r["period_end"]: (r["fiscal_year"], r["fiscal_period"])
                  for r in loader.facts_for(_ISSUER) if r["canonical_name"] == "revenue"}
        # A June filer: Jul-Sep 2024 is the first quarter of FY2025, Oct-Dec the second.
        self.assertEqual(by_end["2024-09-30"], (2025, "Q1"))
        self.assertEqual(by_end["2024-12-31"], (2025, "Q2"))

    def test_the_entity_profile_lands_in_the_overlay_beside_the_rows(self) -> None:
        loader = self.loader(lambda c: _annual(), lambda c: _submissions())
        loader.facts_for(_ISSUER)
        entity = loader.overlay.entity(_ISSUER.cik)
        self.assertEqual(entity["fiscal_year_end"], "0630")
        self.assertEqual([f["accession_number"] for f in entity["recent_filings"] if f["form"] == "10-K"],
                         ["0001234567-25-000003"])

    def test_derived_ratios_are_exact_decimals(self) -> None:
        from decimal import Decimal
        facts = payload(1234567, {
            REV: {"USD": [entry(300, "2025-06-30", start="2024-07-01", decimals=0)]},
            "GrossProfit": {"USD": [entry(100, "2025-06-30", start="2024-07-01", decimals=0)]},
        })
        rows = self.loader(lambda c: facts, lambda c: _submissions()).facts_for(_ISSUER)
        margin = next(r for r in rows if r["canonical_name"] == "gross_margin")
        self.assertIsInstance(margin["value"], Decimal)
        self.assertEqual(margin["value"].quantize(Decimal("0.0001")), Decimal("0.3333"))   # 100 / 300

    def test_a_failed_submissions_fetch_falls_back_to_the_facts_own_year_ends(self) -> None:
        def boom(cik):
            raise FilingNotFoundError("404")
        loader = self.loader(lambda c: _annual(), boom)
        rows = loader.facts_for(_ISSUER)
        self.assertTrue(rows)
        self.assertEqual({r["fiscal_year"] for r in rows if r["period_end"] == "2025-06-30"}, {2025})
        self.assertIsNone(loader.overlay.entity(_ISSUER.cik))

    def test_a_stalled_submissions_fetch_cannot_hold_the_answer_past_the_budget(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)
        loader = self.loader(lambda c: _annual(), lambda c: (release.wait(10), _submissions())[1], budget=0.4)
        t0 = time.monotonic()
        rows = loader.facts_for(_ISSUER)
        self.assertLess(time.monotonic() - t0, 0.4 + 0.3)
        self.assertTrue(rows)

    def test_submissions_for_another_issuer_are_never_used(self) -> None:
        loader = self.loader(lambda c: _annual(), lambda c: _submissions(cik="0000320193", fye="0331"))
        rows = loader.facts_for(_ISSUER)
        self.assertEqual({r["fiscal_year"] for r in rows if r["period_end"] == "2025-06-30"}, {2025})
        self.assertIsNone(loader.overlay.entity(_ISSUER.cik))

    def test_a_failed_facts_fetch_is_still_an_error_whatever_the_submissions_say(self) -> None:
        def boom(cik):
            raise FilingNotFoundError("404")
        with self.assertRaises(FilingNotFoundError):
            self.loader(boom, lambda c: _submissions()).facts_for(_ISSUER)

    def test_a_stalled_facts_fetch_times_out_at_the_budget(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)
        loader = self.loader(lambda c: (release.wait(10), _annual())[1], lambda c: _submissions(), budget=0.3)
        with self.assertRaises(FetchTimeoutError):
            loader.facts_for(_ISSUER)

    def test_concurrent_questions_share_one_pair_of_requests(self) -> None:
        calls = {"facts": 0, "subs": 0}

        def facts(cik):
            calls["facts"] += 1
            time.sleep(0.2)
            return _annual()

        def subs(cik):
            calls["subs"] += 1
            return _submissions()

        loader = self.loader(facts, subs)
        threads = [threading.Thread(target=loader.facts_for, args=(_ISSUER,)) for _ in range(5)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(calls, {"facts": 1, "subs": 1})


class LiveFetchGuards(unittest.TestCase):
    """The default fetchers: SSRF-checked, allow-listed hosts, a declared User-Agent, 2.0 s sockets."""

    def _response(self, body: dict):
        resp = MagicMock()
        resp.read.return_value = json.dumps(body, default=str).encode()
        resp.headers = {}
        resp.status = 200
        resp.__enter__.return_value = resp
        return resp

    def test_both_endpoints_are_requested_with_the_declared_agent_and_a_capped_socket_timeout(self) -> None:
        seen: list[tuple[str, float, dict]] = []

        def fake_open(url, timeout, config, headers):
            seen.append((url, timeout, dict(headers)))
            time.sleep(0.3)
            return self._response(_submissions() if "/submissions/" in url else _annual())

        loader = ColdFactsLoader(FactsOverlay())
        self.addCleanup(loader.close)
        with patch.dict("os.environ", {"SEC_USER_AGENT": "FinGraph Tests ops@fingraph.io"}), \
                patch.object(SECRuntimeFetcher, "get_budgeted", _REAL_GET_BUDGETED), \
                patch("sandbox_engine.tier1_fetch.safe_urlopen", fake_open):
            t0 = time.monotonic()
            loader.facts_for(_ISSUER)
            elapsed = time.monotonic() - t0
        urls = sorted(u for u, _, _ in seen)
        self.assertEqual(urls, ["https://data.sec.gov/api/xbrl/companyfacts/CIK0001234567.json",
                                "https://data.sec.gov/submissions/CIK0001234567.json"])
        self.assertTrue(all(h["User-Agent"] == "FinGraph Tests ops@fingraph.io" for _, _, h in seen))
        self.assertTrue(all(0 < t <= 2.0 for _, t, _ in seen))
        self.assertLess(elapsed, 0.55)                          # in parallel: ~0.3, not ~0.6
        self.assertEqual(loader.overlay.entity(_ISSUER.cik)["fiscal_year_end"], "0630")

    def test_a_host_off_the_allow_list_is_refused_before_any_request(self) -> None:
        from sandbox_engine.ssrf import DEFAULT_CONFIG, validate_url
        ok, _ = validate_url("https://data.sec.gov/submissions/CIK0001234567.json", DEFAULT_CONFIG)
        bad, _ = validate_url("https://evil.example.com/submissions/CIK0001234567.json", DEFAULT_CONFIG)
        self.assertTrue(ok)
        self.assertFalse(bad)


class EndToEndLatency(unittest.TestCase):
    """A question about an issuer the graph lacks, through ``ask_rag``, with both SEC documents slow."""

    @classmethod
    def setUpClass(cls) -> None:
        from pathlib import Path
        from sandbox_engine.company_resolver import CompanyIndex, CompanyResolver, set_default_resolver
        fixture = Path(__file__).parent / "fixtures" / "company_tickers_sample.json"
        set_default_resolver(CompanyResolver(index=CompanyIndex.from_sec_payload(json.loads(fixture.read_text())),
                                             edgar_fetch=lambda n: (_ for _ in ()).throw(AssertionError("no EDGAR"))))
        cls.addClassCleanup(set_default_resolver, None)

    def test_a_cold_issuer_is_answered_cited_in_under_2_5_seconds_with_no_filing_download(self) -> None:
        from sandbox_engine import coldstart_overlay
        from sandbox_engine import answering
        from sandbox_engine import coldstart_flow
        from tests.support.xbrl_fixture import microsoft

        def slow(doc):
            return lambda cik: (time.sleep(0.8), doc)[1]

        msft_subs = _submissions(cik="0000789019", fye="0630") | {"name": "MICROSOFT CORP", "tickers": ["MSFT"]}
        loader = ColdFactsLoader(FactsOverlay(), fetch_payload=slow(microsoft()), fetch_submissions=slow(msft_subs))
        self.addCleanup(loader.close)
        kg = MagicMock()
        kg.has_company.return_value = False
        del kg.execute
        with patch.object(coldstart_overlay, "default_loader", lambda: loader), \
                patch.object(coldstart_flow.background_queue, "enqueue_coldstart_sync", lambda t: True), \
                patch("sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_best_filing_html",
                      side_effect=AssertionError("the 10-K must not be downloaded")):
            t0 = time.monotonic()
            res = answering.ask_rag(kg, "What were Microsoft's total revenues in fiscal 2025?")
            elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 2.5)
        self.assertEqual(res["route"], "COLD_START")
        self.assertEqual(res["verdict"], "SUPPORTED")
        self.assertIn("$281.72 billion", res["text"])
        self.assertEqual(loader.overlay.entity("0000789019")["fiscal_year_end"], "0630")


if __name__ == "__main__":
    unittest.main()
