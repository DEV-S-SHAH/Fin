"""A question that names several companies is never answered for just one of them."""

import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from sandbox_engine import answering
from sandbox_engine.company_resolver import CompanyIndex, CompanyResolver, set_default_resolver
from sandbox_engine.router import named_companies

_FIXTURE = Path(__file__).parent / "fixtures" / "company_tickers_sample.json"


def setUpModule():
    index = CompanyIndex.from_sec_payload(json.loads(_FIXTURE.read_text()))
    set_default_resolver(CompanyResolver(index=index, edgar_fetch=lambda n: (_ for _ in ()).throw(
        AssertionError("no EDGAR"))))


def tearDownModule():
    set_default_resolver(None)


class TestNamedCompanies(unittest.TestCase):
    def tickers(self, q):
        return sorted(r.ticker for r in named_companies(q))

    def test_several(self):
        self.assertEqual(self.tickers("Which had higher revenue, Microsoft or Tesla?"), ["MSFT", "TSLA"])
        self.assertEqual(self.tickers("Compare Tesla's net income with Microsoft's"), ["MSFT", "TSLA"])
        self.assertEqual(self.tickers("Did $TSLA grow faster than $MSFT?"), ["MSFT", "TSLA"])

    def test_one(self):
        for q in ("What was Microsoft's revenue in fiscal 2024?", "What does Tesla do?", "what is the weather?"):
            with self.subTest(q=q):
                self.assertLessEqual(len(named_companies(q)), 1)


class TestRefusal(unittest.TestCase):
    def test_both_names_and_why(self):
        kg = MagicMock()
        kg.has_company.return_value = False
        del kg.execute
        res = answering.ask_rag(kg, "Which had higher revenue, Microsoft or Tesla?")
        self.assertEqual(res["verdict"], "REFUSED")
        self.assertEqual(res["status"], "multi_company")
        self.assertIn("Microsoft", res["text"])
        self.assertIn("Tesla", res["text"])
        self.assertIn("one company at a time", res["text"])
        self.assertEqual(res["used_tags"], [])


if __name__ == "__main__":
    unittest.main()
