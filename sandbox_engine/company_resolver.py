"""Company resolver: every SEC registrant, not a hardcoded ten.

The router used to know ten issuers by heart. Anything else had to arrive as a
``$TICKER`` cashtag or it was invisible. This module replaces that table with
SEC's own ``company_tickers.json`` -- every listed registrant with its CIK,
ticker(s) and conformed name -- downloaded at most once a day and kept on disk.

Three questions are answered here, each with its own entry point:

``CompanyIndex.search(q)``
    Typeahead. Ranked exact ticker, then name prefix, then fuzzy; one row per
    company (CIK), at most ``limit`` rows.

``CompanyIndex.find_in_text(text)``
    The router's question: which company does this prose name? Returns a
    :class:`Resolution` that is either resolved, ambiguous (with a pick list),
    or not found. It never guesses: two companies that fit equally well are a
    pick list, not a coin toss, and nothing ever falls back to a default ticker.

``CompanyResolver.resolve(name)``
    A name typed on purpose. Index first; then EDGAR's company search, which
    also knows registrants with no ticker (a private company that filed a
    Form D, say); and if EDGAR has never heard of it either, the company is
    marked ``private_unlisted`` rather than dropped.

Index lifecycle: :func:`refresh_index` writes ``<path>.tmp`` and
``os.replace``-s it into place, so a reader never sees a half-written file and
a failed download leaves yesterday's index untouched. Until the first download
lands, a gzipped snapshot shipped with the package (:data:`SEED_PATH`) stands in,
so a fresh clone or an offline CI run still resolves names.
"""

from __future__ import annotations

import gzip
import json
import logging
import os
import re
import threading
import time
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Protocol, runtime_checkable

from . import sec_http

log = logging.getLogger("graphrag.company_resolver")

__all__ = [
    "BRAND_ALIASES",
    "FINANCIAL_STOP_WORDS",
    "CompanyIndex",
    "CompanyMatch",
    "CompanyRecord",
    "CompanyResolver",
    "InMemoryResolver",
    "Resolution",
    "Resolver",
    "get_default_resolver",
    "load_index",
    "normalize_name",
    "parse_edgar_company_feed",
    "refresh_index",
    "set_default_resolver",
]

#: Kinds of company the resolver can return.
KIND_LISTED = "listed"                  # has a ticker in company_tickers.json
KIND_UNLISTED_FILER = "unlisted_filer"  # has a CIK (files with SEC), no ticker
KIND_PRIVATE_UNLISTED = "private_unlisted"  # SEC has no record of it at all

#: Common names that appear nowhere in the SEC conformed name. Each maps to a
#: ticker, and the company itself (CIK, legal name) still comes from the SEC
#: index -- an alias whose ticker is not in the index resolves to nothing.
#: Kept deliberately short: a brand is only listed here when the SEC name
#: cannot reach it (Google is filed as Alphabet) or the bare name is genuinely
#: contested in the index but overwhelmingly means one issuer (Meta).
BRAND_ALIASES: Mapping[str, str] = {
    "google": "GOOGL",
    "facebook": "META",
    "meta": "META",
    "jp morgan": "JPM",
}

#: Trailing tokens that are legal form, not identity. Stripped repeatedly, so
#: "AMAZON COM INC" -> "amazon" and "JPMORGAN CHASE & CO" -> "jpmorgan chase".
_SUFFIX_TOKENS = frozenset({
    "inc", "incorporated", "corp", "corporation", "co", "company", "ltd",
    "limited", "plc", "llc", "lp", "pbc", "sa", "nv", "ag", "se", "com", "and",
})
#: SEC appends state/form tags: "Rivian Automotive, Inc. / DE", "Foo Ltd/ADR".
_STATE_TAG = re.compile(r"\s*[/\\]\s*[a-z]{2,3}\s*[/\\]?\s*$")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def normalize_name(name: str) -> str:
    """Fold a company name to the form names are compared in.

    Lowercase ASCII, ``&`` as ``and``, punctuation as space, SEC state tags and
    trailing legal-form tokens removed, a leading "the" dropped. Never returns
    an empty string for a non-empty name: the last token always survives.
    """
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    text = text.lower().strip()
    while True:
        stripped = _STATE_TAG.sub("", text)
        if stripped == text:
            break
        text = stripped
    text = text.replace("&", " and ")
    tokens = _collapse_initials(_NON_ALNUM.sub(" ", text).split())
    if len(tokens) > 1 and tokens[0] == "the":
        tokens = tokens[1:]
    while len(tokens) > 1 and tokens[-1] in _SUFFIX_TOKENS:
        tokens.pop()
    return " ".join(tokens)


def _collapse_initials(tokens: list[str]) -> list[str]:
    """Join runs of single letters: "s a" -> "sa", "j p morgan" -> "jp morgan"."""
    out: list[str] = []
    run = ""
    for tok in tokens:
        if len(tok) == 1 and tok.isalpha():
            run += tok
            continue
        if run:
            out.append(run)
            run = ""
        out.append(tok)
    if run:
        out.append(run)
    return out


def _normalize_ticker(ticker: str) -> str:
    """SEC writes share classes with a hyphen (BRK-B); users type BRK.B."""
    return (ticker or "").strip().upper().replace(".", "-").lstrip("$")


@dataclass(frozen=True)
class CompanyRecord:
    """One company. ``cik`` is 10-digit zero-padded, or ``None`` if unknown."""

    cik: Optional[str]
    name: str
    tickers: tuple[str, ...] = ()
    kind: str = KIND_LISTED

    @property
    def ticker(self) -> Optional[str]:
        """Primary ticker: the first SEC lists, which is the most valuable class."""
        return self.tickers[0] if self.tickers else None


@dataclass(frozen=True)
class CompanyMatch:
    """A search hit. ``ticker`` is the class that matched, else the primary."""

    record: CompanyRecord
    match: str  # "ticker" | "prefix" | "fuzzy" | "edgar" | "unlisted"
    score: float
    ticker: Optional[str] = None

    @property
    def name(self) -> str:
        return self.record.name

    @property
    def cik(self) -> Optional[str]:
        return self.record.cik

    @property
    def kind(self) -> str:
        return self.record.kind

    def to_dict(self, status: str) -> dict[str, Any]:
        return {
            "ticker": self.ticker,
            "name": self.name,
            "cik": self.cik,
            "kind": self.kind,
            "match": self.match,
            "score": round(self.score, 3),
            "status": status,
        }


RESOLVED = "resolved"
AMBIGUOUS = "ambiguous"
NOT_FOUND = "not_found"


@dataclass(frozen=True)
class Resolution:
    """Outcome of resolving a name or a question to one company.

    ``resolved``: ``ticker`` is set; ``company`` is the SEC record, or ``None``
    for an explicit ``$TICKER`` the index does not carry (the user's intent is
    kept, nothing is invented about it). ``ambiguous``: ``candidates`` is the
    pick list and ``ticker`` is ``None`` -- the caller must ask, never choose.
    ``not_found``: no company named.
    """

    status: str
    company: Optional[CompanyRecord] = None
    candidates: tuple[CompanyRecord, ...] = ()
    ticker: Optional[str] = None
    matched: Optional[str] = None

    @property
    def kind(self) -> Optional[str]:
        return self.company.kind if self.company else None


_NOT_FOUND = Resolution(status=NOT_FOUND)

#: Words that are never a company on their own, even capitalised at the start
#: of a sentence. Upper-case, so they double as the ticker-token filter.
FINANCIAL_STOP_WORDS: frozenset[str] = frozenset({
    # Question / interrogative words
    "WHAT", "WHEN", "WHERE", "WHICH", "WHO", "WHOM", "WHY", "HOW",
    # Verbs / auxiliaries
    "CAN", "COULD", "DO", "DOES", "DID", "DONE", "WILL", "WOULD", "SHALL", "SHOULD",
    "MAY", "MIGHT", "MUST", "IS", "ARE", "WAS", "WERE", "BE", "BEEN", "BEING",
    "HAVE", "HAS", "HAD", "HAVING", "GET", "GOT", "TELL", "SHOW", "GIVE", "FIND",
    "COMPARE", "EXPLAIN", "DESCRIBE", "SUMMARIZE", "SUMMARISE", "ANALYZE",
    "ANALYSE", "LIST", "PLEASE", "ASK", "LOOK", "WHATS", "HOWS",
    # Articles / pronouns / conjunctions / prepositions
    "THE", "A", "AN", "AND", "OR", "BUT", "IF", "THEN", "ELSE", "SO", "FOR", "NOR",
    "YET", "IN", "ON", "AT", "TO", "OF", "BY", "FROM", "WITH", "WITHOUT", "ABOUT",
    "AGAINST", "BETWEEN", "INTO", "THROUGH", "DURING", "BEFORE", "AFTER", "ABOVE",
    "BELOW", "UNDER", "OVER", "UP", "DOWN", "OFF", "OUT", "NEAR", "ALL", "ANY",
    "BOTH", "EACH", "FEW", "MORE", "MOST", "OTHER", "SOME", "SUCH", "NO", "NOT",
    "ONLY", "OWN", "SAME", "THAN", "TOO", "VERY", "JUST", "ALSO", "NOW", "HERE",
    "THERE", "THIS", "THAT", "THESE", "THOSE", "I", "ME", "MY", "YOU", "YOUR",
    "HE", "HIM", "HIS", "SHE", "HER", "IT", "ITS", "WE", "US", "OUR", "THEY", "THEM", "THEIR",
    "FIRST", "SECOND", "THIRD", "FOURTH", "LAST", "NEXT", "NEW", "OLD",
    # SEC / Financial / Accounting acronyms & terms
    "FY", "SEC", "CEO", "CFO", "COO", "CTO", "CIO", "USD", "EUR", "GBP", "JPY",
    "CAD", "AUD", "GAAP", "EPS", "EBIT", "EBITDA", "CAGR", "PE", "PB", "ROE",
    "ROA", "ROIC", "DCF", "WACC", "IRR", "NPV", "IPO", "NAV", "AUM", "RAG",
    "LLM", "AI", "API", "ML", "NLP", "CPU", "GPU", "TPU",
    "Q1", "Q2", "Q3", "Q4", "H1", "H2", "K", "Q", "YOY", "MOM", "QOQ", "TTM",
    "ITEM", "NOTE", "FORM", "RISK", "RISKS", "COST", "COSTS", "DEBT", "CASH",
    "TAX", "TAXES", "NET", "GROSS", "TOTAL", "FLOW", "FLOWS", "SHARE", "SHARES",
    "GROWTH", "MARGIN", "INCOME", "PROFIT", "LOSS", "REPORT", "FILING", "YEAR",
    "ANNUAL", "LATEST", "PRICE", "VALUE", "BREAK", "SALES", "REVENUE",
    "TOP", "LINE", "SEGMENT", "EVENT", "CHUNK", "TABLE", "DATA", "CORPUS",
    "JP",
    # Market-level vocabulary: "stock" cues a company name, so without these
    # "the stock market" resolved to a SPAC called Market Technology Acquisition.
    "MARKET", "MARKETS", "ECONOMY",
})

_POSSESSIVE_RE = re.compile(r"['’]s\b")
_CASHTAG_RE = re.compile(r"\$([A-Za-z]{1,5}(?:[.\-][A-Za-z]{1,2})?)\b")
_TOKEN_RE = re.compile(r"[A-Za-z0-9]+|&")
#: "8-Ks", "10-Qs": a plural form type. Tokenised as "8" + "Ks", the "Ks" would
#: name KS Bancorp.
FORM_PLURAL_RE = re.compile(r"\b(\d{1,2})-([KQkq])s\b")
_TICKER_TOKEN_RE = re.compile(r"^[A-Z]{2,5}$")
#: Longest company name, in tokens, the prose scan will try to match.
_MAX_NAME_TOKENS = 6


def _is_capitalized(token: str) -> bool:
    return token[:1].isupper()


_CUE_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9&\-]*")
#: "what does (the) X do", with X one word; also make / sell / offer.
_DOES_DO_RE = re.compile(
    r"\b(?:do(?:es|ea|se|s)|did)\s+(?:the\s+)?(?:[a-z]+\s+)?(?P<name>[a-z][a-z0-9&\-]{2,})\s+"
    r"(?:do|make|sell|offer|build|own)\b"
)
#: "tell me about X", "info on X", "who is X": a profile request names its subject
#: right after the cue. ("doea" above is the same hurry: a typo must not turn a
#: company question into "which company?".)
_PROFILE_CUE_RE = re.compile(
    r"\b(?:tell\s+me\s+about|(?:some\s+|basic\s+)?(?:info|information|details)\s+(?:on|about)|"
    r"who\s+(?:is|are))\s+(?:the\s+)?(?:company\s+|firm\s+)?(?P<name>[a-z][a-z0-9&\-]{2,})\b"
)
#: "what is X" where X is the whole question: nothing else is being asked about, so X is
#: the subject. Anchored at both ends -- "what is the gap between..." stays prose.
_WHAT_IS_RE = re.compile(
    r"^\s*what(?:'s|\u2019s|s)?(?:\s+(?:is|are))?\s+(?:company\s+|firm\s+)?"
    r"(?P<name>[a-z][a-z0-9&\-]{2,})\s*[?.!]*\s*$"
)
#: "is X listed / public / traded": the tail says X is a company.
_IS_LISTED_RE = re.compile(
    r"\bis\s+(?:the\s+)?(?P<name>[a-z][a-z0-9&\-]{2,})\s+(?:a\s+)?"
    r"(?:listed|public|publicly|traded)\b"
)
#: Plural role nouns that SEC also uses as the first word of a name ("Investors
#: Title Co"). "who are the investors in apple" asks about Apple's investors; the
#: profile cue must not read the noun itself as the company.
_ROLE_NOUNS = frozenset({
    "investors", "shareholders", "stockholders", "holders", "owners", "competitors",
    "customers", "suppliers", "partners", "executives", "directors", "officers",
    "employees", "subsidiaries", "analysts", "lenders", "underwriters", "insiders",
})
_COMPANY_WORDS = frozenset({"company", "firm", "issuer", "corporation", "corp", "startup",
                            "business", "stock", "shares", "ticker"})


def _edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _typo_distance(a: str, b: str) -> int:
    """Edit distance where swapping two neighbouring letters costs one ("rivain")."""
    d = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) + 1):
        d[i][0] = i
    for j in range(len(b) + 1):
        d[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            cost = a[i - 1] != b[j - 1]
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[-1][-1]


#: "invest in X", "buy X stock", "X shares": the sentence treats X as a company.
_INVEST_CUE_RE = re.compile(
    r"\b(?:invest(?:ing)?\s+in|buy(?:ing)?|sell(?:ing)?)\s+(?P<name>[a-z][a-z0-9&\-]{2,})\b"
    r"|\b(?:investors?|shareholders?|stockholders?|holders?|owners?)\s+(?:in|of)\s+(?:the\s+)?"
    r"(?P<of>[a-z][a-z0-9&\-]{2,})\b"
    r"|\b(?P<held>[a-z][a-z0-9&\-]{2,})\s+(?:stock|shares)\b"
)
#: Kinds of stock and things people invest in that are also words in SEC names.
_NOT_A_HOLDING = frozenset({
    "bank", "bonds", "capital", "common", "crypto", "dividend", "energy", "gold", "growth",
    "oil", "outstanding", "penny", "preferred", "restricted", "tech", "treasury", "value",
})


#: A misspelt name is only matched to an issuer this prominent (SEC's market-cap
#: order). Typo tolerance on the long tail would turn ordinary words into SPACs.
_TYPO_MAX_RANK = 2500
_TYPO_MIN_LENGTH = 5


def _is_company_word(word: str) -> bool:
    """"company", or a typo of it ("comapny", "compnay"), or another company noun."""
    w = word.lower()
    return w in _COMPANY_WORDS or (len(w) >= 6 and _edit_distance(w, "company") <= 2)


def _match(record: CompanyRecord, match: str, score: float, ticker: Optional[str] = None) -> CompanyMatch:
    return CompanyMatch(record=record, match=match, score=score, ticker=ticker or record.ticker)


#: Words that open a question; a capitalised one is not part of a name.
_LEADING_WORDS = frozenset({
    "what", "which", "who", "how", "when", "where", "why", "is", "are", "was", "were",
    "does", "did", "do", "tell", "show", "list", "compare", "give", "describe", "explain",
})


#: Words a company name ends in: legal forms plus the common corporate nouns
#: ("Holdings", "Group") that make a capitalised run read as a company name.
_NAME_END_WORDS = (_SUFFIX_TOKENS - {"and", "com"}) | frozenset({
    "holding", "holdings", "group", "industries", "technologies", "systems",
    "enterprises", "partners", "ventures", "dynamics", "labs",
})


#: Given names common enough that "<name> <Capitalised word>" is read as a
#: person ("Tim Cook"), not as the one-word company of the same name (TIM S.A.).
_GIVEN_NAMES: frozenset[str] = frozenset({
    "adam", "alex", "amy", "andy", "anne", "anthony", "ben", "bill", "brian", "carl", "charles", "chris",
    "dan", "daniel", "dara", "dave", "david", "don", "donald", "doug", "elon", "emma", "eric", "frank",
    "gary", "george", "ginni", "greg", "howard", "james", "jamie", "jane", "jason", "jeff", "jensen",
    "jeremy", "jerry", "jim", "joe", "john", "jonathan", "joseph", "julie", "karen", "ken", "kenneth",
    "kevin", "larry", "laura", "linda", "lisa", "lloyd", "mark", "mary", "matt", "michael", "mike", "nick",
    "patrick", "paul", "peter", "phil", "philip", "ray", "richard", "rick", "robert", "roger", "ron",
    "ryan", "safra", "sam", "sarah", "satya", "scott", "sergey", "steve", "steven", "stephen", "sundar",
    "susan", "thomas", "tim", "tom", "tony", "walter", "warren", "william",
})


def _is_person_name(tokens: list[str], start: int, n: int) -> bool:
    """Whether a one-token match is the first name of "<Given> <Surname>".

    "Which 8-K concerns the transition of Tim Cook?" names no company, but
    "Tim" is an exact match for TIM S.A. Answering for it is answering about an
    unrelated issuer, so the match is dropped and the question is not resolved
    (AMBIGUOUS: "please name a company"). Only one-token matches are dropped: a
    two-token company ("Jack Henry") is matched whole, longest first, before
    this is asked.
    """
    if n != 1 or start + 1 >= len(tokens):
        return False
    first, last = tokens[start], tokens[start + 1]
    return (
        first.lower() in _GIVEN_NAMES
        and _is_capitalized(first)
        and _is_capitalized(last)
        and last.isalpha()
        and len(last) >= 3
        and last.lower() not in _NAME_END_WORDS
        and last.upper() not in FINANCIAL_STOP_WORDS
    )


def _inside_other_name(tokens: list[str], start: int, n: int, norm: str) -> bool:
    """Whether ``tokens[start:start+n]`` is part of a longer name of another company.

    "Quantum Banana Corp": "Quantum" is a whole name in SEC's list (Quantum
    Corp), but the text names a company running on to a legal-form word, and
    that whole name normalises to something else. Matching the first word
    would answer for a different issuer. A run that ends in the matched name's
    own legal form ("Fox Corp", "Apple Inc") normalises to the same name.
    """
    lo, hi = start, start + n
    while lo > 0 and _is_capitalized(tokens[lo - 1]) and tokens[lo - 1].lower() not in _LEADING_WORDS:
        lo -= 1
    while hi < len(tokens) and _is_capitalized(tokens[hi]):
        hi += 1
    if (lo, hi) == (start, start + n):
        return False
    run = tokens[lo:hi]
    if not any(t.lower() in _NAME_END_WORDS for t in run[1:]):
        return False
    return normalize_name(" ".join(run)) != norm


class CompanyIndex:
    """In-memory view of ``company_tickers.json``. Pure: no I/O after build."""

    #: Fuzzy hits below this similarity are noise, not typos.
    FUZZY_THRESHOLD = 0.75
    #: Shorter queries are prefixes being typed, not misspellings.
    FUZZY_MIN_LENGTH = 3

    def __init__(self, records: Iterable[CompanyRecord]) -> None:
        #: Prominence order: SEC lists the file by market cap, largest first.
        self.records: tuple[CompanyRecord, ...] = tuple(records)
        self._rank = {r.cik: i for i, r in enumerate(self.records)}
        self._by_ticker: dict[str, CompanyRecord] = {}
        self._norm: list[tuple[str, CompanyRecord]] = []
        #: normalised full name -> records; normalised leading words -> records.
        self._exact: dict[str, list[CompanyRecord]] = {}
        self._prefix: dict[str, list[CompanyRecord]] = {}
        for record in self.records:
            for ticker in record.tickers:
                self._by_ticker.setdefault(ticker, record)
            norm = normalize_name(record.name)
            self._norm.append((norm, record))
            self._exact.setdefault(norm, []).append(record)
            words = norm.split()
            for k in range(1, len(words)):
                bucket = self._prefix.setdefault(" ".join(words[:k]), [])
                if not bucket or bucket[-1] is not record:
                    bucket.append(record)
        for alias, ticker in BRAND_ALIASES.items():
            record = self._by_ticker.get(ticker)
            if record is not None:
                self._exact[alias] = [record]

    @classmethod
    def from_sec_payload(cls, payload: Mapping[str, Any]) -> "CompanyIndex":
        """Build from the parsed ``company_tickers.json`` object.

        SEC lists one row per *ticker*; GOOGL and GOOG are two rows with one
        CIK. Rows are grouped by CIK, keeping the order SEC gives (the first
        ticker seen is the primary class).
        """
        rows = payload.values() if isinstance(payload, Mapping) else payload
        by_cik: dict[str, tuple[str, list[str]]] = {}
        for row in rows:
            try:
                cik = str(int(row["cik_str"])).zfill(10)
            except (KeyError, TypeError, ValueError):
                continue
            ticker = _normalize_ticker(str(row.get("ticker") or ""))
            title = str(row.get("title") or "").strip()
            if not ticker or not title:
                continue
            entry = by_cik.setdefault(cik, (title, []))
            if ticker not in entry[1]:
                entry[1].append(ticker)
        return cls(
            CompanyRecord(cik=cik, name=title, tickers=tuple(tickers))
            for cik, (title, tickers) in by_cik.items()
        )

    def __len__(self) -> int:
        return len(self.records)

    def lookup_ticker(self, ticker: str) -> Optional[CompanyRecord]:
        return self._by_ticker.get(_normalize_ticker(ticker))

    def lookup_cik(self, cik: str) -> Optional[CompanyRecord]:
        try:
            key = str(int(cik)).zfill(10)
        except (TypeError, ValueError):
            return None
        rank = self._rank.get(key)
        return self.records[rank] if rank is not None else None

    def search(self, query: str, limit: int = 10) -> list[CompanyMatch]:
        """Rank exact ticker, then name prefix, then fuzzy. One row per CIK."""
        q_norm = normalize_name(query)
        q_ticker = _normalize_ticker(query)
        if not q_norm and not q_ticker:
            return []

        results: list[CompanyMatch] = []
        seen: set[Optional[str]] = set()

        def add(m: CompanyMatch) -> None:
            if m.cik not in seen:
                seen.add(m.cik)
                results.append(m)

        # 1. Exact ticker (any share class).
        exact = self._by_ticker.get(q_ticker)
        if exact is not None:
            add(_match(exact, "ticker", 1.0, ticker=q_ticker))

        # 2. Name prefix, plus brand aliases, in prominence order.
        if q_norm:
            prefix: list[CompanyRecord] = []
            for alias, ticker in BRAND_ALIASES.items():
                record = self._by_ticker.get(ticker)
                if record is not None and alias.startswith(q_norm):
                    prefix.append(record)
            prefix.extend(r for n, r in self._norm if n.startswith(q_norm))
            for record in sorted(prefix, key=lambda r: self._rank[r.cik]):
                add(_match(record, "prefix", 0.9))

        # 3. Fuzzy: typos and mid-name words, best score first.
        if len(q_norm) >= self.FUZZY_MIN_LENGTH and len(results) < limit:
            fuzzy: list[tuple[float, int, CompanyRecord]] = []
            q_padded = f" {q_norm} "
            for name, record in self._norm:
                if record.cik in seen:
                    continue
                if q_padded in f" {name} ":
                    score = 0.85  # a whole word of the name, not its start
                else:
                    sm = SequenceMatcher(None, q_norm, name)
                    if sm.real_quick_ratio() < self.FUZZY_THRESHOLD or sm.quick_ratio() < self.FUZZY_THRESHOLD:
                        continue
                    score = sm.ratio()
                    if score < self.FUZZY_THRESHOLD:
                        continue
                fuzzy.append((score, self._rank[record.cik], record))
            fuzzy.sort(key=lambda item: (-item[0], item[1]))
            for score, _, record in fuzzy:
                add(_match(record, "fuzzy", score))

        return results[:limit]

    def resolve_name(self, name: str) -> Resolution:
        """Resolve a name typed on purpose (a search box, an API argument).

        A ticker, an exact name, or a name prefix shared by exactly one
        company resolves; a prefix shared by several is a pick list.
        """
        if not isinstance(name, str) or not name.strip():
            return _NOT_FOUND
        record = self.lookup_ticker(name)
        if record is not None:
            return Resolution(RESOLVED, record, ticker=_normalize_ticker(name), matched=name.strip())
        norm = normalize_name(name)
        records = self._exact.get(norm) or self._prefix.get(norm) or []
        return self._outcome(records, name.strip())

    def find_in_text(self, text: str) -> Resolution:
        """Find the company a question is about. Never guesses.

        Order: ``$TICKER``; a company name (longest span first; among spans
        of one length, a whole name before a name prefix, then the more
        prominent issuer -- so "Tim Cook ... Apple" is about Apple, not a
        company whose name starts with "Tim"); a bare upper-case word that is
        a real ticker; and only then, if every name found was contested, a
        pick list.

        A one-word name must be capitalised ("Tesla", "TESLA"): the SEC list
        holds companies called Fox, Target and Visa, so lowercase prose words
        are not names. Multi-word names match in any case ("jp morgan").
        """
        if not isinstance(text, str) or not text.strip():
            return _NOT_FOUND

        cashtag = _CASHTAG_RE.search(text)
        if cashtag:
            ticker = _normalize_ticker(cashtag.group(1))
            return Resolution(RESOLVED, self._by_ticker.get(ticker), ticker=ticker, matched=cashtag.group(0))

        tokens = _TOKEN_RE.findall(_POSSESSIVE_RE.sub("", FORM_PLURAL_RE.sub(r"\1-\2", text)))
        stop = [t.upper() in FINANCIAL_STOP_WORDS for t in tokens]
        contested: Optional[Resolution] = None
        for n in range(min(_MAX_NAME_TOKENS, len(tokens)), 0, -1):
            found: list[tuple[int, int, Resolution]] = []
            for start in range(len(tokens) - n + 1):
                span = tokens[start:start + n]
                span_stop = stop[start:start + n]
                if all(span_stop):
                    continue
                any_caps = any(_is_capitalized(t) for t in span)
                if n == 1 and not any_caps:
                    continue
                norm = normalize_name(" ".join(span))
                records = self._exact.get(norm)
                whole = bool(records)
                if not records and any_caps:
                    records = self._prefix.get(norm)
                if not records:
                    continue
                outcome = self._outcome(records, " ".join(span))
                if outcome.status == RESOLVED and _inside_other_name(tokens, start, n, norm):
                    continue
                if outcome.status == RESOLVED and _is_person_name(tokens, start, n):
                    continue
                if outcome.status == RESOLVED:
                    rank = self._rank.get(outcome.company.cik, len(self._rank))
                    found.append((0 if whole else 1, rank, outcome))
                elif contested is None:
                    contested = outcome
            if found:
                return min(found, key=lambda item: (item[0], item[1]))[2]

        for token in tokens:
            if _TICKER_TOKEN_RE.match(token) and token not in FINANCIAL_STOP_WORDS:
                record = self._by_ticker.get(token)
                if record is not None:
                    return Resolution(RESOLVED, record, ticker=token, matched=token)

        if contested is None:
            cued = self._lowercase_cued(text)
            if cued is not None:
                return cued
        return contested or _NOT_FOUND

    def _lowercase_cued(self, text: str) -> Optional[Resolution]:
        """A lowercase one-word name the sentence itself marks as a company.

        Lowercase one-word names are skipped above because SEC lists companies
        called Gap, Target and Visa. People still type "what does the company
        anthropic do". So a lowercase word counts only when the sentence treats
        it as a company, never on the word alone:

        * a possessive -- "anthropic's revenue";
        * right after a company word -- "the company anthropic", "the firm
          anthropic", typos of "company" included;
        * the subject of "does … do / make / sell" -- "what does anthropic do";
        * the whole of "what is X" -- "what is netflix".

        * what is bought or held -- "invest in apple", "apple stock". Only a
          prominent issuer's name counts, with no typo tolerance.

        It must also name exactly one company (whole name, else a unique name
        prefix). "What is the gap between…" has no cue and stays prose.
        """
        words = [(m.group(0), m.start(), m.end()) for m in _CUE_WORD_RE.finditer(text)]
        for i, (word, _start, end) in enumerate(words):
            if (not word.islower() or len(word) < 3 or word.upper() in FINANCIAL_STOP_WORDS
                    or word in _ROLE_NOUNS):
                continue
            possessive = bool(_POSSESSIVE_RE.match(text, end))
            before = [w for w, _, _ in words[max(0, i - 2):i] if w.lower() not in ("the", "a", "an")]
            after_company_word = bool(before) and _is_company_word(before[-1])
            does_do = bool(_DOES_DO_RE.search(text)) and _DOES_DO_RE.search(text).group("name") == word
            profile = any(m.group("name") == word
                          for r in (_PROFILE_CUE_RE, _IS_LISTED_RE, _WHAT_IS_RE) for m in r.finditer(text))
            if not (possessive or after_company_word or does_do or profile):
                invested = self._invested(word, text)
                if invested is not None:
                    return invested
                continue
            norm = normalize_name(word)
            records = self._exact.get(norm) or self._prefix.get(norm) or []
            outcome = self._outcome(records, word)
            if outcome.status == RESOLVED:
                return outcome
            if not records:
                outcome = self._typo_outcome(norm, word)
                if outcome is not None:
                    return outcome
        return None

    def _invested(self, word: str, text: str) -> Optional[Resolution]:
        """The prominent issuer an investment phrase names by *word*, if exactly one."""
        if word in _NOT_A_HOLDING or not any(
                word in (m.group("name"), m.group("held"), m.group("of")) for m in _INVEST_CUE_RE.finditer(text)):
            return None
        norm = normalize_name(word)
        records = [r for r in (self._exact.get(norm) or self._prefix.get(norm) or [])
                   if self._rank.get(r.cik, len(self._rank)) < _TYPO_MAX_RANK]
        outcome = self._outcome(records, word)
        return outcome if outcome.status == RESOLVED else None

    def _typo_outcome(self, norm: str, word: str) -> Optional[Resolution]:
        """A cued word one slip away from exactly one prominent issuer's first word.

        "what does the palintir do" is Palantir. Only the cue words above reach
        this, the first letter must agree, and the near-miss must be a single
        name (not "lender" for two different "Lender…" issuers) held by a
        prominent issuer, so a typo can never pick a company by luck.
        """
        if len(norm) < _TYPO_MIN_LENGTH or " " in norm:
            return None
        limit = 1 if len(norm) < 7 else 2
        near: set[str] = set()
        for token in self._first_words():
            if token[0] != norm[0] or abs(len(token) - len(norm)) > 1:
                continue
            if _typo_distance(norm, token) <= limit:
                near.add(token)
        if len(near) != 1:
            return None
        (token,) = near
        records = [r for r in (self._exact.get(token) or self._prefix.get(token) or [])
                   if self._rank.get(r.cik, len(self._rank)) < _TYPO_MAX_RANK]
        outcome = self._outcome(records, word)
        return outcome if outcome.status == RESOLVED else None

    def _first_words(self) -> list[str]:
        cached = getattr(self, "_first_word_cache", None)
        if cached is None:
            cached = sorted({n.split()[0] for n, r in self._norm
                             if n and self._rank.get(r.cik, len(self._rank)) < _TYPO_MAX_RANK}
                            | {a for a in BRAND_ALIASES if " " not in a})
            self._first_word_cache = cached
        return cached

    def _outcome(self, records: list[CompanyRecord], matched: str, limit: int = 10) -> Resolution:
        unique = list({r.cik: r for r in records}.values())
        if not unique:
            return _NOT_FOUND
        if len(unique) == 1:
            return Resolution(RESOLVED, unique[0], ticker=unique[0].ticker, matched=matched)
        unique.sort(key=lambda r: self._rank.get(r.cik, len(self._rank)))
        return Resolution(AMBIGUOUS, candidates=tuple(unique[:limit]), matched=matched)


# ── index lifecycle ──────────────────────────────────────────────────────────

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
#: Refresh at most once a day: SEC regenerates the file daily.
INDEX_MAX_AGE_SECONDS = 24 * 60 * 60
#: Snapshot shipped with the package, used only until the first download lands.
SEED_PATH = Path(__file__).resolve().parent / "company_tickers_seed.json.gz"

_refresh_lock = threading.Lock()


def _parse_payload(raw: bytes) -> CompanyIndex:
    """Decode and validate a downloaded or on-disk index. Raises on garbage."""
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, Mapping):
        raise ValueError("company_tickers.json is not an object")
    index = CompanyIndex.from_sec_payload(payload)
    if len(index) == 0:
        raise ValueError("company_tickers.json holds no usable rows")
    return index


def refresh_index(
    path: Path | str,
    *,
    fetch: Callable[[], bytes],
    max_age: float = INDEX_MAX_AGE_SECONDS,
    now: Optional[float] = None,
) -> bool:
    """Download the index if it is missing or older than ``max_age``.

    Returns ``True`` only when a new index was written. The payload is
    validated *before* it touches disk, written to a ``.tmp`` sibling, fsynced,
    then ``os.replace``-d over the old file -- so readers see the old index or
    the new one, never half of either, and a rate-limit page or a network
    error leaves yesterday's index in place.
    """
    path = Path(path)
    now = time.time() if now is None else now
    with _refresh_lock:
        try:
            if now - path.stat().st_mtime < max_age:
                return False
        except FileNotFoundError:
            pass

        try:
            raw = fetch()
            _parse_payload(raw)
        except Exception as exc:  # network, HTTP, JSON, empty: keep what we have
            log.warning("company index refresh failed: %s", exc)
            return False

        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            with open(tmp, "wb") as fh:
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        log.info("company index refreshed: %s", path)
        return True


def load_index_with_source(
    path: Path | str, *, seed_path: Path | str | None = SEED_PATH
) -> tuple[CompanyIndex, str]:
    """Like :func:`load_index`, also saying where the index came from.

    The source is ``"cache"`` (the downloaded file), ``"seed"`` (the shipped
    snapshot) or ``"empty"`` (neither could be read).
    """
    for candidate, source in ((path, "cache"), (seed_path, "seed")):
        if candidate is None:
            continue
        try:
            return _parse_payload(Path(candidate).read_bytes()), source
        except FileNotFoundError:
            continue
        except Exception as exc:
            log.warning("company index %s unreadable: %s", candidate, exc)
    return CompanyIndex(()), "empty"


def load_index(path: Path | str, *, seed_path: Path | str | None = SEED_PATH) -> CompanyIndex:
    """Load the downloaded index, else the shipped seed, else an empty index."""
    return load_index_with_source(path, seed_path=seed_path)[0]


# ── EDGAR company search (registrants with no ticker) ────────────────────────

EDGAR_COMPANY_SEARCH_URL = "https://www.sec.gov/cgi-bin/browse-edgar"
#: Search runs on a request path; the Tier-1 socket cap applies.
EDGAR_TIMEOUT_SECONDS = 2.0
INDEX_DOWNLOAD_TIMEOUT_SECONDS = 30.0


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_edgar_company_feed(raw: bytes) -> list[CompanyRecord]:
    """Parse a ``browse-edgar?action=getcompany&output=atom`` response.

    EDGAR answers in one of three shapes, all handled here: several matches
    (one ``<entry>`` per company, ``<company-info><name>``), exactly one match
    (a feed-level ``<company-info><conformed-name>``, entries are filings), or
    none (no ``<company-info>`` at all). Only ``<company-info>`` blocks are
    read, so the feed's own ``<author><name>`` is never mistaken for a company.
    Raises ``ValueError`` for anything that is not such a feed.
    """
    if b"<!DOCTYPE" in raw[:2048].upper():
        raise ValueError("EDGAR feed carries a DOCTYPE; refusing to parse")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError(f"EDGAR response is not XML: {exc}") from exc
    if _local(root.tag) != "feed":
        raise ValueError(f"EDGAR response is not an Atom feed: <{_local(root.tag)}>")

    records: dict[str, CompanyRecord] = {}
    for info in root.iter():
        if _local(info.tag) != "company-info":
            continue
        fields = {_local(child.tag): (child.text or "").strip() for child in info}
        name = fields.get("conformed-name") or fields.get("name") or ""
        try:
            cik = str(int(fields.get("cik", ""))).zfill(10)
        except ValueError:
            continue
        if name and cik not in records:
            records[cik] = CompanyRecord(cik=cik, name=name, kind=KIND_UNLISTED_FILER)
    return list(records.values())


def fetch_sec_tickers() -> bytes:
    """Download ``company_tickers.json`` (decompressed bytes)."""
    return sec_http.sec_get(SEC_TICKERS_URL, INDEX_DOWNLOAD_TIMEOUT_SECONDS)


def fetch_edgar_company_search(name: str) -> bytes:
    """Ask EDGAR's company search for registrants whose name starts with ``name``."""
    query = urllib.parse.urlencode({
        "action": "getcompany", "company": name, "type": "", "dateb": "",
        "owner": "include", "count": "40", "output": "atom",
    })
    return sec_http.sec_get(f"{EDGAR_COMPANY_SEARCH_URL}?{query}", EDGAR_TIMEOUT_SECONDS)


# ── the resolver ─────────────────────────────────────────────────────────────

def default_index_path() -> Path:
    from .config import FINGRAPH_DATA_DIR

    return FINGRAPH_DATA_DIR / "sec" / "company_tickers.json"


@runtime_checkable
class Resolver(Protocol):
    """What routing needs from a company directory: the port both adapters meet.

    Routing and scope code is typed against this, never against SEC. The
    adapters are :class:`CompanyResolver` (SEC's ``company_tickers.json`` and
    EDGAR) and :class:`InMemoryResolver` (a fixed list of records, no I/O).
    """

    @property
    def index(self) -> "CompanyIndex": ...

    def find_in_text(self, text: str) -> "Resolution": ...

    def resolve(self, name: str) -> "Resolution": ...

    def search(self, query: str, limit: int = 10) -> "list[CompanyMatch]": ...


class CompanyResolver:
    """The SEC adapter: index-backed resolution with EDGAR fallback and a daily refresh.

    Pass ``index`` to pin an in-memory index (tests); otherwise the index is
    read from ``index_path`` (falling back to the seed) and re-read whenever
    the file's mtime changes, so a refresh is picked up without a restart.
    """

    #: EDGAR answers are cached: typeahead must not hammer SEC (10 req/s cap).
    EDGAR_CACHE_TTL = 3600.0
    EDGAR_CACHE_SIZE = 256

    def __init__(
        self,
        index_path: Path | str | None = None,
        *,
        index: Optional[CompanyIndex] = None,
        seed_path: Path | str | None = SEED_PATH,
        fetch_index: Callable[[], bytes] = fetch_sec_tickers,
        edgar_fetch: Callable[[str], bytes] = fetch_edgar_company_search,
        max_age: float = INDEX_MAX_AGE_SECONDS,
    ) -> None:
        self._pinned = index
        self.index_path = Path(index_path) if index_path else default_index_path()
        self.seed_path = seed_path
        self._fetch_index = fetch_index
        self._edgar_fetch = edgar_fetch
        self.max_age = max_age
        self._lock = threading.Lock()
        self._loaded: Optional[CompanyIndex] = None
        self._loaded_source = "empty"
        self._loaded_mtime: Optional[float] = None
        self._refreshing = False
        self._edgar_cache: "dict[str, tuple[float, list[CompanyRecord]]]" = {}

    # -- index ---------------------------------------------------------------

    @property
    def index(self) -> CompanyIndex:
        if self._pinned is not None:
            return self._pinned
        try:
            mtime: Optional[float] = self.index_path.stat().st_mtime
        except OSError:
            mtime = None
        with self._lock:
            if self._loaded is None or mtime != self._loaded_mtime:
                self._loaded, self._loaded_source = load_index_with_source(
                    self.index_path, seed_path=self.seed_path)
                self._loaded_mtime = mtime
            return self._loaded

    def refresh(self, *, background: bool = True) -> Optional[threading.Thread]:
        """Download the index if it is over a day old. Single-flight."""
        if self._pinned is not None:
            return None
        try:
            if time.time() - self.index_path.stat().st_mtime < self.max_age:
                return None  # fresh: the common case, no thread
        except OSError:
            pass
        with self._lock:
            if self._refreshing:
                return None
            self._refreshing = True

        def run() -> None:
            try:
                refresh_index(self.index_path, fetch=self._fetch_index, max_age=self.max_age)
            finally:
                with self._lock:
                    self._refreshing = False

        if not background:
            run()
            return None
        thread = threading.Thread(target=run, name="company-index-refresh", daemon=True)
        thread.start()
        return thread

    # -- queries -------------------------------------------------------------

    def find_in_text(self, text: str) -> Resolution:
        """Offline: the router's question. Never calls EDGAR."""
        return self.index.find_in_text(text)

    def resolve(self, name: str) -> Resolution:
        """Index, then EDGAR, then ``private_unlisted``.

        An EDGAR failure is ``not_found``: an outage is not evidence that a
        company is private.
        """
        index = self.index
        res = index.resolve_name(name)
        if res.status != NOT_FOUND or not isinstance(name, str) or not name.strip():
            return res
        try:
            records = self._edgar(name)
        except Exception as exc:
            log.warning("EDGAR company lookup failed for %r: %s", name, exc)
            return _NOT_FOUND
        if not records:
            return Resolution(RESOLVED, self._private(name), matched=name.strip())
        norm = normalize_name(name)
        exact = [r for r in records if normalize_name(r.name) == norm]
        pool = exact or records
        if len(pool) == 1:
            record = pool[0]
            return Resolution(RESOLVED, record, ticker=record.ticker, matched=name.strip())
        return Resolution(AMBIGUOUS, candidates=tuple(pool[:10]), matched=name.strip())

    def search(self, query: str, limit: int = 10) -> list[CompanyMatch]:
        """Index search; with no index hit, EDGAR; with no EDGAR hit, private."""
        hits = self.index.search(query, limit=limit)
        if hits or not isinstance(query, str) or len(query.strip()) < 3:
            return hits
        try:
            records = self._edgar(query)
        except Exception as exc:
            log.warning("EDGAR company search failed for %r: %s", query, exc)
            return []
        if not records:
            return [_match(self._private(query), "unlisted", 0.0)]
        return [_match(r, "edgar", 0.5) for r in records[:limit]]

    def coverage(self, tickers: Iterable[str] = ()) -> dict[str, Any]:
        """What the registry holds, where it came from, and how *tickers* resolve.

        Offline: tickers are looked up in the index only, never EDGAR. A
        ticker the SEC registry does not list is ``not_found``; a listed one
        carries its canonical 10-digit CIK whether or not any filing for it is
        in the graph.
        """
        index = self.index
        if self._pinned is not None:
            source = "pinned"
        else:
            with self._lock:
                source = self._loaded_source
        age: Optional[float] = None
        if source == "cache":
            try:
                age = max(0.0, time.time() - self.index_path.stat().st_mtime)
            except OSError:
                age = None
        checks = []
        for raw in tickers:
            record = index.lookup_ticker(raw)
            checks.append({
                "query": raw,
                "status": RESOLVED if record is not None else NOT_FOUND,
                "ticker": _normalize_ticker(raw) if record is not None else None,
                "cik": record.cik if record is not None else None,
                "name": record.name if record is not None else None,
            })
        return {
            "source": source,
            "companies": len(index),
            "tickers": sum(len(r.tickers) for r in index.records),
            "cache_age_seconds": age,
            "stale": source != "pinned" and (age is None or age >= self.max_age),
            "max_age_seconds": self.max_age,
            "checks": checks,
        }

    # -- helpers -------------------------------------------------------------

    @staticmethod
    def _private(name: str) -> CompanyRecord:
        return CompanyRecord(cik=None, name=name.strip(), kind=KIND_PRIVATE_UNLISTED)

    def _edgar(self, name: str) -> list[CompanyRecord]:
        key = normalize_name(name)
        now = time.monotonic()
        with self._lock:
            cached = self._edgar_cache.get(key)
            if cached and now - cached[0] < self.EDGAR_CACHE_TTL:
                return cached[1]
        records = parse_edgar_company_feed(self._edgar_fetch(name.strip()))
        # A registrant EDGAR knows that also has a ticker is a listed company.
        index = self.index
        records = [index.lookup_cik(r.cik) or r for r in records]
        with self._lock:
            if len(self._edgar_cache) >= self.EDGAR_CACHE_SIZE:
                self._edgar_cache.pop(next(iter(self._edgar_cache)))
            self._edgar_cache[key] = (now, records)
        return records


class InMemoryResolver(CompanyResolver):
    """The in-memory adapter: a fixed list of records, never any I/O.

    A name the records do not hold resolves as ``private_unlisted`` without
    asking EDGAR, so a test (or an offline tool) gets the same answers on
    every machine and cannot reach the network by mistake.
    """

    def __init__(self, records: Iterable[CompanyRecord]) -> None:
        super().__init__(index=CompanyIndex(records))

    def _edgar(self, name: str) -> list[CompanyRecord]:
        return []


_default_resolver: Optional[CompanyResolver] = None
_default_lock = threading.Lock()


def get_default_resolver() -> CompanyResolver:
    """Process-wide resolver over ``$FINGRAPH_DATA_DIR/sec/company_tickers.json``."""
    global _default_resolver
    with _default_lock:
        if _default_resolver is None:
            _default_resolver = CompanyResolver()
        return _default_resolver


def set_default_resolver(resolver: Optional[CompanyResolver]) -> None:
    """Swap the process-wide resolver (tests); ``None`` resets to lazy default."""
    global _default_resolver
    with _default_lock:
        _default_resolver = resolver
