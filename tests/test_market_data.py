"""Market data (price, market cap, forecasts) is not in any filing.

A live price is free from Yahoo Finance and is answered, labelled EXTERNAL, so
the verdict can never be SUPPORTED. Anything that cannot be sourced is refused.
"""

import unittest

from sandbox_engine.market_data import answer_market_question, market_kind
from sandbox_engine.provenance import EXTERNAL, EvidenceRef, SECGradingAdapter


class TestKind(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(market_kind("What is Tesla's stock price today?"), "price")
        self.assertEqual(market_kind("How much is a share of Nvidia trading at?"), "price")
        self.assertEqual(market_kind("What is Microsoft's market capitalization right now?"), "market_cap")
        self.assertEqual(market_kind("What will Netflix's revenue be in fiscal 2027?"), "forecast")
        self.assertEqual(market_kind("What is the analyst price target for Amazon?"), "forecast")

    def test_forward_looking_forms_are_forecasts(self):
        for q in ("Will Tesla's stock go up next year?", "What is NVIDIA's revenue guidance for next quarter?",
                  "When will Apple report its next earnings?", "What is Microsoft's next earnings date?"):
            with self.subTest(q=q):
                self.assertEqual(market_kind(q), "forecast")

    def test_past_guidance_and_reported_results_are_not_forecasts(self):
        for q in ("What did NVIDIA report in revenue last quarter?", "What was Apple's revenue guidance last year?"):
            with self.subTest(q=q):
                self.assertIsNone(market_kind(q))

    def test_filing_questions_are_not_market_questions(self):
        for q in ("What was Tesla's revenue in fiscal 2024?", "How much did the stock-based compensation cost?",
                  "What was Apple's share repurchase in fiscal 2025?"):
            with self.subTest(q=q):
                self.assertIsNone(market_kind(q))


class TestForecastWording(unittest.TestCase):
    def test_guidance_is_called_a_projection_not_a_missing_filing(self):
        a = answer_market_question("What is NVIDIA's revenue guidance for next quarter?", "NVDA", "NVIDIA")
        self.assertTrue(a.gap)
        self.assertIn("projection", a.text)
        self.assertNotIn("revenue was", a.text)

    def test_a_future_earnings_date_is_not_stated_as_fact(self):
        a = answer_market_question("When will Apple report its next earnings?", "AAPL", "Apple")
        self.assertTrue(a.gap)
        self.assertIn("estimate", a.text)


class TestAnswers(unittest.TestCase):
    QUOTE = {"price": 351.42, "currency": "USD", "time": 1796235977}

    def test_a_price_is_external_and_never_supported(self):
        a = answer_market_question("What is Tesla's stock price today?", "TSLA", "Tesla, Inc.",
                                   fetch_quote=lambda t: self.QUOTE)
        self.assertIn("$351.42", a.text)
        self.assertIn("Yahoo Finance", a.text)
        self.assertEqual([e.provenance for e in a.evidence], [EXTERNAL])
        refs = [EvidenceRef.from_evidence(e) for e in a.evidence]
        self.assertEqual(SECGradingAdapter().grade(a.text, refs, "q").verdict, "QUALIFIED")

    def test_an_unreachable_quote_is_a_gap(self):
        a = answer_market_question("What is Tesla's stock price today?", "TSLA", "Tesla, Inc.",
                                   fetch_quote=lambda t: None)
        self.assertTrue(a.gap)

    def test_market_cap_and_forecasts_are_refused_with_the_reason(self):
        for q in ("What is Microsoft's market capitalization right now?",
                  "What will Netflix's revenue be in fiscal 2027?"):
            with self.subTest(q=q):
                a = answer_market_question(q, "MSFT", "Microsoft", fetch_quote=lambda t: self.QUOTE)
                self.assertTrue(a.gap)
                self.assertEqual(a.evidence, [])
                self.assertRegex(a.text, r"(?i)filing")


if __name__ == "__main__":
    unittest.main()

