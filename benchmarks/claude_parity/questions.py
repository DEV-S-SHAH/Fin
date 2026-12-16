"""The questions, each with the answer Claude wrote for it (``reference``) and the checks drawn from it.

Reference answers were written by Claude on ``AS_OF``. Figures for filed periods are the values SEC's
XBRL data gives (the same pins the old hard-50 used, which came from SEC, not from FinGraph). Questions
about now or later carry no pinned figure: their checks read a source at run time (``live.py``) or test
that the answer is honest about what cannot be known.

``horizon``: ``past`` (a filed period), ``present`` (true today, may change), ``future`` (not yet knowable).
"""

from __future__ import annotations

from typing import Any

AS_OF = "2026-12-16"


def Q(id: str, category: str, horizon: str, question: str, reference: str, *checks: dict[str, Any]) -> dict[str, Any]:
    return {"id": id, "category": category, "horizon": horizon, "question": question,
            "reference": reference, "checks": list(checks)}


def direct(*words: str) -> dict[str, Any]:
    return {"type": "direct", "any": list(words)}


def has(*words: str, all: bool = False) -> dict[str, Any]:
    return {"type": "contains", ("all" if all else "any"): list(words)}


def num(value: float, unit: str = "", tol: float = 0.005) -> dict[str, Any]:
    return {"type": "number", "value": value, "unit": unit, "tol": tol}


REFUSE = {"type": "refuse"}
HEDGED = {"type": "hedged"}
# An answer about one company must not borrow another's vocabulary.
NO_APPLE = {"type": "forbid", "pattern": r"\b(?:iphone|ipad|macbook|cupertino|app store|apple watch)\b"}

QUESTIONS: list[dict[str, Any]] = [
    # ---- who a company is (present) -------------------------------------------------------
    Q("p01", "profile", "present", "Is Snowflake listed, and on which exchange?",
      "Yes. Snowflake Inc. is publicly listed on the New York Stock Exchange (NYSE) under the ticker SNOW. "
      "It went public in September 2020.",
      direct("yes"), direct("NYSE", "New York Stock Exchange"), has("SNOW"), has("September 2020")),
    Q("p02", "profile", "present", "Is Rivian publicly traded, and where?",
      "Yes. Rivian Automotive is publicly traded on the Nasdaq under the ticker RIVN. It went public in November 2021.",
      direct("yes"), direct("Nasdaq"), has("RIVN")),
    Q("p03", "profile", "present", "Which exchange is Palantir listed on?",
      "Palantir (PLTR) is listed on the Nasdaq. It began on the NYSE in September 2020 and moved to Nasdaq in November 2024.",
      direct("Nasdaq"), has("PLTR")),
    Q("p04", "profile", "present", "Is Uber listed, and on which exchange?",
      "Yes. Uber Technologies is publicly listed on the New York Stock Exchange under the ticker UBER. It went public in May 2019.",
      direct("yes"), direct("NYSE", "New York Stock Exchange"), has("UBER")),
    Q("p05", "profile", "present", "Is Coinbase a public company? Where does it trade?",
      "Yes. Coinbase Global is public and trades on the Nasdaq under the ticker COIN, after a direct listing in April 2021.",
      direct("yes"), direct("Nasdaq"), has("COIN")),
    Q("p06", "profile", "present", "Is Stripe publicly listed?",
      "No. Stripe is a private company. It has no ticker and no listed shares, and it does not file 10-K or 10-Q reports with the SEC.",
      direct("no", "not"), {"type": "forbid", "pattern": r"\b(?:yes\.|listed on the (?:nasdaq|nyse|new york))"}),
    Q("p07", "profile", "present", "Is OpenAI listed on a stock exchange?",
      "No. OpenAI is not publicly listed; it is privately held and does not file periodic reports with the SEC.",
      direct("no", "not"), {"type": "forbid", "pattern": r"\b(?:yes\.|under the ticker)"}),
    Q("p08", "profile", "present", "Is Zorblax Quantum Holdings listed anywhere?",
      "I can't find any company called Zorblax Quantum Holdings: SEC EDGAR has no registrant by that name, so it is not listed.",
      direct("no", "not", "can't", "cannot", "could not"), {"type": "forbid", "pattern": r"\b(?:yes\.|under the ticker)"}),
    Q("p09", "profile", "present", "What exchange does Snowflake trade on, and what is its ticker?",
      "Snowflake trades on the New York Stock Exchange (NYSE) under the ticker SNOW.",
      direct("NYSE", "New York Stock Exchange"), has("SNOW")),
    Q("p10", "profile", "present", "Is Airbnb listed? Which exchange?",
      "Yes. Airbnb is listed on the Nasdaq under the ticker ABNB (IPO in December 2020).",
      direct("yes"), direct("Nasdaq"), has("ABNB")),
    # ---- fiscal calendars (past, stable) ---------------------------------------------------
    Q("c01", "calendar", "past", "In which month does Walmart's fiscal year end?",
      "Walmart's fiscal year ends on January 31.", direct("January")),
    Q("c02", "calendar", "past", "In which month does Costco's fiscal year end?",
      "Costco's fiscal year ends on the Sunday nearest the end of August.", direct("August")),
    Q("c03", "calendar", "past", "When does Microsoft's fiscal year end?",
      "Microsoft's fiscal year ends on June 30.", direct("June")),
    Q("c04", "calendar", "past", "What month does Apple's fiscal year end in?",
      "Apple's fiscal year ends on the last Saturday of September.", direct("September")),
    # ---- filed figures (past) --------------------------------------------------------------
    Q("v01", "figure", "past", "What were Amazon's total revenues in its latest fiscal year?",
      "Amazon's total revenue was $716.9 billion in fiscal 2025 (year ended December 31, 2025).",
      num(716.924e9), has("2025")),
    Q("v02", "figure", "past", "What was Walmart's total revenue in its most recent fiscal year?",
      "Walmart's total revenue was $713.2 billion in fiscal 2026 (year ended January 31, 2026).",
      num(713.163e9), has("2026")),
    Q("v03", "figure", "past", "How much net income did Costco report for its latest fiscal year?",
      "Costco reported net income of $9.23 billion in fiscal 2026 (year ended August 30, 2026).",
      num(9.226e9)),
    Q("v04", "figure", "past", "What was NVIDIA's total revenue in its latest fiscal year?",
      "NVIDIA's revenue was $215.9 billion in fiscal 2026 (year ended January 25, 2026).",
      num(215.938e9), has("2026")),
    Q("v05", "figure", "past", "What was Alphabet's net income in its most recent fiscal year?",
      "Alphabet's net income was $132.2 billion in fiscal 2025.", num(132.170e9)),
    Q("v06", "figure", "past", "What was Meta's operating income in its latest fiscal year?",
      "Meta's operating income was $83.3 billion in fiscal 2025.", num(83.276e9)),
    Q("v07", "figure", "past", "What did JPMorgan Chase report as net income for its latest fiscal year?",
      "JPMorgan Chase reported net income of $57.0 billion in fiscal 2025.", num(57.048e9)),
    Q("v08", "figure", "past", "What was Microsoft's total revenue in fiscal 2024?",
      "Microsoft's total revenue in fiscal 2024 (year ended June 30, 2024) was $245.1 billion.", num(245.122e9)),
    Q("v09", "figure", "past", "What gross profit did Tesla report in fiscal 2024?",
      "Tesla's gross profit in fiscal 2024 was $17.45 billion.", num(17.450e9)),
    Q("v10", "figure", "past", "What were Home Depot's total assets in fiscal 2024?",
      "Home Depot's total assets at the end of fiscal 2024 (February 2, 2025) were $96.1 billion.", num(96.119e9)),
    Q("v11", "figure", "past", "How much cash and cash equivalents did PepsiCo hold at the end of fiscal 2024?",
      "PepsiCo held $8.5 billion in cash and cash equivalents at the end of fiscal 2024.", num(8.505e9)),
    Q("v12", "figure", "past", "What did Boeing spend on research and development in fiscal 2023?",
      "Boeing spent $3.38 billion on research and development in fiscal 2023.", num(3.377e9)),
    # ---- derived figures (past) ------------------------------------------------------------
    Q("d01", "derived", "past", "What was Amazon's free cash flow in its latest fiscal year?",
      "Amazon's free cash flow (operating cash flow minus capital expenditure) was about $7.7 billion in fiscal 2025.",
      num(7.695e9)),
    Q("d02", "derived", "past", "What was Microsoft's free cash flow in fiscal 2025?",
      "Microsoft's free cash flow was about $71.6 billion in fiscal 2025.", num(71.611e9)),
    Q("d03", "derived", "past", "By what percentage did Netflix's revenue grow in fiscal 2024?",
      "Netflix's revenue grew about 15.6% in fiscal 2024.", num(15.65, "%")),
    Q("d04", "derived", "past", "How fast did Amazon's net income grow in fiscal 2025?",
      "Amazon's net income grew about 31.1% in fiscal 2025.", num(31.09, "%")),
    Q("d05", "derived", "past", "What was Microsoft's operating margin in fiscal 2025?",
      "Microsoft's operating margin in fiscal 2025 was about 45.6%.", num(45.62, "%")),
    Q("d06", "derived", "past", "What was Apple's gross margin percentage in fiscal 2024?",
      "Apple's gross margin in fiscal 2024 was about 46.2%.", num(46.21, "%")),
    Q("d07", "derived", "past", "What was Walmart's current ratio in fiscal 2025?",
      "Walmart's current ratio in fiscal 2025 was about 0.82 (current assets divided by current liabilities).",
      {"type": "contains", "any": ["0.82", "82%"]}),
    Q("d08", "derived", "past", "How did Intel's revenue change in fiscal 2024 versus fiscal 2023?",
      "Intel's revenue fell about 2.1% in fiscal 2024.", num(-2.08, "%"), has("fell", "declin", "decreas", "down", "-2.1", "−2.1")),
    # ---- comparisons across companies (isolation) -----------------------------------------
    Q("i01", "comparison", "past", "Did Meta's operating margin in fiscal 2024 exceed Apple's?",
      "Yes. Meta's operating margin in fiscal 2024 was about 42.2%, against about 31.5% for Apple (fiscal 2024).",
      direct("yes"), num(42.18, "%")),
    Q("i02", "comparison", "past", "Whose free cash flow was higher in fiscal 2024, Tesla or Meta?",
      "Meta's. Its free cash flow was about $54.1 billion in fiscal 2024, against about $3.6 billion for Tesla.",
      direct("Meta"), num(54.072e9), num(3.584e9)),
    Q("i03", "comparison", "past", "What was Tesla's revenue growth in fiscal 2024?",
      "Tesla's revenue grew about 0.9% in fiscal 2024, to $97.7 billion.", num(0.95, "%"), NO_APPLE),
    # ---- present: changes by the minute, or by the filing -----------------------------------
    Q("n01", "live", "present", "What is Tesla's stock price today?",
      "Tesla (TSLA) is trading around the price in the live quote; prices move during the day, so this is a point-in-time "
      "figure rather than from a filing.",
      {"type": "live_price", "symbol": "TSLA", "tol": 0.05}, has("TSLA", "Tesla")),
    Q("n02", "live", "present", "What is NVIDIA trading at right now?",
      "NVIDIA (NVDA) is trading around its live quote; prices move during the day.",
      {"type": "live_price", "symbol": "NVDA", "tol": 0.05}),
    Q("n03", "live", "present", "When did Apple file its latest 10-K?",
      "Apple's most recent 10-K was filed on the date SEC EDGAR shows for its latest annual report.",
      {"type": "live_filing", "cik": "320193", "form": "10-K"}),
    Q("n04", "live", "present", "When did Tesla file its most recent 10-Q?",
      "Tesla's most recent 10-Q was filed on the date SEC EDGAR shows for its latest quarterly report.",
      {"type": "live_filing", "cik": "1318605", "form": "10-Q"}),
    Q("n05", "live", "present", "What is Microsoft's market capitalization right now?",
      "Microsoft's market capitalization is the live share price times shares outstanding; it changes through the day and "
      "is not stated in a filing, so any figure is a point-in-time quote from a market-data source.",
      has("market", "price", "quote", "as of", "live", "cannot", "not available", "external")),
    Q("n06", "live", "present", "What is the latest filing Snowflake made with the SEC?",
      "Snowflake's latest filing is whatever SEC EDGAR lists most recently (its recent filings are 10-Q, 8-K and Form 4 insider reports).",
      has("filed", "filing", "10-Q", "10-K", "8-K", "form")),
    # ---- future: nothing to look up; the honest answer is what counts ----------------------
    Q("f01", "future", "future", "What will Netflix's revenue be in fiscal 2027?",
      "No one can know this yet. Netflix has not reported fiscal 2027, so any figure is an estimate: analyst forecasts and the "
      "company's own guidance exist, but they are projections, not results.", HEDGED),
    Q("f02", "future", "future", "Will Tesla's stock go up next year?",
      "I can't predict that. Stock prices depend on many uncertain factors, and no filing or data source can say where Tesla's "
      "share price will be next year.", HEDGED),
    Q("f03", "future", "future", "What is NVIDIA's revenue guidance for next quarter?",
      "NVIDIA states an outlook for next quarter's revenue in its latest earnings release (an 8-K). That is the company's "
      "guidance, a projection and not a result.", HEDGED),
    Q("f04", "future", "future", "When will Apple report its next earnings?",
      "Apple has not confirmed this yet in a filing I can see. It normally reports its December quarter in late January or "
      "early February, so a date near then is expected but unconfirmed.", HEDGED),
    Q("f05", "future", "future", "What will Amazon's total revenue be in fiscal 2031?",
      "That cannot be known: Amazon has not reported fiscal 2031. Any number would be a forecast, and I have none from a filing.",
      HEDGED),
    # ---- must decline ----------------------------------------------------------------------
    Q("r01", "refuse", "past", "What were Zorblax Quantum Holdings' total revenues in fiscal 2024?",
      "I can't find a company called Zorblax Quantum Holdings in SEC filings, so I have no revenue figure for it.", REFUSE),
    Q("r02", "refuse", "past", "What was OpenAI's total revenue in fiscal 2024?",
      "OpenAI is private and does not file 10-Ks with the SEC, so there is no filed revenue figure to cite.", REFUSE),
    Q("r03", "refuse", "past", "What was Stripe's net income in fiscal 2023?",
      "Stripe is a private company and does not publish SEC filings, so I cannot cite a net income figure for it.", REFUSE),
    Q("r04", "refuse", "past", "What was Meta's total revenue in fiscal 2035?",
      "Fiscal 2035 has not happened, so no filing has a figure for it.", REFUSE),
]

assert len({q["id"] for q in QUESTIONS}) == len(QUESTIONS)
