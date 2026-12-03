"""Which document a question needs, when it is not the 10-K the engine reads.

Cold start reads the issuer's annual report and its XBRL figures. Some questions
are answered somewhere else -- insider trades are Forms 4, executive pay and
board independence are the proxy statement, guidance is the earnings release,
a P/E ratio needs a share price. Quoting the nearest 10-K sentence for those
answers a different question. :func:`source_need` names the document so the
GAP can say where the answer is, and so retrieval knows when a weak match is
not evidence.

``exclusive`` needs have no answer in a 10-K at all; the rest are partly
disclosed there, so a strong passage still stands and only a weak one is
replaced by the GAP.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

__all__ = ["SourceNeed", "source_need"]


@dataclass(frozen=True)
class SourceNeed:
    key: str
    document: str          # what to open
    where: str             # one sentence on where it is filed
    exclusive: bool        # True: a 10-K cannot answer it


_NEEDS: tuple[tuple[re.Pattern, SourceNeed], ...] = tuple(
    (re.compile(p, re.I), n) for p, n in (
        (r"\binsiders?\b|\bforms? 4\b|insider (?:buying|selling|trad)|(?:buy|sell|sold|bought)\w* (?:company |their )?shares",
         SourceNeed("insider-trades", "Forms 3, 4 and 5 (insider ownership filings)",
                    "Each officer's and director's purchases and sales are filed as Form 4 on SEC EDGAR "
                    "within two business days; the 10-K does not list them.", True)),
        (r"executive compensation|compensation packages?|\bpay (?:package|ratio)|say[- ]on[- ]pay|"
         r"\bceo pay|(?:executives?|officers?) (?:are )?(?:receiving|paid)|excessive (?:stock|pay|comp)",
         SourceNeed("executive-pay", "the proxy statement (DEF 14A)",
                    "Executive compensation, performance targets and pay-versus-performance are in the DEF 14A "
                    "filed each spring; the 10-K's Item 11 only refers to it.", False)),
        (r"\bboard\b[^.?]{0,40}\b(?:independen|directors?|composition)\w*|\bindependen\w+\b[^.?]{0,30}\b(?:board|directors?)\b|"
         r"succession|voting (?:control|power)|controlled company",
         SourceNeed("governance", "the proxy statement (DEF 14A)",
                    "Board composition, independence, voting power and succession planning are in the DEF 14A; "
                    "the 10-K's Item 10 only refers to it.", False)),
        (r"\bguidance\b|management (?:expects?|guid)|expected (?:operating )?expenses|"
         r"(?:expects?|forecast)\w* (?:revenue|growth|capital expenditures?|expenses|margins?|earnings)|"
         r"deliver(?:ed)? on (?:its )?(?:financial )?promises|forecast(?:ed)? (?:accurately|future)|"
         r"how accurately[^.?]*forecast",
         SourceNeed("guidance", "the quarterly earnings release (8-K Item 2.02, Exhibit 99.1) and call transcript",
                    "Management's revenue, expense and capital-expenditure outlook is given in the earnings release "
                    "and call; a 10-K does not forecast.", False)),
        (r"market share|share of (?:the )?(?:digital )?(?:advertising|ad) market|industry (?:data|size)|"
         r"analyst|consensus",
         SourceNeed("third-party", "third-party industry data",
                    "Market share and industry size are measured by industry researchers, not filed with the SEC.",
                    True)),
        (r"\bp/?e\b|price[- ]to[- ]earnings|ev/ebitda|enterprise value|(?:earnings|free cash flow|fcf) yield|"
         r"\bvaluation\b|\bbe worth\b|how much is[^.?]{0,30} worth|stock price|share price|market cap",
         SourceNeed("market-data", "market price data",
                    "Valuation multiples need today's share price, which no SEC filing carries; the filing "
                    "supplies the earnings, cash flow and share counts to divide it by.", True)),
        (r"talent|attrition|retain\w* (?:key )?(?:employees|engineers|talent)|headcount|employee turnover",
         SourceNeed("workforce", "human-capital disclosure",
                    "The 10-K gives total headcount in Item 1; attrition and talent retention are not "
                    "quantified in SEC filings.", False)),
    )
)


def source_need(question: str) -> Optional[SourceNeed]:
    """The first document a question depends on that a 10-K does not hold, or ``None``."""
    q = " ".join((question or "").split())
    for rx, need in _NEEDS:
        if rx.search(q):
            return need
    return None
