"""The query planner: issuers by CIK, canonical metrics, fiscal periods, one of four intents."""

from __future__ import annotations

import unittest

from sandbox_engine.query_plan import Issuer, Period, PlanError, QueryIntent, QueryPlan, plan_query

AAPL, MSFT = "0000320193", "0000789019"


class Planner(unittest.TestCase):
    def test_a_lookup_names_one_issuer_by_ticker_and_cik_and_one_metric_and_year(self) -> None:
        plan = plan_query("What was Apple's revenue in FY2024?")
        self.assertEqual(plan.intent, QueryIntent.LOOKUP)
        self.assertEqual([(i.ticker, i.cik) for i in plan.issuers], [("AAPL", AAPL)])
        self.assertEqual(plan.metrics, ("revenue",))
        self.assertEqual(plan.periods, (Period(2024, "FY"),))

    def test_two_issuers_make_a_comparison_each_keeping_its_own_cik(self) -> None:
        plan = plan_query("Compare Apple and Microsoft net income")
        self.assertEqual(plan.intent, QueryIntent.COMPARISON)
        self.assertEqual({(i.ticker, i.cik) for i in plan.issuers}, {("AAPL", AAPL), ("MSFT", MSFT)})
        self.assertEqual(plan.metrics, ("net_income",))

    def test_two_periods_of_one_issuer_are_a_comparison(self) -> None:
        plan = plan_query("How did $AAPL revenue in 2024 compare with 2023?")
        self.assertEqual(plan.intent, QueryIntent.COMPARISON)
        self.assertEqual([p.fiscal_year for p in plan.periods], [2024, 2023])

    def test_why_is_causal(self) -> None:
        plan = plan_query("Why did Apple's gross margin fall in Q3 2025?")
        self.assertEqual(plan.intent, QueryIntent.CAUSAL)
        self.assertEqual(plan.metrics, ("gross_margin",))   # not also "gross_profit"
        self.assertEqual(plan.periods, (Period(2025, "Q3"),))

    def test_no_issuer_is_a_screen_over_the_graph(self) -> None:
        plan = plan_query("Which companies had the highest revenue in 2024?")
        self.assertEqual(plan.intent, QueryIntent.SCREENING)
        self.assertEqual(plan.issuers, ())

    def test_a_pin_is_the_only_issuer_whatever_else_the_question_names(self) -> None:
        plan = plan_query("How does its revenue compare to Microsoft's?", pinned_ticker="AAPL")
        self.assertEqual([i.ticker for i in plan.issuers], ["AAPL"])

    def test_the_period_is_a_label_on_the_issuers_calendar_never_a_date(self) -> None:
        self.assertEqual(plan_query("Apple fiscal 2025 revenue").periods, (Period(2025, "FY"),))

    def test_a_price_question_wants_a_quote(self) -> None:
        self.assertTrue(plan_query("What is Apple's stock price?").wants_quote)
        self.assertFalse(plan_query("What was Apple's revenue?").wants_quote)


class Schema(unittest.TestCase):
    def good(self, **over):
        base = dict(question="q", intent="lookup", issuers=[{"ticker": "aapl", "cik": "320193"}],
                    metrics=["revenue"], periods=[{"fiscal_year": 2025, "fiscal_period": "FY"}])
        return {**base, **over}

    def test_a_valid_plan_round_trips_and_canonicalises_the_cik(self) -> None:
        plan = QueryPlan.from_dict(self.good())
        self.assertEqual(plan.issuers[0], Issuer("AAPL", AAPL))

    def test_an_unknown_metric_is_refused(self) -> None:
        with self.assertRaises(PlanError):
            QueryPlan.from_dict(self.good(metrics=["vibes"]))

    def test_an_unknown_intent_is_refused(self) -> None:
        with self.assertRaises(PlanError):
            QueryPlan.from_dict(self.good(intent="forecast"))

    def test_an_issuer_without_a_real_cik_is_refused(self) -> None:
        for cik in ("", "abc", "0", "12345678901"):
            with self.assertRaises(PlanError, msg=cik):
                QueryPlan.from_dict(self.good(issuers=[{"ticker": "AAPL", "cik": cik}]))

    def test_a_bad_fiscal_period_is_refused(self) -> None:
        with self.assertRaises(PlanError):
            QueryPlan.from_dict(self.good(periods=[{"fiscal_year": 2025, "fiscal_period": "H1"}]))

    def test_an_unknown_field_is_refused(self) -> None:
        with self.assertRaises(PlanError):
            QueryPlan.from_dict(self.good(sql="DROP"))

    def test_one_issuer_cannot_be_listed_twice(self) -> None:
        with self.assertRaises(PlanError):
            QueryPlan.from_dict(self.good(issuers=[{"ticker": "AAPL", "cik": "320193"},
                                                   {"ticker": "AAPL", "cik": "320193"}]))


if __name__ == "__main__":
    unittest.main()
