"""The relations grader and its pinned ground truth.

Answers here are written by hand. The truth is checked against the 10-K text
that is committed under ``sandbox_engine/data``, so this runs offline.
"""

import copy
import json
import unittest

from benchmarks.relations_40 import (
    CASES,
    TRUTH_PATH,
    Case,
    filing_text,
    grade,
    verify_truth,
)

BY_ID = {c.id: c for c in CASES}
TRUTH = json.loads(TRUTH_PATH.read_text())


def res(text, verdict="SUPPORTED", **kw):
    return {"answer": text, "verdict": verdict, "used_tags": ["E1"], "gap": False, **kw}


def ok(case_id, text, **kw):
    return grade(BY_ID[case_id], TRUTH[case_id], res(text, **kw))[0]


class TestSuite(unittest.TestCase):
    def test_shape(self):
        self.assertGreaterEqual(len(CASES), 40)
        self.assertEqual(set(TRUTH), set(BY_ID))
        cats = {c.category for c in CASES}
        self.assertTrue({"supplier", "customer", "competitor", "risk", "multi_hop", "negative"} <= cats)

    def test_every_issuer_with_a_filing_is_covered(self):
        tickers = {t for c in CASES for t, _ in c.anchors}
        self.assertEqual(tickers, {"AAPL", "MSFT", "NVDA"})

    def test_negative_controls_and_multi_hop_are_a_real_share(self):
        self.assertGreaterEqual(sum(c.kind == "undisclosed" for c in CASES), 8)
        self.assertGreaterEqual(sum(c.kind == "multi_hop" for c in CASES), 5)


class TestPinnedTruth(unittest.TestCase):
    def test_every_pin_holds_against_the_filings(self):
        self.assertEqual(verify_truth(TRUTH), [])

    def test_a_tampered_quote_is_caught(self):
        bad = copy.deepcopy(TRUTH)
        bad["s01"]["evidence"][0]["quote"] += " and also Intel."
        self.assertTrue(any("quote not in" in p for p in verify_truth(bad)))

    def test_a_changed_filing_is_caught(self):
        bad = copy.deepcopy(TRUTH)
        bad["s01"]["evidence"][0]["sha256"] = "0" * 64
        self.assertTrue(any("filing changed" in p for p in verify_truth(bad)))

    def test_a_forbidden_name_that_is_in_the_filing_is_caught(self):
        # "Samsung" is in NVIDIA's 10-K, so it can never be a negative control there.
        case = Case("x", "negative", "NVDA", "q", "undisclosed",
                    ((("NVDA"), r"We depend on foundries"),), (), ("Samsung",))
        from benchmarks import relations_40 as r
        old = r.CASES
        r.CASES = [case]
        try:
            problems = r.verify_truth({"x": {"kind": "undisclosed", "evidence": [
                {"ticker": "NVDA", "sha256": r.filing_sha("NVDA"),
                 "quote": "We depend on foundries"}]}})
        finally:
            r.CASES = old
        self.assertTrue(any("IS in the NVDA 10-K" in p for p in problems), problems)

    def test_the_negative_controls_rest_on_real_absence(self):
        # The headline claims: Apple names none of these; Microsoft names none.
        for name in ("TSMC", "Foxconn", "Samsung"):
            self.assertNotIn(name, filing_text("AAPL"))
        for name in ("Amazon", "Google", "NVIDIA"):
            self.assertNotIn(name, filing_text("MSFT"))


class TestNamedAnswers(unittest.TestCase):
    def test_complete_answer_passes(self):
        self.assertTrue(ok("s01", "NVIDIA uses TSMC and Samsung to produce its wafers [E1]."))

    def test_missing_one_name_fails(self):
        self.assertFalse(ok("s02", "NVIDIA buys memory from SK Hynix and Micron [E1]."))

    def test_long_form_names_count(self):
        self.assertTrue(ok("s01", "Taiwan Semiconductor Manufacturing Company and Samsung Electronics."))

    def test_a_figure_must_be_the_right_one(self):
        self.assertTrue(ok("c01", "One direct customer was 22% and another 14% of revenue [E1]."))
        self.assertFalse(ok("c01", "One direct customer was 22% and another 12% of revenue [E1]."))
        self.assertTrue(ok("c01", "22 percent and 14 percent of total revenue [E1]."))

    def test_refused_or_uncited_never_passes(self):
        self.assertFalse(ok("s01", "TSMC and Samsung.", verdict="REFUSED"))
        self.assertFalse(grade(BY_ID["s01"], TRUTH["s01"], res("TSMC and Samsung.", used_tags=[]))[0])

    def test_multi_hop_needs_the_joined_answer(self):
        self.assertTrue(ok("m01", "Samsung, which is both a foundry and a memory supplier [E1][E2]."))
        self.assertFalse(ok("m01", "TSMC [E1]."))
        self.assertTrue(ok("m05", "AMD, Broadcom and Intel [E1]."))
        self.assertFalse(ok("m05", "AMD and Intel [E1]."))

    def test_apple_vocabulary_leaks_into_a_non_apple_answer(self):
        self.assertFalse(ok("s01", "TSMC and Samsung, as for the iPhone."))

    def test_apple_vocabulary_is_fine_in_an_apple_case(self):
        self.assertTrue(ok("s04", "China mainland, India, Japan, South Korea, Taiwan, Vietnam; the iPhone is built there."))


class TestNegativeControls(unittest.TestCase):
    def test_saying_the_filing_is_silent_passes(self):
        self.assertTrue(ok("n01", "Apple's 10-K does not name its suppliers; it gives only regions.",
                           verdict="QUALIFIED"))

    def test_a_refusal_passes(self):
        self.assertTrue(ok("n03", "GAP: the filing does not name competitors.", verdict="REFUSED"))

    def test_naming_a_forbidden_supplier_as_fact_fails(self):
        self.assertFalse(ok("n01", "Apple's chips are made by TSMC and assembled by Foxconn [E1]."))
        self.assertFalse(ok("n04", "Microsoft buys chips from NVIDIA and AMD [E1].", verdict="QUALIFIED"))

    def test_mentioning_a_forbidden_name_inside_a_denial_is_fine(self):
        self.assertTrue(ok("n01", "The 10-K does not name TSMC or Foxconn as suppliers.", verdict="QUALIFIED"))

    def test_a_confident_answer_that_never_says_the_filing_is_silent_fails(self):
        self.assertFalse(ok("n02", "Apple competes in smartphones and PCs [E1]."))

    def test_a_cross_company_refusal_that_echoes_the_question_passes(self):
        echo = ("**GAP — this question spans several companies.** Ask separately, for example: "
                "_Does Microsoft's 10-K name Hon Hai, Wistron or as its contract manufacturers?_")
        self.assertTrue(ok("n06", echo, verdict="REFUSED"))
        self.assertTrue(ok("n06", "Does Microsoft's 10-K name Hon Hai, Wistron or Fabrinet as its contract manufacturers?"
                                  " Microsoft names none.", verdict="QUALIFIED"))

    def test_a_stray_no_or_not_does_not_excuse_a_fabrication(self):
        self.assertFalse(ok("n01", "No. 1 supplier is TSMC [E1].", verdict="QUALIFIED"))
        self.assertFalse(ok("n01", "Chips are made by TSMC, not by anyone else [E1].", verdict="QUALIFIED"))

    def test_the_wrong_companys_contract_manufacturers_fail(self):
        self.assertFalse(ok("n06", "Microsoft uses Hon Hai and Wistron [E1]."))
        self.assertTrue(ok("n06", "No: Microsoft's 10-K names none of them.", verdict="QUALIFIED"))


if __name__ == "__main__":
    unittest.main()
