"""Company resolver: SEC ticker index, search ranking, EDGAR fallback.

Fixtures are real SEC data: ``company_tickers_sample.json`` is a subset of
``https://www.sec.gov/files/company_tickers.json`` (file order preserved, which
is SEC's market-cap order), and the ``edgar_company_*.atom`` files are captured
``browse-edgar?action=getcompany&output=atom`` responses.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import pytest

from sandbox_engine.company_resolver import (
    CompanyIndex,
    CompanyResolver,
    load_index,
    parse_edgar_company_feed,
    refresh_index,
    SEED_PATH,
)

FIXTURES = Path(__file__).parent / "fixtures"


def sample_index() -> CompanyIndex:
    payload = json.loads((FIXTURES / "company_tickers_sample.json").read_text())
    return CompanyIndex.from_sec_payload(payload)


class TestSearchRanking(unittest.TestCase):
    def setUp(self):
        self.index = sample_index()

    def test_exact_ticker_ranks_first(self):
        results = self.index.search("fox")

        self.assertEqual(results[0].ticker, "FOX")
        self.assertEqual(results[0].match, "ticker")
        self.assertEqual(results[0].name, "Fox Corp")
        self.assertEqual(results[0].cik, "0001754301")

    def test_name_prefix_follows_ticker_in_market_cap_order(self):
        results = self.index.search("fox")

        # FOX is the exact ticker (Fox Corp); Fox Factory is the next name
        # prefix. Fox Corp is not repeated for its FOXA share class.
        self.assertEqual([r.name for r in results[:2]], ["Fox Corp", "FOX FACTORY HOLDING CORP"])
        self.assertEqual(results[1].match, "prefix")
        self.assertEqual(len({r.cik for r in results}), len(results))

    def test_prefix_ranks_by_prominence(self):
        names = [r.name for r in self.index.search("App")]

        self.assertEqual(names[:2], ["Apple Inc.", "Apple Hospitality REIT, Inc."])

    def test_fuzzy_catches_typos_after_prefix_matches(self):
        results = self.index.search("Microsft")

        self.assertEqual(results[0].ticker, "MSFT")
        self.assertEqual(results[0].match, "fuzzy")

    def test_share_class_ticker_is_reported_as_typed(self):
        results = self.index.search("brk.a")

        self.assertEqual(results[0].ticker, "BRK-A")
        self.assertEqual(results[0].name, "BERKSHIRE HATHAWAY INC")

    def test_brand_alias_surfaces_the_sec_registrant(self):
        results = self.index.search("Google")

        self.assertEqual(results[0].name, "Alphabet Inc.")
        self.assertEqual(results[0].ticker, "GOOGL")

    def test_results_capped_at_limit(self):
        payload = {
            str(i): {"cik_str": 1000 + i, "ticker": f"ZZ{i:02d}", "title": f"Zeta Widgets {i} Inc"}
            for i in range(25)
        }
        index = CompanyIndex.from_sec_payload(payload)

        self.assertEqual(len(index.search("Zeta")), 10)
        self.assertEqual(len(index.search("Zeta", limit=3)), 3)

    def test_blank_query_returns_nothing(self):
        self.assertEqual(self.index.search("   "), [])


class TestFindInText(unittest.TestCase):
    """Which company does a question name? Resolved, ambiguous, or none."""

    def setUp(self):
        self.index = sample_index()

    def assertResolves(self, text, ticker):
        res = self.index.find_in_text(text)
        self.assertEqual(res.status, "resolved", text)
        self.assertEqual(res.ticker, ticker, text)

    def assertNotFound(self, text):
        res = self.index.find_in_text(text)
        self.assertEqual(res.status, "not_found", f"{text!r} -> {res}")
        self.assertIsNone(res.ticker)

    def test_capitalized_name_with_possessive(self):
        self.assertResolves("What was Apple's gross margin?", "AAPL")
        self.assertResolves("how is Tesla's margin trending", "TSLA")

    def test_exact_name_beats_longer_names_it_prefixes(self):
        # "apple" is exactly Apple Inc. and only a prefix of Apple Hospitality.
        res = self.index.find_in_text("Apple revenue")
        self.assertEqual(res.company.name, "Apple Inc.")

    def test_unique_name_prefix_resolves(self):
        # SEC files Rivian as "Rivian Automotive, Inc. / DE".
        self.assertResolves("Rivian deliveries in Q3", "RIVN")

    def test_multi_word_names_match_in_any_case(self):
        self.assertResolves("what does JP MORGAN DO", "JPM")
        self.assertResolves("jpmorgan chase deposits", "JPM")
        self.assertResolves("brown & brown premiums", "BRO")

    def test_brand_alias_resolves_to_sec_record(self):
        res = self.index.find_in_text("Google search margins")
        self.assertEqual(res.ticker, "GOOGL")
        self.assertEqual(res.company.name, "Alphabet Inc.")
        self.assertEqual(res.company.cik, "0001652044")

    def test_lowercase_single_word_is_not_a_company(self):
        # Fox Corp normalises to "fox": prose must not route to it.
        self.assertNotFound("the quick brown fox jumps over the lazy dog")
        self.assertNotFound("tesla margins")

    def test_questions_without_a_company(self):
        for text in (
            "What is the capital of France?",
            "net sales in 2024",
            "what are the latest operational risk factors?",
            "asdfghjk 12345 !@#$",
            "",
        ):
            with self.subTest(text=text):
                self.assertNotFound(text)

    def test_cashtag_and_bare_ticker(self):
        self.assertResolves("What was $aapl revenue in 2023?", "AAPL")
        self.assertResolves("MSFT cloud revenue breakdown", "MSFT")

    def test_unindexed_cashtag_is_kept_without_a_record(self):
        # Explicit user intent: an unknown $TICKER still routes, unnamed.
        res = self.index.find_in_text("analyze $PLTR contracts")
        self.assertEqual(res.status, "resolved")
        self.assertEqual(res.ticker, "PLTR")
        self.assertIsNone(res.company)

    def test_bare_uppercase_word_must_be_a_real_ticker(self):
        self.assertNotFound("What does NATO spend on defense")

    def test_contested_name_returns_pick_list_never_a_default(self):
        res = self.index.find_in_text("How is Brown doing")
        self.assertEqual(res.status, "ambiguous")
        self.assertIsNone(res.ticker)
        self.assertEqual(
            [c.ticker for c in res.candidates], ["BRO", "BF-B"],
        )

    def test_whole_name_beats_a_name_prefix_elsewhere_in_the_question(self):
        # "Tim" is only a prefix of "TIM S.A." but "Apple" is a whole name.
        index = CompanyIndex.from_sec_payload({
            "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
            "1": {"cik_str": 1826168, "ticker": "TIMB", "title": "TIM S.A."},
            "2": {"cik_str": 99, "ticker": "TIMX", "title": "Timken Widgets Corp"},
        })
        res = index.find_in_text("If Ternus succeeds Tim Cook as Apple CEO")
        self.assertEqual(res.ticker, "AAPL")

    def test_two_whole_names_resolve_to_the_more_prominent_issuer(self):
        index = CompanyIndex.from_sec_payload({
            "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
            "1": {"cik_str": 1826168, "ticker": "TIMB", "title": "TIM S.A."},
        })
        # "TIM S.A." is the whole name "tim" once the S.A. legal form is dropped.
        self.assertEqual(index.find_in_text("Tim results").ticker, "TIMB")
        self.assertEqual(index.find_in_text("If Tim Cook leaves Apple").ticker, "AAPL")

    def test_resolved_name_beats_ambiguous_word(self):
        self.assertResolves("Ask Brown about Rivian deliveries", "RIVN")


class TestLowercaseCuedNames(unittest.TestCase):
    """A lowercase one-word name counts only when the sentence marks it a company."""

    def setUp(self):
        self.index = sample_index()

    def _ticker(self, text):
        res = self.index.find_in_text(text)
        return res.ticker if res.status == "resolved" else None

    def test_cues_resolve_a_lowercase_name(self):
        cases = {
            "what does the company tesla do": "TSLA",
            "what does the comapny tesla do": "TSLA",   # a typo of "company"
            "what does snowflake do": "SNOW",
            "snowflake's revenue last year": "SNOW",
            "how does the firm rivian make trucks": "RIVN",
            # typed in a hurry: "doea", and a profile request with no "does"
            "what is this what doea snowflake do": "SNOW",
            "tell me about snowflake": "SNOW",
            "give me info on rivian": "RIVN",
            "who is snowflake": "SNOW",
            "is snowflake listed?": "SNOW",
            "is rivian a publicly traded company": "RIVN",
        }
        for text, ticker in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self._ticker(text), ticker)

    def test_no_cue_no_company(self):
        """The reason lowercase names were skipped still holds without a cue."""
        for text in ("tesla coils are interesting", "is meta analysis useful",
                     "what is the company revenue", "what does a cfo do",
                     "which company has the best margin",
                     "who is the cfo", "tell me about margins"):
            with self.subTest(text=text):
                self.assertIsNone(self._ticker(text))

    def test_the_stock_market_is_not_a_company(self):
        """"stock" cues a company ("the stock nvidia"), but "market" is finance
        vocabulary. A SPAC named "Market Technology Acquisition Corp" made every
        "how is the stock market doing" a cold start on that SPAC's filings."""
        index = CompanyIndex.from_sec_payload({
            "0": {"cik_str": 2133136, "ticker": "MTAK",
                  "title": "Market Technology Acquisition Corp"},
        })
        for text in ("Tell me about the stock market today",
                     "how is the stock market doing",
                     "what is the stock markets outlook"):
            with self.subTest(text=text):
                self.assertEqual(index.find_in_text(text).status, "not_found")

    def test_a_cued_name_shared_by_several_companies_is_not_guessed(self):
        """'brown' starts two issuers' names; a cue does not make it unique."""
        self.assertIsNone(self._ticker("what does brown do"))

    def test_a_brand_alias_is_one_company(self):
        self.assertEqual(self._ticker("what does meta do"), "META")

    def test_a_misspelt_cued_name_resolves_to_the_one_close_company(self):
        """"what does the palintir do" is a company question with a typo, not a
        glossary question. A cue plus one near-identical name is enough."""
        cases = {
            "what does the snowflaek do": "SNOW",
            "what does snowflak do": "SNOW",
            "what does rivain do": "RIVN",
            "what does the tesle do": "TSLA",
            "tell me about snowflke": "SNOW",
        }
        for text, ticker in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self._ticker(text), ticker)

    def test_palintir_is_palantir(self):
        index = CompanyIndex.from_sec_payload({
            "0": {"cik_str": 1321655, "ticker": "PLTR", "title": "Palantir Technologies Inc."},
        })
        for text in ("what does the palintir do", "what does palintir do", "tell me about palintir"):
            with self.subTest(text=text):
                res = index.find_in_text(text)
                self.assertEqual((res.status, res.ticker), ("resolved", "PLTR"))

    def test_a_typo_needs_a_cue_and_a_close_match(self):
        for text in ("snowflaek is a word", "what does a lender do",
                     "what does the manager do", "what does a trustee do",
                     "what does the xyzzyq do"):
            with self.subTest(text=text):
                self.assertIsNone(self._ticker(text))


class TestRefreshIndex(unittest.TestCase):
    """Daily download: atomic replace, never clobbers a good index."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "sec" / "company_tickers.json"
        self.payload = (FIXTURES / "company_tickers_sample.json").read_bytes()
        self.calls = 0

    def tearDown(self):
        self.tmp.cleanup()

    def fetch(self):
        self.calls += 1
        return self.payload

    def test_missing_index_is_downloaded_atomically(self):
        self.assertTrue(refresh_index(self.path, fetch=self.fetch))

        self.assertEqual(self.calls, 1)
        self.assertEqual(self.path.read_bytes(), self.payload)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_index_younger_than_a_day_is_not_refetched(self):
        refresh_index(self.path, fetch=self.fetch)
        self.assertFalse(refresh_index(self.path, fetch=self.fetch, now=time.time() + 3600))
        self.assertEqual(self.calls, 1)

    def test_index_older_than_a_day_is_refetched(self):
        refresh_index(self.path, fetch=self.fetch)
        self.assertTrue(refresh_index(self.path, fetch=self.fetch, now=time.time() + 86400 + 1))
        self.assertEqual(self.calls, 2)

    def test_failed_download_keeps_yesterdays_index(self):
        refresh_index(self.path, fetch=self.fetch)
        stale = time.time() + 2 * 86400

        def boom():
            raise OSError("network down")

        self.assertFalse(refresh_index(self.path, fetch=boom, now=stale))
        self.assertEqual(self.path.read_bytes(), self.payload)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_garbage_payload_never_replaces_a_good_index(self):
        refresh_index(self.path, fetch=self.fetch)
        stale = time.time() + 2 * 86400
        for bad in (b"<html>Rate limited</html>", b"{}", b'{"0": {"nope": 1}}'):
            with self.subTest(bad=bad):
                self.assertFalse(refresh_index(self.path, fetch=lambda: bad, now=stale))
                self.assertEqual(self.path.read_bytes(), self.payload)

    def test_resolver_refresh_fetches_only_when_stale_and_picks_up_new_file(self):
        seed = Path(self.tmp.name) / "seed.json"
        seed.write_bytes(self.payload)
        resolver = CompanyResolver(self.path, seed_path=seed, fetch_index=lambda: json.dumps(
            {"0": {"cik_str": 1, "ticker": "ONLY", "title": "Only Co"}}).encode())
        self.assertEqual(resolver.find_in_text("Apple revenue").ticker, "AAPL")  # seed

        resolver.refresh(background=False)
        self.assertEqual(resolver.index.lookup_ticker("ONLY").name, "Only Co")

        resolver._fetch_index = self.fetch
        resolver.refresh(background=False)  # fresh: no download
        self.assertEqual(self.calls, 0)

    def test_load_falls_back_to_seed_until_first_download(self):
        seed = Path(self.tmp.name) / "seed.json"
        seed.write_bytes(self.payload)

        before = load_index(self.path, seed_path=seed)
        self.assertEqual(before.lookup_ticker("AAPL").name, "Apple Inc.")

        refresh_index(self.path, fetch=lambda: json.dumps(
            {"0": {"cik_str": 1, "ticker": "ONLY", "title": "Only Co"}}).encode())
        after = load_index(self.path, seed_path=seed)
        self.assertIsNone(after.lookup_ticker("AAPL"))
        self.assertEqual(after.lookup_ticker("ONLY").name, "Only Co")


def atom(name: str) -> bytes:
    return (FIXTURES / f"edgar_company_{name}.atom").read_bytes()


class TestEdgarFeed(unittest.TestCase):
    def test_multi_match_lists_every_company(self):
        records = parse_edgar_company_feed(atom("multi"))

        self.assertEqual(len(records), 4)
        self.assertEqual(records[-1].name, "Anthropic, PBC")
        self.assertEqual(records[-1].cik, "0002130357")
        self.assertNotIn("Webmaster", [r.name for r in records])
        self.assertTrue(all(r.kind == "unlisted_filer" and r.ticker is None for r in records))

    def test_single_match_reads_the_conformed_name(self):
        records = parse_edgar_company_feed(atom("single"))

        self.assertEqual([(r.cik, r.name) for r in records], [("0002130357", "Anthropic, PBC")])

    def test_no_match_is_empty(self):
        self.assertEqual(parse_edgar_company_feed(atom("none")), [])

    def test_malformed_feed_raises(self):
        with self.assertRaises(ValueError):
            parse_edgar_company_feed(b"<html>Request Rate Threshold Exceeded")


class TestResolverFallback(unittest.TestCase):
    """Index first; then EDGAR (CIK, no ticker); else private_unlisted."""

    def make(self, edgar):
        self.edgar_calls = []

        def lookup(name):
            self.edgar_calls.append(name)
            return edgar(name)

        return CompanyResolver(index=sample_index(), edgar_fetch=lookup)

    def test_listed_company_never_touches_edgar(self):
        resolver = self.make(lambda name: atom("multi"))

        res = resolver.resolve("Tesla")

        self.assertEqual((res.status, res.ticker, res.kind), ("resolved", "TSLA", "listed"))
        self.assertEqual(self.edgar_calls, [])

    def test_exact_edgar_name_wins_over_lookalike_funds(self):
        resolver = self.make(lambda name: atom("multi"))

        res = resolver.resolve("Anthropic")

        self.assertEqual(res.status, "resolved")
        self.assertEqual(res.kind, "unlisted_filer")
        self.assertEqual(res.company.cik, "0002130357")
        self.assertIsNone(res.ticker)

    def test_several_edgar_names_without_an_exact_one_is_a_pick_list(self):
        resolver = self.make(lambda name: atom("multi"))

        res = resolver.resolve("Anthropic Fund")

        self.assertEqual(res.status, "ambiguous")
        self.assertEqual(len(res.candidates), 4)
        self.assertIsNone(res.ticker)

    def test_unknown_to_sec_is_private_unlisted(self):
        resolver = self.make(lambda name: atom("none"))

        res = resolver.resolve("Zzqx Robotics")

        self.assertEqual(res.status, "resolved")
        self.assertEqual(res.kind, "private_unlisted")
        self.assertEqual(res.company.name, "Zzqx Robotics")
        self.assertIsNone(res.company.cik)
        self.assertIsNone(res.ticker)

    def test_edgar_outage_is_not_evidence_of_a_private_company(self):
        def down(name):
            raise OSError("timeout")

        res = self.make(down).resolve("Zzqx Robotics")

        self.assertEqual(res.status, "not_found")
        self.assertIsNone(res.kind)

    def test_search_falls_back_to_edgar_then_private_unlisted(self):
        hits = self.make(lambda name: atom("single")).search("anthropic")
        self.assertEqual([(m.name, m.kind, m.match) for m in hits],
                         [("Anthropic, PBC", "unlisted_filer", "edgar")])

        hits = self.make(lambda name: atom("none")).search("Zzqx Robotics")
        self.assertEqual([(m.name, m.kind, m.cik) for m in hits],
                         [("Zzqx Robotics", "private_unlisted", None)])

    def test_search_with_index_hits_skips_edgar(self):
        resolver = self.make(lambda name: atom("multi"))

        self.assertEqual(resolver.search("tsla")[0].ticker, "TSLA")
        self.assertEqual(self.edgar_calls, [])


if __name__ == "__main__":
    unittest.main()


class TestLongerUnknownCompanyName(unittest.TestCase):
    """A real name inside a longer company name the index does not hold.

    "Quantum Banana Corp" is not Quantum Corp: the text names a company ending
    in a legal-form word, and that whole name matches nothing. Fox Corp plays
    Quantum's part in the fixture.
    """

    def setUp(self):
        self.index = sample_index()

    def test_unknown_longer_name_does_not_resolve_to_its_first_word(self):
        res = self.index.find_in_text("What are the main risk factors for Fox Banana Corp?")
        self.assertIsNone(res.company)

    def test_the_company_with_its_own_legal_form_still_resolves(self):
        self.assertEqual(self.index.find_in_text("What was Fox Corp revenue in 2025?").ticker, "FOXA")
        self.assertEqual(self.index.find_in_text("Is Apple Inc exposed to currency risk?").ticker, "AAPL")

    def test_longer_real_name_resolves_to_that_company(self):
        res = self.index.find_in_text("What does Fox Factory Holding Corp make?")
        self.assertEqual(res.company.name, "FOX FACTORY HOLDING CORP")

    def test_unknown_holdings_name_does_not_resolve_to_its_first_word(self):
        res = self.index.find_in_text("What are the risk factors of Apple Banana Holdings?")
        self.assertIsNone(res.company)


class TestPersonNamesAndFormPlurals(unittest.TestCase):
    """A person's name or a form type is not a company (ticket 16).

    "Which 8-K concerns Tim Cook?" named no company, yet "Tim" is an exact match
    for TIM S.A.; "8-Ks" tokenised to "8" + "Ks", which prefix-matches KS
    Bancorp. Both used to start a cold-start fetch for an unrelated issuer.
    """

    def setUp(self):
        self.index = CompanyIndex.from_sec_payload({
            "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
            "1": {"cik_str": 1826168, "ticker": "TIMB", "title": "TIM S.A."},
            "2": {"cik_str": 1000, "ticker": "KSBI", "title": "KS BANCORP INC"},
            "3": {"cik_str": 2000, "ticker": "JKHY", "title": "Jack Henry & Associates, Inc."},
            "4": {"cik_str": 3000, "ticker": "TSLA", "title": "Tesla, Inc."},
        })

    def test_a_given_name_and_surname_is_not_the_company_of_the_same_first_name(self):
        for q in ("Which 8-K filing concerns the transition of Tim Cook?", "What did Tim Cook say?",
                  "Tim Cook's retirement plans"):
            self.assertEqual(self.index.find_in_text(q).status, "not_found", q)

    def test_the_real_company_in_the_same_question_still_wins(self):
        self.assertEqual(self.index.find_in_text("What did Tim Cook say about Apple's revenue?").ticker, "AAPL")
        self.assertEqual(self.index.find_in_text("If Tim Cook leaves Apple").ticker, "AAPL")

    def test_the_company_itself_still_resolves(self):
        self.assertEqual(self.index.find_in_text("Tim results").ticker, "TIMB")      # lowercase: not a surname
        self.assertEqual(self.index.find_in_text("What is TIM S.A. revenue?").ticker, "TIMB")
        self.assertEqual(self.index.find_in_text("What is Jack Henry's revenue?").ticker, "JKHY")  # two-token name

    def test_only_given_names_are_treated_as_people(self):
        # "Apple Watch" and "Tesla Motors" are a company followed by a product or a noun.
        self.assertEqual(self.index.find_in_text("How is Apple Watch selling?").ticker, "AAPL")
        self.assertEqual(self.index.find_in_text("How is Tesla Energy doing?").ticker, "TSLA")

    def test_a_plural_form_type_is_not_a_company(self):
        for q in ("How many 8-Ks did Zorblax file?", "How many 10-Qs are in the corpus?", "List the 8-ks"):
            self.assertEqual(self.index.find_in_text(q).status, "not_found", q)
        self.assertEqual(self.index.find_in_text("How many 8-Ks did Apple file?").ticker, "AAPL")
        # A company really called KS Bancorp still resolves.
        self.assertEqual(self.index.find_in_text("What is KS Bancorp's revenue?").ticker, "KSBI")


class TestUniversalLookup(unittest.TestCase):
    """Ticker, normalised name and 10-digit CIK all reach the same company."""

    def setUp(self):
        self.index = sample_index()

    def test_ticker_lookup_ignores_case_cashtag_and_share_class_dot(self):
        for typed in ("AAPL", "aapl", "$AAPL", " aapl "):
            self.assertEqual(self.index.lookup_ticker(typed).name, "Apple Inc.", typed)
        self.assertEqual(self.index.lookup_ticker("BRK.B").cik, "0001067983")
        self.assertIsNone(self.index.lookup_ticker("NOPE"))

    def test_name_matching_ignores_legal_form_case_and_punctuation(self):
        for typed in ("Rivian Automotive", "RIVIAN AUTOMOTIVE, INC. / DE", "rivian automotive inc"):
            res = self.index.resolve_name(typed)
            self.assertEqual((res.status, res.ticker), ("resolved", "RIVN"), typed)
        self.assertEqual(self.index.resolve_name("Amazon.com").ticker, "AMZN")
        self.assertEqual(self.index.resolve_name("JPMorgan Chase & Co.").ticker, "JPM")

    def test_cik_is_zero_padded_to_ten_digits_at_every_width(self):
        # SEC stores CIKs as bare integers: 7 digits here, 6 for Microsoft.
        self.assertEqual(self.index.lookup_ticker("TSLA").cik, "0001318605")
        self.assertEqual(self.index.lookup_ticker("MSFT").cik, "0000789019")
        for record in self.index.records:
            self.assertRegex(record.cik, r"^\d{10}$")

    def test_cik_lookup_accepts_int_padded_and_unpadded_forms(self):
        for typed in (789019, "789019", "0000789019", " 789019 "):
            self.assertEqual(self.index.lookup_cik(typed).ticker, "MSFT", typed)
        self.assertIsNone(self.index.lookup_cik("not a cik"))
        self.assertIsNone(self.index.lookup_cik("999999999"))

    def test_share_classes_are_one_company_with_one_cik(self):
        googl, goog = self.index.lookup_ticker("GOOGL"), self.index.lookup_ticker("GOOG")
        self.assertIs(googl, goog)
        self.assertEqual(googl.tickers, ("GOOGL", "GOOG"))


class TestOfflineCacheFallback(unittest.TestCase):
    """No network: yesterday's cache, then the shipped seed, never a crash."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.payload = (FIXTURES / "company_tickers_sample.json").read_bytes()

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def offline():
        raise OSError("network unreachable")

    def test_corrupt_cache_falls_back_to_seed(self):
        cache, seed = self.dir / "cache.json", self.dir / "seed.json"
        cache.write_text("<html>rate limited</html>")
        seed.write_bytes(self.payload)
        self.assertEqual(load_index(cache, seed_path=seed).lookup_ticker("AAPL").cik, "0000320193")

    def test_stale_cache_is_still_served_when_the_refresh_fails(self):
        cache = self.dir / "cache.json"
        cache.write_bytes(self.payload)
        old = time.time() - 3 * 86400
        os.utime(cache, (old, old))
        resolver = CompanyResolver(cache, seed_path=None, fetch_index=self.offline)
        resolver.refresh(background=False)
        self.assertEqual(resolver.index.lookup_ticker("MSFT").cik, "0000789019")
        self.assertEqual(cache.read_bytes(), self.payload)

    def test_cold_offline_start_resolves_from_the_shipped_seed(self):
        resolver = CompanyResolver(self.dir / "never-downloaded.json", fetch_index=self.offline)
        resolver.refresh(background=False)
        self.assertGreater(len(resolver.index), 5000)  # the real SEC snapshot
        self.assertEqual(resolver.index.lookup_ticker("AAPL").cik, "0000320193")

    def test_nothing_readable_gives_an_empty_index_not_an_exception(self):
        index = load_index(self.dir / "absent.json", seed_path=None)
        self.assertEqual(len(index), 0)
        self.assertIsNone(index.lookup_ticker("AAPL"))


def _seed_index() -> CompanyIndex:
    """The snapshot of SEC's list shipped with the package."""
    return load_index(FIXTURES / "no-such-index.json", seed_path=SEED_PATH)


@pytest.mark.parametrize("question", [
    "is it good time to invest in apple",
    "should i buy apple stock",
    "are apple shares expensive",
])
def test_an_investment_phrase_names_a_lowercase_company(question):
    assert _seed_index().find_in_text(question).ticker == "AAPL"


@pytest.mark.parametrize("question", [
    "is it a good time to invest in gold",
    "how much common stock is outstanding",
    "should i buy penny stock",
    "should i invest in bonds",
])
def test_an_investment_phrase_about_no_company_names_none(question):
    assert _seed_index().find_in_text(question).ticker is None


@pytest.mark.parametrize("question", [
    "who are the investors in apple",
    "investors in apple",
    "who are the shareholders of apple",
])
def test_a_role_noun_is_not_a_company_name(question):
    """"investors" is the first word of Investors Title Co; the question is about Apple."""
    assert _seed_index().find_in_text(question).ticker == "AAPL"


def test_a_role_noun_alone_names_no_company():
    assert _seed_index().find_in_text("who are the investors").ticker is None
