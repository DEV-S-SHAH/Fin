"""What a question *asks for*, from its own words.

The kind decides what a good answer must contain (a number, two periods, a
quoted passage, a named source gap). Rules use financial vocabulary only; no
company, product or segment name appears here.
"""

from __future__ import annotations

import re
from enum import Enum


class Kind(str, Enum):
    FIGURE = "figure"          # one reported number: "how much cash", "what is the gross margin"
    TREND = "trend"            # direction over time: "growing", "improving", "faster than"
    BREAKDOWN = "breakdown"    # split by region / product / segment / compared with
    FORWARD = "forward"        # guidance, expectations, "over the next 12 months"
    MARKET = "market"          # price-dependent: P/E, EV/EBITDA, yield, valuation, share price
    GOVERNANCE = "governance"  # board, insiders, pay, voting control, succession (proxy / Forms 3-5)
    SCENARIO = "scenario"      # worth under cases, thesis breakers: judgement, not disclosure
    NARRATIVE = "narrative"    # risks, competition, strategy: answered by quoting the filing


_RULES: tuple[tuple[Kind, re.Pattern], ...] = tuple((k, re.compile(p, re.I)) for k, p in (
    (Kind.MARKET, r"\bp/?e\b|price[- ]to|ev/ebitda|ev/ebit|\bfree cash flow yield|dividend yield|"
                  r"market (?:cap|value)|stock price|share price|\bvaluation\b|\bworth\b|multiple"),
    (Kind.SCENARIO, r"optimistic|pessimistic|base[- ]case|scenario|thesis|what would prove|"
                    r"biggest events or developments"),
    (Kind.GOVERNANCE, r"\bboard\b|director|insider|forms? 4|executive compensation|"
                      r"compensation packages|voting (?:control|power|rights)|succession|"
                      r"\bceo\b|management (?:has|consistently)|talent|class [abc]\b.*(?:rights|shares)|"
                      r"(?:rights|shares).*class [abc]\b"),
    (Kind.FORWARD, r"\bexpect(?:ed|s)?\b|\bguidance\b|over the next|next (?:\d+|two|three|twelve|12)|"
                   r"future (?:financial )?commitments|\bforecast|outlook|will (?:it|the)\b|"
                   r"in the coming|three years"),
    (Kind.TREND, r"\b(?:growing|grow|growth|declin\w+|increas\w+|decreas\w+|improv\w+|deteriorat\w+|"
                 r"consistently|faster than|year over year|year-over-year|over the last|"
                 r"gaining or losing|rising|falling|diluting|reducing)\b"),
    (Kind.BREAKDOWN, r"\bby (?:region|segment|product|geograph)\w*|regions?\b|segments?\b|"
                     r"compared with|\bversus\b|which products|main sources|sources of revenue|"
                     r"how (?:much|many)[^?]*\b(?:from|in) (?:each|north|europe|asia)"),
    (Kind.FIGURE, r"\bhow (?:much|many)\b|\bwhat (?:is|are|was|were)\b[^?]*\b(?:total|margin|ratio|"
                  r"amount|revenue|income|cash|debt|number|rate|size|spend)|"
                  r"\bwhen (?:are|is|do|does)\b[^?]*\b(?:due|repay|mature)"),
))


def classify(question: str) -> Kind:
    q = " ".join(question.split())
    for kind, rx in _RULES:
        if rx.search(q):
            return kind
    return Kind.NARRATIVE
