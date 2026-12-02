"""Deterministic, zero-LLM triple extraction from cleaned SEC narrative.

The cold-start extractor is LLM-driven when a client is configured. When none
is, it used to return a hard-coded Apple/TSMC/Foxconn payload *for whatever
ticker was asked about*. A cold start on Rivian came back saying Rivian sources
silicon from Taiwan Semiconductor, with evidence quotes that appear in no
filing. That broke two invariants: no fabricated evidence, and no Apple terms
in a non-AAPL answer.

This module is the no-LLM path. It reads the filing text itself, sentence by
sentence, and emits only relationships it can quote:

* every ``evidence_quote`` is a verbatim span of the input (<= 30 words), so a
  relationship is never more than the filing says;
* entity names are read from the text (capitalised organisation names with a
  corporate suffix, a fixed list of regulators) or are fixed topic labels
  ("Competition", "Foreign Exchange Rates"), never supplied from elsewhere;
* nothing about the target is assumed. The anchor entity is the ticker the
  caller passed.

It finds less than a good model would. Recall is the cost; faithfulness is not
negotiable, and an empty result is an honest one.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any

__all__ = ["extract_rule_based", "rule_based_json"]

#: (topic label, entity type, relation from the company, sentence pattern)
_TOPICS: list[tuple[str, str, str, re.Pattern[str]]] = [
    ("Competition", "Risk", "HAS_RISK",
     re.compile(r"\bcompet(?:e|es|ing|ition|itive|itors?)\b", re.I)),
    ("Supply Chain Disruption", "Risk", "HAS_RISK",
     re.compile(r"\bsuppl(?:y chain|iers?|y of components)\b.*\b(?:disrupt|shortage|depend|single[- ]source|constrain)", re.I)),
    ("Cybersecurity", "Risk", "HAS_RISK",
     re.compile(r"\bcyber|\bdata breach|\bsecurity breach|\bmalware|\bransomware", re.I)),
    ("Litigation", "Risk", "HAS_RISK",
     re.compile(r"\blitigation|\blegal proceedings|\blawsuits?\b", re.I)),
    ("Intellectual Property", "Risk", "HAS_RISK",
     re.compile(r"\bintellectual property|\bpatents?\b.*\b(?:infring|protect)", re.I)),
    ("Key Personnel", "Risk", "HAS_RISK",
     re.compile(r"\bkey personnel|\bretain\w* (?:key )?(?:employees|talent|personnel)|\bkey employees", re.I)),
    ("Customer Concentration", "Risk", "HAS_RISK",
     re.compile(r"\b(?:significant|substantial|large) portion of (?:our )?(?:revenue|net sales|sales)\b.*\bcustomers?\b"
                r"|\bcustomer concentration", re.I)),
    ("Foreign Exchange Rates", "MacroVariable", "EXPOSED_TO",
     re.compile(r"\bforeign (?:currency|exchange)|\bexchange rates?\b|\bcurrency fluctuat", re.I)),
    ("Interest Rates", "MacroVariable", "EXPOSED_TO",
     re.compile(r"\binterest rates?\b", re.I)),
    ("Inflation", "MacroVariable", "EXPOSED_TO",
     re.compile(r"\binflation", re.I)),
    ("Tariffs and Trade Policy", "MacroVariable", "EXPOSED_TO",
     re.compile(r"\btariffs?\b|\btrade (?:polic|restriction|war|disput)|\bexport controls?\b", re.I)),
    ("Macroeconomic Conditions", "MacroVariable", "EXPOSED_TO",
     re.compile(r"\b(?:global|macro)?economic conditions|\brecession|\beconomic downturn|\bmacroeconomic", re.I)),
]

#: Sentences that make a risk out of a topic. A sentence that only mentions
#: interest rates in passing is not an exposure.
_RISK_CUE = re.compile(
    r"\b(?:risk|adverse|adversely|harm|could|may|uncertain|volatil|exposed|exposure|"
    r"affect|impact|depend|disrupt|fluctuat|subject to)\b",
    re.I,
)

_REGULATORS = [
    "Securities and Exchange Commission", "Federal Trade Commission",
    "Department of Justice", "European Commission", "Food and Drug Administration",
    "Federal Reserve", "Internal Revenue Service", "Environmental Protection Agency",
    "National Highway Traffic Safety Administration", "Federal Communications Commission",
    "Office of the Comptroller of the Currency", "Consumer Financial Protection Bureau",
    "Commodity Futures Trading Commission", "Department of Commerce",
]
_REGULATOR_RE = re.compile("|".join(re.escape(r) for r in _REGULATORS))

_ORG_RE = re.compile(
    r"\b((?:[A-Z][A-Za-z0-9&\.\-]+\s){0,4}[A-Z][A-Za-z0-9&\.\-]+),?\s+"
    r"(Inc\.?|Corporation|Corp\.?|Ltd\.?|Limited|LLC|plc|PLC|N\.V\.|S\.A\.|AG|Co\.,? Ltd\.?|Company)"
)

_COUNTRIES = (
    "China|Taiwan|Japan|South Korea|Korea|Vietnam|India|Mexico|Malaysia|Thailand|"
    "Germany|Ireland|Israel|Singapore|Philippines|Brazil|Indonesia|United States"
)
_MANUFACTURING_RE = re.compile(
    rf"\b(?:manufactur\w*|assembl\w*|produc\w* facilit\w*|outsourc\w*)\b[^.]*?\b(?:in|located in)\s+({_COUNTRIES})\b",
    re.I,
)

_ROLE_PATTERNS = [
    ("Supplier", "SOURCES_FROM", re.compile(r"\bsuppl(?:ier|iers|y|ies)\b|\bsource[sd]? (?:from|components)|\bvendor", re.I)),
    ("Competitor", "COMPETES_WITH", re.compile(r"\bcompet", re.I)),
    ("Customer", "SERVES_AS", re.compile(r"\bcustomers?\b|\bclients?\b", re.I)),
]


def _sentences(text: str) -> list[str]:
    # Entities are decoded first, so a quote reads "Company's", not
    # "Company&#8217;s". Verification compares against the same decoded text.
    text = re.sub(r"\s+", " ", html.unescape(text or "")).strip()
    if not text:
        return []
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z(\"“])", text)
    return [p.strip() for p in parts if 30 <= len(p.strip()) <= 2000]


def _quote(sentence: str, anchor: re.Match[str] | None = None, max_words: int = 30) -> str:
    """A verbatim span of *sentence*, at most *max_words* words, around *anchor*."""
    words = sentence.split(" ")
    if len(words) <= max_words:
        return sentence
    if anchor is None:
        return " ".join(words[:max_words])
    # Word index of the anchor's start.
    idx = len(sentence[: anchor.start()].split(" ")) - 1
    start = max(0, min(idx - max_words // 3, len(words) - max_words))
    return " ".join(words[start:start + max_words])


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:48] or "x"


def extract_rule_based(text: str, ticker: str = "", max_relationships: int = 30) -> dict[str, Any]:
    """Extract ``{"entities": [...], "relationships": [...]}`` from *text*.

    Same JSON shape the LLM extractor returns, so it flows through the same
    schema validation, ranking and stitching.
    """
    anchor_id = "c_target"
    anchor_name = (ticker or "Target").upper()
    entities: dict[str, dict[str, Any]] = {
        anchor_id: {"id": anchor_id, "name": anchor_name, "entity_type": "Company",
                    "properties": {"ticker": anchor_name}},
    }
    rels: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    def add(ent_name: str, ent_type: str, relation: str, quote: str, conf: float,
            props: dict[str, Any] | None = None, source: str = anchor_id) -> None:
        eid = f"{ent_type[:3].lower()}_{_slug(ent_name)}"
        if eid == source:
            return
        key = (source, eid, relation)
        if key in seen:
            return
        seen.add(key)
        entities.setdefault(eid, {"id": eid, "name": ent_name, "entity_type": ent_type,
                                  "properties": dict(props or {})})
        rels.append({"source_id": source, "target_id": eid, "relation": relation,
                     "confidence": conf, "evidence_quote": quote,
                     "properties": {"method": "rule"}})

    target_low = anchor_name.lower()
    for sent in _sentences(text):
        # Named organisations, typed by the role words in their sentence.
        for m in _ORG_RE.finditer(sent):
            org = f"{m.group(1).strip()} {m.group(2).strip()}".strip()
            if target_low and target_low in org.lower():
                continue
            words = org.split()
            while words and words[0].lower() in {"the", "our", "we", "in", "as", "for", "and",
                                                  "this", "its", "a", "an", "by", "of", "with"}:
                words = words[1:]
            org = " ".join(words)
            # A bare suffix ("Company", "Corporation") is the filer talking
            # about itself, not a counterparty.
            if len(words) < 2 or words[0] in {"Inc", "Inc.", "Corporation", "Corp", "Company",
                                               "Ltd", "LLC", "Limited"}:
                continue
            for ent_type, relation, pat in _ROLE_PATTERNS:
                if pat.search(sent):
                    add(org, ent_type, relation, _quote(sent, m), 0.7)
                    break
        for m in _REGULATOR_RE.finditer(sent):
            add(m.group(0), "RegulatoryBody", "AFFECTED_BY", _quote(sent, m), 0.75)
        for m in _MANUFACTURING_RE.finditer(sent):
            loc = m.group(1)
            add(f"Manufacturing in {loc}", "Manufacturing", "DEPENDS_ON", _quote(sent, m), 0.65,
                {"location": loc})
        if _RISK_CUE.search(sent):
            for label, ent_type, relation, pat in _TOPICS:
                m = pat.search(sent)
                if m:
                    add(label, ent_type, relation, _quote(sent, m), 0.6)

    # Keep the strongest, and the earliest within a confidence band, so the
    # cap trims the least specific evidence first.
    rels = sorted(rels, key=lambda r: -r["confidence"])[:max_relationships]
    used = {anchor_id} | {r["target_id"] for r in rels} | {r["source_id"] for r in rels}
    return {
        "entities": [e for eid, e in entities.items() if eid in used],
        "relationships": rels,
    }


def rule_based_json(text: str, ticker: str = "") -> str:
    return json.dumps(extract_rule_based(text, ticker))


# ---------------------------------------------------------------------------
# What the company does, in its own words
# ---------------------------------------------------------------------------

#: Headings that open a filing's description of the business.
_OVERVIEW_HEADING = re.compile(
    r"^(?:overview|our company|company overview|business overview|our business|general|"
    r"item\s*1\s*[.:\-–—]?\s*business|business)\.?$",
    re.I,
)
#: A sentence that says what the company is or does.
_WHAT_IT_DOES = re.compile(
    r"\b(?:we are|is an?|is the|are engaged|principally engaged|primarily engaged|founded|"
    r"began operations|we (?:design|develop|make|manufacture|sell|provide|offer|operate|build|"
    r"deliver|serve|own|research)|is delivered|are delivered|headquartered|"
    r"designs|develops|manufactures|produces|sells|provides|offers|operates)\b",
    re.I,
)
#: Weaker: about the business, but not a statement of what it does.
_ABOUT_BUSINESS = re.compile(r"\bour (?:mission|products|platform|business|customers|services)\b", re.I)
#: What the company sells, or how its operations are organised: the sentences a
#: reader asking "what does it do" needs ahead of statements of culture.
_OFFERING = re.compile(
    r"\b(?:(?:three|two|four|five|six|\d+)\s+(?:reportable\s+|operating\s+)?segments|"
    r"online and physical stores|"
    r"(?:we|it)\s+(?:offer|sell|design|manufacture)s?|"
    r"offers?\s+a\s+(?:broad|wide)|on-demand)\b",
    re.I,
)
#: Values and slogans: true of any company, so they rank below what it does.
_CULTURE = re.compile(r"\b(?:guided by|our principles|unique culture|we strive to be|core values)\b", re.I)
#: Prospectus and filing boilerplate that is about the document, not the company.
_BOILERPLATE = re.compile(
    r"forward-looking|is contained in|this summary|you should read|unless the context|refer to|"
    r"this (?:prospectus|report|annual report)|incorporated by reference|see (?:the )?section",
    re.I,
)


#: A heading that starts a different part of the filing, so the business description is over.
_NEXT_SECTION = re.compile(
    r"^(?:item\s*\d+[a-c]?\b|risk factors|properties|legal proceedings|unresolved staff comments|"
    r"cybersecurity|mine safety|management.s discussion)",
    re.I,
)
#: Longest business description read, in characters: sub-headings ("Consumers",
#: "Sellers") are part of it, so only a new Item or this cap ends it.
_MAX_SECTION_CHARS = 12000


def _is_heading(line: str) -> bool:
    words = line.split()
    return (0 < len(words) <= 8 and line[:1].isupper()
            and not re.search(r"[.!?,;:]$", line) or bool(_OVERVIEW_HEADING.match(line.strip())))


def business_overview(text: str, company: str = "", max_sentences: int = 5,
                      max_words: int = 60) -> tuple[str, list[str]]:
    """The sentences in which a filing says what the company does, verbatim.

    Deterministic, no model: the first section headed "Overview", "Business",
    "Item 1. Business" or similar; failing that, the text from the start. From
    it, sentences that say what the company is or does ("we are principally
    engaged in…", "<Company> was founded…", "our mission is…") or name the
    company, in document order; failing that, its first sentences. Document
    boilerplate ("This summary highlights…") is skipped.

    Returns ``(section, quotes)``. Each quote is a verbatim sentence, cut to
    *max_words* with an ellipsis, so it can be cited as a STATED filing line.
    """
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return "", []
    start, section = 0, ""
    for i, line in enumerate(lines):
        if _OVERVIEW_HEADING.match(line):
            start, section = i + 1, line.rstrip(".")
            break
    body: list[str] = []
    for line in lines[start:]:
        # The next heading ends the section, once it has some text.
        if body and _is_heading(line) and len(" ".join(body)) > 400 and (
            _NEXT_SECTION.match(line) or len(" ".join(body)) > _MAX_SECTION_CHARS
        ):
            break
        body.append(line)
    # Once each: a sentence repeated in the filing is still one statement.
    # Sub-headings ("Consumers") are not sentences: left in, one runs into the next sentence.
    prose = [ln for ln in body if not _is_heading(ln)]
    sentences = list(dict.fromkeys(s for ln in prose for s in _sentences(ln) if not _BOILERPLATE.search(s)))
    name = re.split(r"[,(]", company or "")[0].strip()
    names = {n for n in (name, name.split(" ")[0] if name else "") if len(n) >= 3}
    def score(sentence: str) -> int:
        named = any(re.search(rf"\b{re.escape(n)}\b", sentence, re.I) for n in names)
        if _CULTURE.search(sentence):
            return 0
        if _OFFERING.search(sentence):
            return 3
        return 2 if (_WHAT_IT_DOES.search(sentence) or named) else (1 if _ABOUT_BUSINESS.search(sentence) else 0)

    ranked = sorted(range(len(sentences)), key=lambda i: (-score(sentences[i]), i))
    keep = sorted(i for i in ranked[:max_sentences] if score(sentences[i]) > 0)
    chosen = [sentences[i] for i in keep] or sentences[:max_sentences]
    quotes = []
    for s in chosen:
        words = s.split(" ")
        quotes.append(s if len(words) <= max_words else " ".join(words[:max_words]) + " …")
    return section or "Business", quotes
