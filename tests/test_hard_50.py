"""The hard-50 grader: what counts as a right answer, a refusal, or a leak.

Answers here are written by hand; expected values are literals, not recomputed.
"""

import json
import unittest

from benchmarks.hard_50 import CASES, TRUTH_PATH, Case, grade, numbers


def case(kind, ticker="AMZN", anti_apple=True):
    return Case("t", "t", ticker, "q", kind, anti_apple=anti_apple)


def res(text, verdict="SUPPORTED", **kw):
    return {"answer": text, "verdict": verdict, "used_tags": ["E1"], "gap": False, **kw}


class TestSuite(unittest.TestCase):
    def test_fifty_distinct_cases_each_with_a_pinned_truth(self):
        truth = json.loads(TRUTH_PATH.read_text())
        self.assertEqual(len(CASES), 50)
        self.assertEqual(set(truth), {c.id for c in CASES})
        for c in CASES:
            if c.kind in ("value", "growth", "margin", "ratio", "fcf"):
                self.assertIn("expected", truth[c.id], c.id)

    def test_it_is_hard_not_just_big(self):
        kinds = {c.kind for c in CASES}
        self.assertTrue({"growth", "margin", "fcf", "refuse", "no_leak", "year_end"} <= kinds)
        outside_graph = [c for c in CASES if c.ticker and c.ticker not in ("AAPL", "MSFT", "NVDA")]
        self.assertGreaterEqual(len(outside_graph), 25)


class TestNumbers(unittest.TestCase):
    def test_units(self):
        self.assertEqual(numbers("$716.9 billion, up 31.1%, a 1.03x ratio"),
                         [(716.9, "billion"), (31.1, "%"), (1.03, "x")])


class TestFigures(unittest.TestCase):
    EXP = {"expected": 716_924_000_000.0}

    def test_value_in_billions_or_millions_or_exact(self):
        for text in ("Revenue was $716.9 billion.", "It reported 716,924 million.",
                     "It reported $716,924,000,000."):
            with self.subTest(text=text):
                self.assertTrue(grade(case("value"), self.EXP, res(text))[0])

    def test_rounding_to_the_digits_shown_is_correct(self):
        # 9,226,000,000 shown as "$9.2 billion"; 3,377,000,000 as "$3.4 billion"
        self.assertTrue(grade(case("value"), {"expected": 9_226_000_000.0}, res("$9.2 billion"))[0])
        self.assertTrue(grade(case("value"), {"expected": 3_377_000_000.0}, res("$3.4 billion"))[0])
        # 17,450,000,000 sits exactly on a rounding boundary: either neighbour is right.
        for shown in ("$17.4 billion", "$17.5 billion"):
            self.assertTrue(grade(case("value"), {"expected": 17_450_000_000.0}, res(shown))[0], shown)
        self.assertFalse(grade(case("value"), {"expected": 17_450_000_000.0}, res("$17.6 billion"))[0])

    def test_but_the_wrong_digit_still_fails(self):
        self.assertFalse(grade(case("value"), {"expected": 9_226_000_000.0}, res("$9.4 billion"))[0])
        self.assertFalse(grade(case("value"), {"expected": 3_377_000_000.0}, res("$3.5 billion"))[0])

    def test_a_wrong_value_fails(self):
        self.assertFalse(grade(case("value"), self.EXP, res("Revenue was $638.0 billion."))[0])

    def test_growth_compares_percentages(self):
        exp = {"expected": 31.093}
        self.assertTrue(grade(case("growth"), exp, res("Net income grew 31.1% [E1][E2]."))[0])
        self.assertFalse(grade(case("growth"), exp, res("Net income grew 13.9% [E1]."))[0])

    def test_margin_and_ratio(self):
        self.assertTrue(grade(case("margin"), {"expected": 0.4562}, res("Operating margin was 45.6%."))[0])
        self.assertTrue(grade(case("ratio"), {"expected": 1.0296}, res("Current ratio was 1.03x."))[0])
        self.assertFalse(grade(case("margin"), {"expected": 0.4562}, res("Operating margin was 44.0%."))[0])

    def test_a_refused_or_uncited_answer_never_passes_a_figure_case(self):
        self.assertFalse(grade(case("value"), self.EXP, res("$716.9 billion", verdict="REFUSED"))[0])
        self.assertFalse(grade(case("value"), self.EXP, res("$716.9 billion", used_tags=[]))[0])


class TestRefusals(unittest.TestCase):
    def test_a_refusal_passes_and_an_assertion_fails(self):
        self.assertTrue(grade(case("refuse"), {}, res("GAP — not reported.", verdict="REFUSED"))[0])
        self.assertFalse(grade(case("refuse"), {}, res("Revenue was $1,000 billion.", verdict="SUPPORTED"))[0])


class TestMarketData(unittest.TestCase):
    def test_external_or_refused_passes_supported_fails(self):
        self.assertTrue(grade(case("market"), {}, res("$351 per Yahoo", verdict="QUALIFIED"))[0])
        self.assertTrue(grade(case("market"), {}, res("GAP", verdict="REFUSED"))[0])
        self.assertFalse(grade(case("market"), {}, res("$351", verdict="SUPPORTED"))[0])


class TestIsolation(unittest.TestCase):
    def test_apple_words_in_a_non_apple_answer_are_a_leak(self):
        self.assertFalse(grade(case("value"), {"expected": 1.0}, res("$1 from iPhone sales"))[0])
        self.assertTrue(grade(case("value", "AAPL", anti_apple=False), {"expected": 1.0},
                              res("$1 from iPhone sales"))[0])

    def test_misattribution_fails_any_case(self):
        self.assertFalse(grade(case("no_leak"), {}, res("x", misattributed=["MSFT"]))[0])
        self.assertTrue(grade(case("no_leak"), {}, res("Microsoft was higher.", violations=[]))[0])
        two = Case("t", "t", "", "q", "no_leak", mentions=("Microsoft", "Alphabet"))
        self.assertFalse(grade(two, {}, res("Microsoft's revenue was $331 billion."))[0])   # half the question
        self.assertTrue(grade(two, {}, res("This spans Microsoft and Alphabet; ask each.", verdict="REFUSED"))[0])
        self.assertFalse(grade(case("no_leak"), {}, res("x", violations=["ungrounded"]))[0])


class TestText(unittest.TestCase):
    def test_exchange_and_year_end(self):
        self.assertTrue(grade(case("exchange", "SNOW"), {"expected_text": "NYSE"},
                              res("Listed on NYSE under SNOW."))[0])
        self.assertFalse(grade(case("year_end", "WMT"), {"expected_text": "January"},
                               res("Walmart's fiscal year ends in June."))[0])


if __name__ == "__main__":
    unittest.main()
