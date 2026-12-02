"""Questions that do not need the graph, and how they are answered.

The known route exists to answer questions *about an issuer* from that issuer's
own filings. A large share of what people actually type is not that:

* conversation -- "hi", "thanks", "what can you do?";
* the catalogue -- "which companies are covered?";
* finance concepts -- "what is EBITDA?", "10-K vs 10-Q", "how is operating
  margin calculated?".

Before this module every one of those got "Please specify a valid company name
or stock ticker", and a few were worse: the company resolver read the acronym as
a ticker, so "What does FCF mean?" cold-started First Commonwealth Financial and
"What is the P/E ratio?" offered a pick list of companies matching "E".

The rule this module enforces is narrow on purpose. A question is answered
directly **only** when nothing in it points at an issuer, a period or a filed
figure. Anything that names a company, a ticker, a fiscal year, a dollar amount
or "its/their" goes to the router unchanged, so graph analysis still owns every
company-specific claim and company isolation is untouched.

Provenance is assigned here, by code, never by a model: every sentence of a
direct answer is :data:`~sandbox_engine.provenance.EXTERNAL` -- outside the filed
corpus -- and :func:`~sandbox_engine.provenance.provenance_verdict` therefore
reduces it to ``QUALIFIED``. A general definition can never be shown to a reader
as a SUPPORTED filing fact.

Zero-LLM by default: concepts are answered from :data:`GLOSSARY`, a curated
table. A configured model is asked only for concept questions the glossary does
not cover, and its prose is labelled the same way.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

from .provenance import (
    EXTERNAL,
    GAP,
    GradedAnswer,
    Verdict,
    _split_sentences,
)

__all__ = [
    "GLOSSARY",
    "Intent",
    "classify_direct",
    "classify_fallback",
    "build_direct_payload",
    "GENERAL_SYSTEM",
    "GENERAL_ROUTE",
]

#: The wire name of the direct route. ``EntityRoute`` is not extended: the
#: router's three outcomes are about *which issuer*, and a question with no
#: issuer is decided before the router runs.
GENERAL_ROUTE = "GENERAL"

#: The sentence a reader sees under every concept answer, so a definition is
#: never mistaken for something read off a filing.
DISCLOSURE = (
    "General financial knowledge, not drawn from the filings in this corpus."
)


# ---------------------------------------------------------------------------
# Glossary
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Concept:
    key: str
    title: str
    #: Regexes matched case-insensitively against the question, longest first.
    aliases: tuple[str, ...]
    definition: str
    formula: str = ""
    in_filings: str = ""
    #: A question to suggest that sends the reader to graph analysis.
    example: str = ""


def _c(key: str, title: str, aliases: Iterable[str], definition: str,
       formula: str = "", in_filings: str = "", example: str = "") -> Concept:
    return Concept(key, title, tuple(aliases), definition, formula, in_filings, example)


#: Curated, short, and conservative. Each entry says what the term means, how
#: it is computed when there is a standard formula, and where it lives in an SEC
#: filing -- the last part is what connects a definition back to the graph.
GLOSSARY: tuple[Concept, ...] = (
    _c("ebitda", "EBITDA (earnings before interest, taxes, depreciation and amortization)",
       [r"ebitda", r"earnings before interest,? taxes,? depreciation(?:,)? and amortization"],
       "EBITDA approximates the profit a business generates from its operations before "
       "financing costs, income taxes and the non-cash charges for using up long-lived assets. "
       "It is often used to compare operating performance across companies with different "
       "capital structures and tax positions.",
       "EBITDA = Operating income + Depreciation + Amortization",
       "EBITDA is a non-GAAP measure, so it does not appear on the audited income statement. "
       "Companies that use it reconcile it to net income, usually in an earnings release or in MD&A.",
       "What was Microsoft's operating income for fiscal year 2026?"),
    _c("ebit", "EBIT (earnings before interest and taxes)",
       [r"ebit(?!da)", r"earnings before interest and taxes"],
       "EBIT is profit before interest expense and income taxes. It is close to operating "
       "income, but some companies include non-operating items in it.",
       "EBIT = Net income + Interest expense + Income tax expense",
       "Operating income is reported on the income statement in Item 8 of a 10-K.",
       "What was Apple's operating income in fiscal year 2025?"),
    _c("eps", "EPS (earnings per share)",
       [r"diluted eps", r"basic eps", r"eps", r"earnings per share"],
       "Earnings per share is net income attributable to common shareholders divided by the "
       "weighted-average number of common shares outstanding. Basic EPS uses shares actually "
       "outstanding; diluted EPS also counts shares that options, warrants and convertible "
       "securities could create.",
       "Basic EPS = (Net income - Preferred dividends) / Weighted-average common shares",
       "Basic and diluted EPS are reported at the foot of the income statement in a 10-K or 10-Q.",
       "What was NVIDIA's diluted earnings per share for fiscal 2026?"),
    _c("revenue", "Revenue (net sales)",
       [r"net sales", r"top[- ]line", r"revenues?", r"turnover"],
       "Revenue is the amount a company earns from selling goods and services in its ordinary "
       "business, net of returns, discounts and allowances. Many companies label it net sales.",
       "",
       "Revenue is the first line of the income statement, and the notes usually break it down "
       "by product, segment and geography.",
       "What were Apple's net sales for fiscal year 2025?"),
    _c("gross_margin", "Gross margin",
       [r"gross (?:profit )?margin", r"gross profit"],
       "Gross profit is revenue minus the cost of the goods or services sold, and gross margin "
       "expresses it as a percentage of revenue. It shows how much of each sales dollar is left "
       "to cover operating expenses.",
       "Gross margin = (Revenue - Cost of sales) / Revenue",
       "Revenue and cost of sales are on the income statement.",
       "What was Apple's gross margin in fiscal year 2025?"),
    _c("operating_margin", "Operating margin",
       [r"operating (?:profit )?margin", r"ebit margin"],
       "Operating margin is operating income as a percentage of revenue. It measures how much "
       "profit the core business makes after cost of sales and operating expenses, but before "
       "interest and taxes.",
       "Operating margin = Operating income / Revenue",
       "Operating income and revenue are both on the income statement.",
       "What was Microsoft's operating margin in fiscal year 2026?"),
    _c("operating_income", "Operating income",
       [r"operating income", r"operating profit", r"income from operations"],
       "Operating income is revenue minus cost of sales and operating expenses such as research "
       "and development and selling, general and administrative costs. It excludes interest, "
       "other non-operating items and income taxes.",
       "Operating income = Revenue - Cost of sales - Operating expenses",
       "Operating income is reported on the income statement.",
       "What was Apple's operating income in fiscal year 2025?"),
    _c("net_margin", "Net profit margin",
       [r"net (?:profit )?margin", r"profit margin"],
       "Net profit margin is net income as a percentage of revenue: the share of each sales "
       "dollar left after every expense, including interest and taxes.",
       "Net margin = Net income / Revenue",
       "Net income and revenue are both on the income statement.",
       "What was Apple's net income as a percentage of net sales in fiscal 2025?"),
    _c("net_income", "Net income",
       [r"net income", r"net earnings", r"bottom[- ]line", r"net profit"],
       "Net income is what remains of revenue after all expenses, interest, other income and "
       "income taxes. It is the profit attributable to the company's owners for the period.",
       "",
       "Net income is the last line of the income statement before earnings per share.",
       "What was Apple's net income for fiscal year 2025?"),
    _c("free_cash_flow", "Free cash flow (FCF)",
       [r"free cash ?flows?", r"fcf"],
       "Free cash flow is the cash a business generates from operations after paying for the "
       "capital expenditures needed to maintain and grow its asset base. It is the cash "
       "available for dividends, buybacks, debt repayment or acquisitions.",
       "Free cash flow = Cash flow from operating activities - Capital expenditures",
       "Free cash flow is a non-GAAP measure. Both inputs are on the statement of cash flows.",
       "What was Apple's operating cash flow in fiscal year 2025?"),
    _c("operating_cash_flow", "Operating cash flow",
       [r"operating cash ?flows?", r"cash flows? from operati(?:ons|ng activities)",
        r"cash generated by operating activities"],
       "Operating cash flow is the cash a company's ordinary business activities generate in a "
       "period. It starts from net income, adds back non-cash charges such as depreciation, and "
       "adjusts for changes in working capital.",
       "",
       "It is the first section of the statement of cash flows.",
       "What was Apple's operating cash flow in fiscal year 2025?"),
    _c("capex", "Capital expenditures (CapEx)",
       [r"capital expenditures?", r"capex", r"purchases? of property,? plant(?:,)? and equipment"],
       "Capital expenditures are payments to buy or improve long-lived assets such as property, "
       "plant and equipment. They are capitalised on the balance sheet and expensed over time "
       "through depreciation rather than expensed immediately.",
       "",
       "CapEx appears in the investing section of the statement of cash flows, usually as "
       "\"payments for acquisition of property, plant and equipment\".",
       ""),
    _c("depreciation", "Depreciation and amortization",
       [r"depreciation and amortization", r"d&a", r"depreciation", r"amortization"],
       "Depreciation spreads the cost of a tangible long-lived asset over its useful life; "
       "amortization does the same for intangible assets such as acquired patents or customer "
       "relationships. Both are non-cash expenses.",
       "",
       "The charge is added back in the operating section of the statement of cash flows, and "
       "the accounting policy is described in the notes.",
       ""),
    _c("working_capital", "Working capital",
       [r"net working capital", r"working capital"],
       "Working capital is current assets minus current liabilities. It measures the short-term "
       "liquidity a business has to fund day-to-day operations.",
       "Working capital = Current assets - Current liabilities",
       "Both totals are on the balance sheet.",
       ""),
    _c("current_ratio", "Current ratio",
       [r"current ratio"],
       "The current ratio compares current assets with current liabilities. A ratio above 1 "
       "means short-term assets exceed obligations due within a year.",
       "Current ratio = Current assets / Current liabilities",
       "Both totals are on the balance sheet.",
       ""),
    _c("quick_ratio", "Quick ratio (acid-test ratio)",
       [r"quick ratio", r"acid[- ]test(?: ratio)?"],
       "The quick ratio is a stricter liquidity test than the current ratio: it counts only "
       "assets that can be turned into cash quickly, leaving out inventory and prepaid expenses.",
       "Quick ratio = (Cash + Marketable securities + Accounts receivable) / Current liabilities",
       "The inputs are on the balance sheet.",
       ""),
    _c("debt_to_equity", "Debt-to-equity ratio",
       [r"debt[- ]to[- ]equity(?: ratio)?", r"d/e ratio", r"leverage ratio"],
       "The debt-to-equity ratio compares what a company has borrowed with what its shareholders "
       "have invested. Higher values mean more financial leverage and more fixed obligations.",
       "Debt-to-equity = Total debt / Total shareholders' equity",
       "Debt is on the balance sheet and in the debt note; equity is on the balance sheet.",
       ""),
    _c("roe", "Return on equity (ROE)",
       [r"return on (?:shareholders'? |stockholders'? )?equity", r"roe"],
       "Return on equity measures how much profit a company generates for each dollar of "
       "shareholders' equity.",
       "ROE = Net income / Average shareholders' equity",
       "Net income is on the income statement; equity is on the balance sheet.",
       ""),
    _c("roa", "Return on assets (ROA)",
       [r"return on (?:total )?assets", r"roa"],
       "Return on assets measures how much profit a company generates for each dollar of assets "
       "it controls, whatever way those assets were financed.",
       "ROA = Net income / Average total assets",
       "Net income is on the income statement; total assets are on the balance sheet.",
       ""),
    _c("roic", "Return on invested capital (ROIC)",
       [r"return on invested capital", r"roic"],
       "Return on invested capital measures the after-tax operating profit a company earns on "
       "the capital that both shareholders and lenders have put in. Comparing it with the cost "
       "of capital shows whether growth creates value.",
       "ROIC = NOPAT / (Debt + Equity - Cash)",
       "The inputs come from the income statement and the balance sheet; definitions vary "
       "between analysts.",
       ""),
    _c("nopat", "NOPAT (net operating profit after tax)",
       [r"nopat", r"net operating profit after tax(?:es)?"],
       "NOPAT is operating income after the taxes the company would pay if it had no debt. It "
       "isolates the profit of the operations from the effect of financing.",
       "NOPAT = Operating income x (1 - Tax rate)",
       "", ""),
    _c("pe_ratio", "Price-to-earnings (P/E) ratio",
       [r"p/?e ratio", r"price[- ]to[- ]earnings(?: ratio)?", r"p/e multiple", r"p/e"],
       "The P/E ratio is a company's share price divided by its earnings per share. It shows how "
       "much investors pay for each dollar of earnings, and it depends on the market price, "
       "which is not part of an SEC filing.",
       "P/E = Share price / Earnings per share",
       "EPS is in the filing; the share price is market data from outside the corpus.",
       ""),
    _c("market_cap", "Market capitalization",
       [r"market cap(?:italization|italisation)?"],
       "Market capitalization is the total market value of a company's outstanding shares: the "
       "share price multiplied by the number of shares outstanding.",
       "Market cap = Share price x Shares outstanding",
       "Shares outstanding are on the cover page of a 10-K or 10-Q; the share price is market data.",
       ""),
    _c("enterprise_value", "Enterprise value (EV)",
       [r"enterprise value", r"ev/ebitda", r"ev to ebitda"],
       "Enterprise value estimates what it would cost to buy a whole business: the value of its "
       "equity plus its debt, minus the cash it holds. EV/EBITDA divides it by EBITDA to compare "
       "valuations independently of capital structure.",
       "EV = Market capitalization + Total debt - Cash and equivalents",
       "Debt and cash are on the balance sheet; market capitalization is market data.",
       ""),
    _c("dividend", "Dividend",
       [r"dividend yield", r"dividends?"],
       "A dividend is a distribution of a company's earnings to its shareholders, usually in "
       "cash and declared per share by the board of directors.",
       "Dividend yield = Annual dividends per share / Share price",
       "Dividends paid are in the financing section of the statement of cash flows and in the "
       "statement of shareholders' equity.",
       ""),
    _c("buyback", "Share buyback (repurchase)",
       [r"share (?:buy ?backs?|repurchases?)", r"stock (?:buy ?backs?|repurchases?)", r"buy ?backs?"],
       "A share buyback is a company purchasing its own shares, which reduces the number of "
       "shares outstanding and returns cash to the shareholders who sell.",
       "",
       "Repurchases are in the financing section of the statement of cash flows, and 10-K Item 5 "
       "reports recent repurchase activity.",
       ""),
    _c("goodwill", "Goodwill",
       [r"goodwill"],
       "Goodwill is the amount paid in an acquisition above the fair value of the identifiable "
       "net assets acquired. It is not amortized under US GAAP; it is tested for impairment at "
       "least once a year.",
       "",
       "Goodwill is on the balance sheet, and the notes show changes and any impairment by segment.",
       ""),
    _c("deferred_revenue", "Deferred revenue",
       [r"deferred revenues?", r"unearned revenues?", r"contract liabilit(?:y|ies)"],
       "Deferred revenue is cash received for goods or services not yet delivered. It is a "
       "liability until the company performs, and then it is recognised as revenue.",
       "",
       "It is on the balance sheet, often labelled a contract liability, with detail in the "
       "revenue note.",
       ""),
    _c("asc606", "Revenue recognition (ASC 606)",
       [r"asc ?606", r"revenue recognition"],
       "ASC 606 is the US GAAP standard for recognising revenue from contracts with customers. "
       "It uses five steps: identify the contract, identify the performance obligations, "
       "determine the transaction price, allocate that price to the obligations, and recognise "
       "revenue as each obligation is satisfied.",
       "",
       "A company's revenue recognition policy is described in the notes to its financial "
       "statements.",
       ""),
    _c("gaap", "GAAP and non-GAAP measures",
       [r"non[- ]gaap", r"us gaap", r"gaap", r"generally accepted accounting principles"],
       "GAAP (US generally accepted accounting principles) is the rulebook audited US financial "
       "statements follow. Non-GAAP measures, such as adjusted earnings or EBITDA, are figures a "
       "company defines itself, usually by excluding items it considers unusual. SEC rules "
       "require a non-GAAP measure to be reconciled to the closest GAAP measure.",
       "",
       "GAAP figures are in the audited statements in Item 8; non-GAAP figures appear in "
       "earnings releases and sometimes in MD&A.",
       ""),
    _c("form_10k", "Form 10-K (annual report)",
       [r"10-?k", r"annual report"],
       "A 10-K is the comprehensive annual report a US public company files with the SEC. It "
       "includes the business description (Item 1), risk factors (Item 1A), management's "
       "discussion and analysis (Item 7) and audited financial statements (Item 8).",
       "",
       "It is due 60 to 90 days after the fiscal year ends, depending on the company's size.",
       "What are Apple's main risk factors?"),
    _c("form_10q", "Form 10-Q (quarterly report)",
       [r"10-?q", r"quarterly report"],
       "A 10-Q is the quarterly report a US public company files with the SEC for each of the "
       "first three quarters of its fiscal year. Its financial statements are reviewed by the "
       "auditor but not audited, and there is no 10-Q for the fourth quarter because the 10-K "
       "covers it.",
       "",
       "It is due 40 to 45 days after the quarter ends, depending on the company's size.",
       ""),
    _c("form_8k", "Form 8-K (current report)",
       [r"8-?k", r"current report"],
       "An 8-K is a current report a company files to announce a material event between periodic "
       "reports, such as an acquisition, a change of executives or quarterly earnings results.",
       "",
       "It is generally due within four business days of the event.",
       ""),
    _c("form_def14a", "Proxy statement (DEF 14A)",
       [r"def ?14a", r"proxy statements?"],
       "A DEF 14A is the definitive proxy statement a company sends shareholders before a "
       "shareholder meeting. It covers the matters up for a vote, board nominees and executive "
       "compensation.",
       "", "", ""),
    _c("form_20f", "Form 20-F",
       [r"20-?f"],
       "A 20-F is the annual report a foreign private issuer files with the SEC in place of a 10-K.",
       "", "", ""),
    _c("form_s1", "Form S-1 (registration statement)",
       [r"s-1", r"registration statement"],
       "An S-1 is the registration statement a company files with the SEC to register securities, "
       "most often for an initial public offering. It contains the prospectus investors receive.",
       "", "", ""),
    _c("form_4", "Form 4",
       [r"form 4"],
       "A Form 4 reports a change in the holdings of a company insider, such as a director, an "
       "officer or a holder of more than 10% of a class of shares. It is generally due within two "
       "business days of the transaction.",
       "", "", ""),
    _c("form_13f", "Form 13F",
       [r"13f(?:-hr)?"],
       "A 13F is the quarterly report institutional investment managers with at least $100 "
       "million in qualifying securities file to disclose their holdings.",
       "", "", ""),
    _c("mdna", "MD&A (management's discussion and analysis)",
       [r"md&a", r"mda", r"management'?s discussion and analysis"],
       "MD&A is the section of a 10-K (Item 7) or 10-Q in which management explains the results, "
       "liquidity and capital resources, and the known trends and uncertainties behind the "
       "numbers.",
       "", "", "How did Microsoft's revenue change from fiscal 2025 to fiscal 2026?"),
    _c("risk_factors", "Risk factors (Item 1A)",
       [r"item 1a", r"risk factors?"],
       "Risk factors are the section of a 10-K (Item 1A) in which a company describes the most "
       "significant risks to its business, finances and securities.",
       "", "", "What are Apple's main risk factors?"),
    _c("fiscal_year", "Fiscal year",
       [r"fiscal years?", r"financial year"],
       "A fiscal year is the 12-month period a company uses for its financial reporting. It need "
       "not match the calendar year: for example, a company may close its year at the end of "
       "June or September.",
       "",
       "The fiscal year end is stated on the cover page of the 10-K.",
       ""),
    _c("segment", "Segment reporting",
       [r"segment reporting", r"operating segments?", r"reportable segments?"],
       "Segment reporting breaks a company's results into the operating segments its chief "
       "decision maker uses to allocate resources, such as product lines or geographic regions.",
       "", "Segment results are in a note to the financial statements.",
       "Which geographic segment contributed the most to Apple's net sales in fiscal 2025?"),
    _c("balance_sheet", "Balance sheet",
       [r"balance sheets?", r"statements? of financial position"],
       "The balance sheet shows what a company owns (assets), what it owes (liabilities) and "
       "the shareholders' residual interest (equity) at one point in time.",
       "Assets = Liabilities + Shareholders' equity",
       "It is one of the primary statements in Item 8 of a 10-K.",
       ""),
    _c("income_statement", "Income statement",
       [r"income statements?", r"statements? of operations", r"profit and loss(?: statement)?", r"p&l"],
       "The income statement reports revenue, expenses and profit over a period, from net sales "
       "at the top to net income and earnings per share at the bottom.",
       "", "It is one of the primary statements in Item 8 of a 10-K.",
       ""),
    _c("cash_flow_statement", "Statement of cash flows",
       [r"cash ?flow statements?", r"statements? of cash flows?"],
       "The statement of cash flows reconciles the change in cash over a period across three "
       "activities: operating, investing and financing.",
       "", "It is one of the primary statements in Item 8 of a 10-K.",
       ""),
    _c("wacc", "Weighted average cost of capital (WACC)",
       [r"wacc", r"weighted average cost of capital"],
       "WACC is the blended rate of return a company must earn to satisfy both its lenders and "
       "its shareholders, weighted by how much of each kind of capital it uses.",
       "WACC = E/(D+E) x Cost of equity + D/(D+E) x Cost of debt x (1 - Tax rate)",
       "", ""),
    _c("beta", "Beta",
       [r"beta"],
       "Beta measures how much a stock's returns move with the overall market. A beta of 1 moves "
       "with the market; above 1 is more volatile and below 1 is less.",
       "", "Beta is market data and is not reported in SEC filings.",
       ""),
    _c("xbrl", "XBRL",
       [r"xbrl", r"inline xbrl"],
       "XBRL is the machine-readable tagging standard the SEC requires for the financial "
       "statements in filings. Each reported figure carries a tag naming its concept, period "
       "and unit.",
       "", "", ""),
    _c("edgar", "EDGAR",
       [r"edgar"],
       "EDGAR is the SEC's electronic system for receiving and publishing company filings. "
       "Every 10-K, 10-Q and 8-K filed by a US public company is available on it.",
       "", "", ""),
)

#: Every alias, longest first, so "gross profit margin" wins over "gross profit"
#: and "EV/EBITDA" over "EBITDA".
_ALIASES: tuple[tuple[re.Pattern[str], Concept], ...] = tuple(
    (re.compile(rf"(?<![A-Za-z0-9]){alias}(?![A-Za-z0-9])", re.I), concept)
    for alias, concept in sorted(
        ((a, c) for c in GLOSSARY for a in c.aliases),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
)


def find_concepts(text: str) -> tuple[list[Concept], str]:
    """The glossary concepts named in *text*, and *text* with them blanked out.

    Returned in the order the question names them, which is how a comparison
    reads ("10-K vs 10-Q" explains the 10-K first).
    """
    first: dict[str, int] = {}
    found: list[Concept] = []
    rest = text
    for pattern, concept in _ALIASES:
        for m in pattern.finditer(rest):
            first[concept.key] = min(first.get(concept.key, m.start()), m.start())
        if concept.key in first and concept not in found:
            found.append(concept)
        # Blank with spaces of the same length, so later positions still line up.
        rest = pattern.sub(lambda m: " " * len(m.group(0)), rest)
    found.sort(key=lambda c: first[c.key])
    return found, rest


# ---------------------------------------------------------------------------
# Intent
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Intent:
    """Why a question can be answered without graph analysis.

    ``kind`` is ``greeting``, ``capabilities``, ``catalogue``, ``concept`` or
    ``profile`` (who a company is -- see :mod:`company_profile`).
    """

    kind: str
    concepts: tuple[Concept, ...] = ()
    compare: bool = False
    reason: str = ""
    #: Set only for ``profile``: the ticker the router resolved.
    ticker: str = ""


_GREETING = re.compile(
    r"^\s*(?:hi|hello|hey|hiya|howdy|yo|greetings|good (?:morning|afternoon|evening)|"
    r"thanks|thank you|thank u|thx|ty|cheers|ok(?:ay)?|cool|great|nice|bye|goodbye|"
    r"see you)(?:\s+(?:there|again|so much|a lot|fingraph))?\s*[!.,?:)]*\s*$",
    re.I,
)

_CAPABILITIES = re.compile(
    r"^\s*(?:what can (?:you|i) (?:do|ask)|what do you do|who are you|what are you|"
    r"how do(?:es)? (?:you|this|fingraph|it) work|how can you help|help|"
    r"what (?:kind of )?questions can i ask|what is fingraph|what's fingraph)\b[\s?!.]*$",
    re.I,
)

_CATALOGUE = re.compile(
    r"^\s*(?:(?:which|what) (?:companies|issuers|tickers|stocks|firms)\b.*\b(?:cover|covered|"
    r"have|available|ingested|indexed|in (?:the|your) (?:corpus|graph|database|data))|"
    r"list (?:all |the )?(?:companies|issuers|tickers)|"
    r"what(?:'s| is) in (?:the|your) (?:corpus|graph|database)|"
    r"(?:which|what) (?:data|filings) do you have)\b.*$",
    re.I,
)

#: The shape of a concept question. Matched at the start of the question.
_CONCEPT_FORM = re.compile(
    r"^\s*(?:"
    r"(?:what|whats)\s+(?:is|are|does|do)\b|what['\u2019]s\b"
    r"|(?:can|could) you (?:explain|define|describe)\b"
    r"|(?:please )?(?:define|explain|describe)\b"
    r"|(?:the )?(?:definition|meaning) of\b"
    r"|tell me (?:about|what)\b"
    r"|how (?:is|are|do (?:you|i|we)|does one|to|should i)\s+(?:\w+\s+){0,6}?"
    r"(?:calculate[sd]?|compute[sd]?|measure[sd]?|define[sd]?|interpret(?:ed)?|read|use[sd]?|work)\b"
    r"|how (?:is|are)\b"
    r"|why (?:do|does|is|are|would)\b"
    r"|(?:what(?:'s| is) the )?difference between\b"
    r"|is (?:a |an |the )?\S+ (?:the same as|different from)\b"
    r")",
    re.I,
)

#: Words that make a question about *some issuer's* filed numbers, even when it
#: is phrased like a definition. Any of these sends it to the router.
_SPECIFIC = re.compile(
    r"\$\s?\d|\$[A-Za-z]|\b(?:19|20)\d{2}\b|\bFY\s?'?\d{2}\b|\bQ[1-4]\b|"
    r"\b(?:its|their|they|his|her|this company|that company|the company'?s|"
    r"this year|last year|latest|most recent|currently|today|right now|"
    r"reported by|filed by|disclosed by|according to)\b|"
    # A possessive is an owner ("Apple's EPS"); a contraction is not.
    r"(?<!what)(?<!that)(?<!there)(?<!here)(?<!\bit)(?<!let)(?<!who)['’]s\b",
    re.I,
)

_COMPARE = re.compile(r"\bdifference between\b|\bvs\.?\b|\bversus\b|\bcompared? (?:to|with)\b|"
                      r"\bthe same as\b|\bdifferent from\b", re.I)

#: Leftover words that are allowed in a concept question once the concept is
#: removed. Capitalised words are checked separately; these are the lower-case
#: function words and generic finance vocabulary a definition question uses.
_FILLER = frozenset("""
a an the of and or to for in on is are was were be by with what whats what's does do
did how why when which who define definition meaning mean means explain describe tell me
about please can could you i we one should would calculate calculated calculation compute
computed measure measured interpret interpreted read use used work works difference
between vs versus compared compare same different from as it its that this these those
ratio ratios metric metrics measure measures term terms concept company companies
business businesses important matter matters good bad high low higher lower mean
investors investor analysts analyst used use useful usefully typically usually generally
in general simple simply words plain english example examples give formula way ways
under there their s like kind type types kinds than more less difference
""".split())

#: Capitalised words that are not company names in a concept question.
_CAPITAL_OK = frozenset({
    "I", "US", "U.S.", "SEC", "GAAP", "IFRS", "EDGAR", "XBRL", "FASB", "ASC", "IPO",
    "What", "Whats", "How", "Why", "Define", "Explain", "Describe", "Tell", "Can", "Could",
    "Please", "Is", "Are", "Does", "Do", "The", "A", "An", "Difference", "In", "Under",
})


def _leftovers(rest: str) -> list[str]:
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9.&'\-]*", rest)
    return [t for t in tokens if t.lower().strip("'") not in _FILLER]


def _is_clean(question: str, rest: str) -> bool:
    """Nothing in the question points at an issuer, a period or a figure."""
    if _SPECIFIC.search(question):
        return False
    for token in _leftovers(rest):
        if token[:1].isupper() and token not in _CAPITAL_OK:
            return False   # a proper name: let the router decide
    return True


def classify_direct(question: str) -> Optional[Intent]:
    """Decide, before routing, that a question needs no graph analysis.

    Returns ``None`` for everything else, which then goes to the router exactly
    as before. Deliberately conservative: a false ``None`` costs the user a
    "which company?" prompt; a false positive would answer a company question
    from a glossary.
    """
    q = (question or "").strip()
    if not q or len(q) > 300:
        return None
    if _GREETING.match(q):
        return Intent("greeting", reason="a greeting needs no filings")
    if _CAPABILITIES.match(q):
        return Intent("capabilities", reason="a question about FinGraph itself")
    if _CATALOGUE.match(q):
        return Intent("catalogue", reason="a question about which companies are covered")
    # The question has to be *shaped* like a definition. A bare term ("net
    # sales?") is more often a figure request with the company left out, and
    # that still gets "which company?" from the router. Tense does the rest:
    # "What are net sales?" asks for a definition, "What were net sales?" for a
    # number, and only the first matches.
    if not _CONCEPT_FORM.match(q):
        return None
    concepts, rest = find_concepts(q)
    if not concepts:
        return None
    if not _is_clean(q, rest):
        return None
    return Intent(
        "concept",
        concepts=tuple(concepts[:2]),
        compare=bool(_COMPARE.search(q)) and len(concepts) >= 2,
        reason="a finance concept with no issuer, period or figure",
    )


def classify_fallback(question: str) -> Optional[Intent]:
    """After the router found no company: a concept question the glossary lacks.

    "What is a leveraged buyout?" names no issuer and no glossary term. It is
    still a definition question, so it is answered as general knowledge -- by a
    model if one is configured -- rather than met with "which company?".
    """
    q = (question or "").strip()
    if not q or len(q) > 300 or not _CONCEPT_FORM.match(q):
        return None
    concepts, rest = find_concepts(q)
    if not _is_clean(q, rest):
        return None
    return Intent("concept", concepts=tuple(concepts[:2]),
                  compare=bool(_COMPARE.search(q)) and len(concepts) >= 2,
                  reason="a general question that names no company")


# ---------------------------------------------------------------------------
# Answer text
# ---------------------------------------------------------------------------

#: The system prompt for a concept the glossary does not cover.
GENERAL_SYSTEM = """\
You explain finance, accounting and SEC-filing concepts to a reader of a financial research tool.

Rules:
- Explain the general concept only. Do not mention any real company, ticker, product or person, and do not give figures for any real company, market or index.
- Do not state current events, prices or recent statistics.
- If the question can only be answered with a specific company's data, say so in one sentence and suggest asking about a named company.
- Format: start with the term in bold and a one-sentence definition. Then one or two short paragraphs. If there is a standard formula, give it on its own line in backticks. Keep it under 180 words. No headings.
"""


def _concept_block(c: Concept, heading: bool = True) -> tuple[list[str], list[str]]:
    """Markdown lines for one concept, and the sentences that make a claim."""
    lines: list[str] = []
    claims: list[str] = []
    if heading:
        lines.append(f"**{c.title}**")
        lines.append("")
    lines.append(c.definition)
    claims.extend(_split_sentences(c.definition))
    if c.formula:
        lines += ["", f"`{c.formula}`"]
        claims.append(c.formula)
    if c.in_filings:
        lines += ["", f"_In SEC filings:_ {c.in_filings}"]
        claims.extend(_split_sentences(c.in_filings))
    return lines, claims


def concept_answer(intent: Intent) -> tuple[str, list[str]]:
    """Glossary prose for *intent*, and the claim sentences it contains."""
    concepts = list(intent.concepts)
    lines: list[str] = []
    claims: list[str] = []
    if intent.compare and len(concepts) >= 2:
        a, b = concepts[0], concepts[1]
        lines.append(f"Here is how **{a.title}** and **{b.title}** differ.")
        lines.append("")
    for i, c in enumerate(concepts):
        block, said = _concept_block(c)
        if i:
            lines.append("")
        lines += block
        claims += said
    examples = [c.example for c in concepts if c.example]
    lines += ["", f"> {DISCLOSURE}"]
    if examples:
        lines.append(f"> To see real figures cited from a filing, ask about a company — for example: "
                     f"_{examples[0]}_")
    return "\n".join(lines), claims


def greeting_answer(question: str) -> str:
    if re.search(r"thank|thx|cheers|\bty\b", question, re.I):
        return "You're welcome. Ask another question whenever you're ready."
    if re.search(r"bye|see you", question, re.I):
        return "Goodbye. Your conversation history stays in the sidebar."
    return (
        "Hello. I answer questions about public companies from their SEC filings, and every "
        "figure I give is cited to the filing it came from.\n\n"
        "Try one of these:\n"
        "- _What were Apple's net sales for fiscal year 2025?_\n"
        "- _What was Microsoft's operating margin in fiscal 2026?_\n"
        "- _What is EBITDA?_"
    )


def capabilities_answer(companies: list[tuple[str, str]]) -> str:
    covered = ", ".join(f"{name} ({t})" for t, name in companies[:12]) or "none yet"
    more = f", and {len(companies) - 12} more" if len(companies) > 12 else ""
    return (
        "I answer questions about public companies from their SEC filings (10-K, 10-Q and 8-K).\n\n"
        "- **Company questions** go through graph analysis: I find the issuer, read its own "
        "filings in the knowledge graph, and cite every figure to the filing it came from. "
        "Arithmetic such as margins and growth is shown, and checked.\n"
        "- **Concept questions**, such as _What is free cash flow?_, are answered directly, "
        "without searching the filings, and are labelled as general knowledge.\n"
        "- **Companies not yet in the graph** are fetched from SEC EDGAR on demand.\n\n"
        f"Companies in the graph now: {covered}{more}."
    )


def catalogue_answer(companies: list[tuple[str, str, int]]) -> str:
    if not companies:
        return ("No companies are in the knowledge graph yet. Ask about any listed company and "
                "its latest filing will be fetched from SEC EDGAR.")
    rows = [
        "| Company | Ticker | Filings in the graph |",
        "| --- | --- | ---: |",
    ]
    rows += [f"| {name} | {t} | {n} |" for t, name, n in companies]
    return (
        f"The knowledge graph holds filings for **{len(companies)}** "
        f"compan{'y' if len(companies) == 1 else 'ies'}:\n\n" + "\n".join(rows)
        + "\n\nAsk about any of them, or about any other listed company — one that is not in "
          "the graph is fetched from SEC EDGAR on demand."
    )


def unknown_concept_answer(question: str) -> str:
    return (
        "This looks like a general finance question, but the term is not in FinGraph's built-in "
        "glossary, and no language model was available to explain it.\n\n"
        "FinGraph answers company questions from SEC filings. Ask about a named company — for "
        "example, _What was Apple's operating income in fiscal year 2025?_ — or check the model "
        "settings so general questions can be explained."
    )


# ---------------------------------------------------------------------------
# Payload
# ---------------------------------------------------------------------------

def _external_grade(text: str, claims: Optional[list[str]] = None,
                    reason: str = "general knowledge, not drawn from the filed corpus") -> GradedAnswer:
    """Every claim sentence tagged EXTERNAL, by code."""
    sentences = claims if claims is not None else _split_sentences(text)
    verdicts = [Verdict(text=s, provenance=EXTERNAL, reason=reason) for s in sentences if s.strip()]
    return GradedAnswer(verdicts=verdicts, text=text, gap=False)


def _verdict_rows(graded: GradedAnswer) -> list[dict[str, Any]]:
    return [
        {"text": v.text, "provenance": v.provenance, "cites": v.cites,
         "figures": v.figures, "ungrounded": v.ungrounded,
         "unknown_cites": v.unknown_cites, "misattributed": v.misattributed,
         "reason": v.reason}
        for v in graded.verdicts
    ]


def build_direct_payload(
    question: str,
    intent: Intent,
    *,
    companies: Callable[[], list[tuple[str, str, int]]] = lambda: [],
    llm: Optional[Callable[[str], Optional[tuple[str, str]]]] = None,
    names_issuer: Callable[[str], Optional[str]] = lambda _text: None,
) -> dict[str, Any]:
    """The full response for a question that needs no graph analysis.

    Same keys as the known route's payload, so both transports and both UIs
    read one shape. ``companies`` lists ``(ticker, name, filings)`` from the
    graph's company table; ``llm`` explains a concept the glossary lacks and
    returns ``(text, model)``; ``names_issuer`` returns the issuer a model's
    answer names, if any.
    """
    graded: Optional[GradedAnswer] = None
    answered_by = "direct"
    rag_model = "deterministic"
    violations: list[str] = []
    sources: list[dict[str, Any]] = []

    if intent.kind == "greeting":
        text = greeting_answer(question)
    elif intent.kind == "capabilities":
        text = capabilities_answer([(t, n) for t, n, _ in companies()])
    elif intent.kind == "catalogue":
        rows = companies()
        text = catalogue_answer(rows)
        answered_by = "catalogue"
        sources = [{"kind": "catalogue", "label": "FinGraph knowledge graph — company table",
                    "detail": f"{len(rows)} companies"}]
    elif intent.concepts:
        text, claims = concept_answer(intent)
        graded = _external_grade(text, claims)
        answered_by = "glossary"
        sources = [{"kind": "glossary", "label": "FinGraph financial glossary",
                    "detail": c.title} for c in intent.concepts]
    else:
        result = llm(question) if llm is not None else None
        if result is None:
            text = unknown_concept_answer(question)
            graded = GradedAnswer(
                verdicts=[Verdict(text=_split_sentences(text)[0], provenance=GAP,
                                  reason="no glossary entry and no model to explain it")],
                text=text, gap=True,
            )
            answered_by = "glossary"
        else:
            body, rag_model = result
            issuer = names_issuer(body)
            text = body.rstrip() + f"\n\n> {DISCLOSURE}"
            graded = _external_grade(body)
            answered_by = "model"
            sources = [{"kind": "model", "label": "General knowledge from the language model",
                        "detail": rag_model}]
            if issuer:
                # A general answer has no evidence for any issuer, so naming one
                # is the misattribution rule's case with nothing cited at all.
                graded.misattributed = [issuer]
                violations = graded.violations()

    if graded is not None:
        verdict = graded.verdict
        mix = graded.mix
        provenance = _verdict_rows(graded)
        gap = graded.gap
        misattributed = list(graded.misattributed)
        violations = graded.violations()
    else:
        # Conversation and the catalogue make no claim to grade. ``None`` is
        # "not graded", never a silent pass: the UI shows no verdict at all.
        verdict, mix, provenance, gap, misattributed = None, {}, [], False, []

    return {
        "question": question,
        "text": text,
        "answer": text,
        "reasoning": "",
        "grounded": False,
        "used_tags": [],
        "tag_map": {},
        "context_entities": 0,
        "context_edges": 0,
        "flow": "\n".join([
            "FLOW (direct answer — no graph analysis):",
            f"  Question: {question}",
            f"  ├─ Intent: {intent.kind} ({intent.reason})",
            f"  └─ Answered by: {answered_by}",
        ]),
        "graph": None,
        "route": GENERAL_ROUTE,
        "intent": intent.kind,
        "ticker": None,
        "answered_by": answered_by,
        "rag_backend": "direct" if answered_by != "model" else "model",
        "rag_model": rag_model,
        "gap": gap,
        "verdict": verdict,
        "provenance_mix": mix,
        "provenance": provenance,
        "invented_tags": [],
        "ungrounded_figures": [],
        "misattributed": misattributed,
        "violations": violations,
        "evidence_refs": [],
        "sources": sources,
        "background_task_scheduled": False,
    }
