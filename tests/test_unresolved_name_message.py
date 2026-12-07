"""A named company SEC cannot place is refused by name, not with a generic prompt."""

import json
import unittest
from pathlib import Path

from sandbox_engine import answering
from sandbox_engine.company_resolver import CompanyIndex, CompanyResolver, set_default_resolver
from sandbox_engine.router import EntityRoute, RoutingResult

_FIXTURE = Path(__file__).parent / "fixtures" / "company_tickers_sample.json"


def _routing():
    return RoutingResult(route=EntityRoute.AMBIGUOUS, ticker=None, entity_name=None,
                         reason="No clear entity identified in query",
                         fiscal_year=None, fiscal_quarter=None, form_type=None)


def _use_resolver(edgar):
    index = CompanyIndex.from_sec_payload(json.loads(_FIXTURE.read_text()))
    set_default_resolver(CompanyResolver(index=index, edgar_fetch=edgar))


def tearDownModule():
    set_default_resolver(None)


class TestUnresolvedNameMessage(unittest.TestCase):
    def test_a_name_edgar_could_not_settle_is_named_in_the_refusal(self):
        def down(name):
            raise TimeoutError("EDGAR slow")
        _use_resolver(down)
        res = answering.unresolved_response("What were Zorblax Quantum Holdings' total revenues in fiscal 2024?",
                                            _routing())
        self.assertEqual(res["status"], "ambiguous")
        self.assertIn("Zorblax Quantum Holdings", res["message"])
        self.assertIn("could not match", res["message"])
        self.assertIn("Please specify a valid company name or stock ticker", res["message"])
        self.assertFalse(res["grounded"])

    def test_a_question_naming_no_company_keeps_the_plain_prompt(self):
        _use_resolver(lambda n: (_ for _ in ()).throw(AssertionError("no EDGAR")))
        res = answering.unresolved_response("what is the weather?", _routing())
        self.assertEqual(res["message"],
                         "Please specify a valid company name or stock ticker (e.g. $JPM, $AAPL) to analyze.")


if __name__ == "__main__":
    unittest.main()
