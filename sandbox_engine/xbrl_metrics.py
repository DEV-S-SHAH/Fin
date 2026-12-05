"""The XBRL concepts FinGraph can state, and the words that ask for each.

One entry per metric: its label, the us-gaap tags a filer may use for it (the
most recently reported tag wins, see ``sec_facts._series_for``), and the
question phrases that name it. Adding a concept is adding a row here; no other
module lists metrics.

``derived`` metrics have no tag of their own: they are arithmetic over other
metrics and are computed, with the arithmetic shown, by ``sec_facts``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

__all__ = ["METRICS", "METRIC_WORDS", "Metric", "WEAK_PHRASES", "find_metrics"]


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    tags: tuple[str, ...]
    instant: bool = False
    per_share: bool = False
    #: Question phrases naming the metric (regex, lower-case text).
    words: tuple[str, ...] = ()


def _m(key: str, label: str, tags: tuple[str, ...], *words: str, instant: bool = False,
       per_share: bool = False) -> Metric:
    return Metric(key, label, tags, instant, per_share, words)


_LIST: tuple[Metric, ...] = (
    _m("revenue", "total revenue",
       ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
        "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet"),
       r"revenues?", r"net sales", r"total sales", r"\bsales\b", r"top[- ]line"),
    _m("cost_of_revenue", "cost of revenue", ("CostOfRevenue", "CostOfGoodsAndServicesSold"),
       r"cost of (?:revenue|sales|goods sold)", r"\bcogs\b"),
    _m("gross_profit", "gross profit", ("GrossProfit",), r"gross (?:profit|income)"),
    _m("operating_income", "operating income", ("OperatingIncomeLoss",),
       r"operating (?:income|profit)", r"income from operations"),
    _m("operating_expenses", "total costs and expenses", ("CostsAndExpenses", "OperatingExpenses"),
       r"operating expenses?", r"total (?:costs and )?expenses", r"\bopex\b", r"opex"),
    _m("net_income", "net income", ("NetIncomeLoss", "ProfitLoss"),
       r"net (?:income|earnings|profit)", r"\bprofit\b", r"\bearnings\b(?! per)"),
    _m("eps", "diluted earnings per share", ("EarningsPerShareDiluted",),
       r"earnings per share", r"\beps\b", per_share=True),
    _m("rnd", "research and development expense", ("ResearchAndDevelopmentExpense",),
       r"research (?:and|&) development", r"\br ?& ?d\b"),
    _m("sales_marketing", "selling and marketing expense",
       ("SellingAndMarketingExpense", "MarketingAndAdvertisingExpense", "SellingExpense"),
       r"(?:sales (?:and|&) marketing|selling (?:and|&) marketing|marketing) (?:expenses?|spend\w*)",
       r"marketing (?:and|&) sales", r"spend\w* on marketing"),
    _m("general_admin", "general and administrative expense",
       ("GeneralAndAdministrativeExpense", "SellingGeneralAndAdministrativeExpense"),
       r"general (?:and|&) administrative", r"\bg ?& ?a\b", r"\bsg ?& ?a\b", r"administration"),
    _m("sbc", "share-based compensation expense", ("ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"),
       r"stock[- ]based compensation", r"share[- ]based compensation", r"equity compensation",
       r"stock compensation"),
    _m("depreciation", "depreciation and amortization",
       ("DepreciationDepletionAndAmortization", "DepreciationAndAmortization"),
       r"depreciation", r"amortization"),
    _m("income_tax", "income tax expense", ("IncomeTaxExpenseBenefit",),
       r"income tax(?: expense| provision)?", r"tax (?:expense|provision)", r"tax expenses"),
    _m("pretax_income", "income before income taxes",
       ("IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"),
       r"pre-?tax (?:income|profit)", r"income before (?:income )?tax"),
    _m("assets_current", "total current assets", ("AssetsCurrent",), r"current assets", instant=True),
    _m("liabilities_current", "total current liabilities", ("LiabilitiesCurrent",),
       r"current liabilities", r"short[- ]term liabilities", instant=True),
    _m("assets", "total assets", ("Assets",), r"total assets", r"\bassets\b", instant=True),
    _m("liabilities", "total liabilities", ("Liabilities",), r"total liabilities", r"\bliabilities\b",
       instant=True),
    _m("equity", "total stockholders' equity",
       ("StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
       r"(?:stockholders|shareholders)['’]? ?equity", r"\bequity\b", instant=True),
    _m("cash", "cash and cash equivalents", ("CashAndCashEquivalentsAtCarryingValue",),
       r"cash and cash equivalents", r"\bcash on hand\b", r"\bcash\b", instant=True),
    _m("securities_current", "marketable securities (current)",
       ("MarketableSecuritiesCurrent", "AvailableForSaleSecuritiesDebtSecuritiesCurrent", "ShortTermInvestments"),
       r"short[- ]term (?:marketable )?securities", r"marketable securities", r"short[- ]term investments",
       instant=True),
    _m("securities_noncurrent", "marketable securities (non-current)",
       ("MarketableSecuritiesNoncurrent", "AvailableForSaleSecuritiesDebtSecuritiesNoncurrent", "LongTermInvestments"),
       r"long[- ]term (?:marketable )?securities", r"long[- ]term investments", instant=True),
    _m("receivables", "accounts receivable, net", ("AccountsReceivableNetCurrent",),
       r"accounts receivable", r"receivables?", instant=True),
    _m("debt_current", "current portion of long-term debt", ("LongTermDebtCurrent", "DebtCurrent"),
       r"current (?:portion of )?(?:long[- ]term )?debt", instant=True),
    _m("long_term_debt", "long-term debt", ("LongTermDebtNoncurrent", "LongTermDebt"),
       r"long[- ]term debt", r"long[- ]term borrowings", r"\bborrowings\b", r"\bdebt\b", instant=True),
    _m("ocf", "net cash from operating activities", ("NetCashProvidedByUsedInOperatingActivities",),
       r"operating cash flow", r"cash (?:flow )?(?:from|provided by) operati\w+", r"cash flow from operations"),
    _m("capex", "capital expenditures",
       ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"),
       r"capital expenditures?", r"\bcapex\b", r"capital spending", r"spent on capital"),
    _m("buybacks", "share repurchases", ("PaymentsForRepurchaseOfCommonStock",),
       r"share (?:buybacks?|repurchases?)", r"stock (?:buybacks?|repurchases?)", r"\bbuybacks?\b",
       r"repurchases? of (?:common )?(?:stock|shares)"),
    _m("dividends", "dividends paid", ("PaymentsOfDividends", "PaymentsOfDividendsCommonStock"),
       r"dividends? paid", r"\bdividends?\b"),
    _m("shares_diluted", "diluted weighted-average shares outstanding",
       ("WeightedAverageNumberOfDilutedSharesOutstanding",),
       r"diluted (?:weighted[- ]average )?shares", r"diluted share count"),
    _m("shares_outstanding", "common shares outstanding", ("CommonStockSharesOutstanding",),
       r"shares[^.?]{0,30}outstanding", r"outstanding shares", instant=True),
)

METRICS: dict[str, Metric] = {m.key: m for m in _LIST}

#: (key, compiled pattern) for every phrase of every metric.
METRIC_WORDS: tuple[tuple[str, re.Pattern], ...] = tuple(
    (m.key, re.compile(w)) for m in _LIST for w in m.words
)


#: Bare nouns that name a metric only when nothing more specific is in the question:
#: "cash" in "how much cash is being spent on capital expenditure" is not the cash balance.
_WEAK = frozenset({r"\bcash\b", r"\bprofit\b", r"\bsales\b", r"\bassets\b", r"\bliabilities\b", r"\bequity\b",
                   r"\bdebt\b", r"receivables?", r"\bdividends?\b", r"\bearnings\b(?! per)", r"administration",
                   r"depreciation", r"amortization"})

#: Public name for the bare-noun phrases above.
WEAK_PHRASES = _WEAK

#: One phrase naming several metrics at once.
_COMPOSITES: tuple[tuple[re.Pattern, tuple[str, ...]], ...] = (
    (re.compile(r"short[- ]term and long[- ]term (?:marketable )?(?:securities|investments)"),
     ("securities_current", "securities_noncurrent")),
)


def find_metrics(text: str) -> list[tuple[str, tuple[int, int]]]:
    """Metrics named in *text* (lower-case): ``[(key, span)]`` in order of appearance.

    The longest phrase wins where phrases overlap ("operating cash flow" over
    "cash", "capital expenditure" over nothing), and the words a longer phrase
    covers are not read again, so "how much cash is being spent on capital
    expenditure" names capex, not cash.
    """
    hits: list[tuple[int, int, str]] = []
    weak_hits: list[tuple[int, int, str]] = []
    for key, rx in METRIC_WORDS:
        for m in rx.finditer(text):
            (weak_hits if rx.pattern in _WEAK else hits).append(
                (m.end() - m.start(), m.start(), key + "\x00" + str(m.end())))
    if not hits:
        hits = weak_hits
    for rx, keys in _COMPOSITES:
        m = rx.search(text)
        if m:
            hits = [h for h in hits if h[1] >= m.end() or h[1] + h[0] <= m.start()]
            hits += [(m.end() - m.start() + 100, m.start() + i, f"{k}\x00{m.end()}") for i, k in enumerate(keys)]
    hits.sort(key=lambda h: (-h[0], h[1]))
    taken: list[tuple[int, int]] = []
    out: list[tuple[str, tuple[int, int]]] = []
    for _length, start, packed in hits:
        key, end_s = packed.split("\x00")
        end = int(end_s)
        composite = any(rx.search(text) and rx.search(text).start() <= start < rx.search(text).end()
                        for rx, _ in _COMPOSITES)
        if not composite and any(start < e and s < end for s, e in taken):
            continue
        taken.append((start, end))
        out.append((key, (start, end)))
    out.sort(key=lambda x: x[1][0])
    # One mention per metric, first occurrence.
    seen: set[str] = set()
    return [(k, sp) for k, sp in out if not (k in seen or seen.add(k))]
