"""Coverage: did the answer address everything the question asked? (ADR-0011)

The grader in :mod:`sandbox_engine.provenance` decides whether each *sentence* is
backed by the evidence it cites. It cannot see what is *not there*: an answer
that gives FY2025 revenue, silently drops the FY2024 the question also asked for,
and cites a real filing line for what it did say grades ``SUPPORTED``. This module
reads the question, lists what it asked for, and checks the graded answer against
that list.

A requirement is one of

* ``year``      -- a fiscal year the question names ("FY2023", "2022 to 2024"), or a
                   count of years ("the last three years");
* ``metric``    -- a financial metric the question names (revenue, net income, ...);
* ``pair``      -- a metric *and* a year, when the question names several of both:
                   revenue FY2025 answered says nothing about net income FY2024;
* ``qualifier`` -- a segment, region, quarter or basis ("Services segment", "Q2",
                   "diluted") that changes which figure is meant;
* ``sub_question`` -- a second question inside the first ("... and why did margin fall?");
* ``subject``   -- what a relationship or risk question is *about* ("Does Apple
                   depend on Foxconn?"): the filings are silent on it unless a cited
                   line carries it.

Each is **answered** (a verified sentence, or the evidence it cites, carries it),
**disclosed** (a *declared* gap, or a sentence stating that the retrieved filings do not
mention it and that is true of the evidence) or **missing**. Missing is an
omission: the answer is not ``SUPPORTED`` however well the rest is cited.

Deterministic and model-free. It never decides provenance; it only reads the
verdicts the grader already issued. Known limits: matching is lexical (a metric
the lexicon in :mod:`xbrl_metrics` does not know is not a requirement), and a
sub-question is judged by the share of its topic words the answer reaches.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Sequence

from .question_cues import RELATION, RISK
from .question_terms import _stem, _terms
from .xbrl_metrics import find_metrics

__all__ = [
    "ABSENCE",
    "CoverageReport",
    "Requirement",
    "check_coverage",
    "extract_requirements",
    "subject_terms",
]

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

_YEAR = re.compile(r"\b(?:fy\s?)?((?:19[9]\d|20\d{2}))\b", re.I)
_YEAR_RANGE = re.compile(
    r"\b(?:fy\s?)?((?:19[9]\d|20\d{2}))\s*(?:-|–|—|to|through|thru|and)\s*(?:fy\s?)?((?:19[9]\d|20\d{2}))\b", re.I)
#: A year that is a bound, not a period asked for ("since 2020" asks about the trend, not FY2020).
_YEAR_BOUND = re.compile(r"\b(?:since|before|after|prior to|until|till|ahead of|as of)\s+(?:fy\s?|fiscal\s+)?$", re.I)
_MONTH_DAY = re.compile(
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s*$", re.I)
_NUMBER_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "2": 2, "3": 3, "4": 4, "5": 5}
_YEAR_COUNT = re.compile(
    r"\b(?:last|past|prior|previous|recent)\s+(two|three|four|five|[2-5])\s+(?:fiscal\s+)?years?\b", re.I)

#: Ratios the metric lexicon does not carry as one phrase.
_RATIO_WORDS: dict[str, re.Pattern[str]] = {
    "gross margin": re.compile(r"gross (?:profit )?margins?", re.I),
    "operating margin": re.compile(r"operating (?:profit |income )?margins?", re.I),
    "net margin": re.compile(r"(?:net (?:profit |income )?|(?<!gross )(?<!operating )profit )margins?", re.I),
    "current ratio": re.compile(r"current ratio", re.I),
    "debt-to-equity": re.compile(r"debt[- ]to[- ]equity", re.I),
    # The lexicon would read this as plain "cash"; it is a figure of its own.
    "free cash flow": re.compile(r"free cash[- ]flows?|\bfcf\b", re.I),
}

_QUARTER = re.compile(r"\bq([1-4])\b|\b(first|second|third|fourth)\s+quarter\b", re.I)
_QUARTER_WORDS = {"first": 1, "second": 2, "third": 3, "fourth": 4}
_ORDINAL = {1: "first", 2: "second", 3: "third", 4: "fourth"}

#: Words that change which figure is meant. Label -> spellings that satisfy it.
_BASIS = {
    "diluted": ("diluted",),
    "basic": ("basic",),
    "non-GAAP": ("non-gaap", "non gaap", "adjusted"),
    "GAAP": ("gaap",),
    "quarterly": ("quarter", "q1", "q2", "q3", "q4"),
    "domestic": ("domestic", "united states", "u.s.", "us "),
    "international": ("international", "foreign", "outside the united states", "outside the u.s."),
}
_BASIS_RX = {label: re.compile(rf"(?<![\w-]){re.escape(label.lower())}(?![\w])", re.I) for label in _BASIS}

_CAP = r"[A-Z][\w&.'\-]*"
#: "the Services segment", "Greater China region", "segment: Americas".
_SEGMENT_AFTER = re.compile(
    rf"\b((?:{_CAP})(?:\s+(?:{_CAP}|of|and|&)){{0,3}}?)\s+(?:reportable\s+)?(?:segment|division|business unit|region|geograph\w+)\b")
_SEGMENT_BEFORE = re.compile(
    rf"\b(?:segment|division|region)s?\s*[:\-]?\s+((?:{_CAP})(?:\s+{_CAP}){{0,2}})")
_BY_SEGMENT = re.compile(r"\bby\s+(?:reportable\s+|operating\s+)?(segment|region|geograph\w+|product (?:category|line)|division)s?\b", re.I)
_NOT_SEGMENT = frozenset({
    "what", "how", "which", "who", "when", "where", "why", "the", "did", "does", "do", "is", "are", "was", "were",
    "in", "for", "of", "and", "a", "an", "its", "their", "each", "every", "any", "tell", "show", "give", "compare",
    "operating", "reportable", "business", "geographic", "geographical", "all", "by", "per",
})

#: Clause boundaries that start a second question.
_CLAUSE_SPLIT = re.compile(
    r"\?\s+(?=\S)"
    r"|[;,]?\s*\b(?:and|also|plus|as well as|then)\b\s+(?=(?:what|how|why|which|who|whom|when|where|does|did|do|is|are|was|were|has|have|can|could)\b)"
    r"|\s*(?:\(\d\)|\b\d\))\s*",
    re.I,
)

#: A sentence that says the filings do not mention something.
ABSENCE = re.compile(
    r"\b(?:does(?:\s+not|n['’]t)|do(?:\s+not|n['’]t)|did(?:\s+not|n['’]t)|has(?:\s+not|n['’]t)|have(?:\s+not|n['’]t)"
    r"|is(?:\s+not|n['’]t)|are(?:\s+not|n['’]t)|was(?:\s+not|n['’]t)|were(?:\s+not|n['’]t)|cannot|can(?:\s+not|n['’]t)"
    r"|no (?:mention|reference|discussion|disclosure|evidence|indication|record|reporting)"
    r"|not (?:mention|mentioned|discuss|discussed|disclose|disclosed|name|named|identify|identified|reference|referenced"
    r"|address|addressed|state|stated|report|reported|cover|covered|describe|described|list|listed|found|present|contain|contained)"
    r"|silent|contains? no|makes? no mention|nothing (?:in|about|on)|never (?:mention|names?|discloses?)|absent|without any)\b",
    re.I,
)

#: Words in a relationship or risk question that name the *kind* of thing asked,
#: not the thing. "Does Apple have a supplier relationship risk with Foxconn?" is about Foxconn.
_GENERIC_SUBJECT = frozenset({
    "risk", "risks", "factor", "factors", "exposure", "exposures", "uncertainty", "uncertainties", "threat", "threats",
    "headwind", "headwinds", "vulnerability", "challenge", "challenges", "relationship", "relationships",
    "supplier", "suppliers", "competitor", "competitors", "subsidiary", "subsidiaries", "partner", "partners",
    "partnership", "partnerships", "vendor", "vendors", "manufacturer", "manufacturers", "supply", "chain",
    "depend", "dependence", "dependency", "dependent", "rely", "relies", "reliance", "related", "party", "rival",
    "rivals", "venture", "ventures", "licensee", "licensees", "distributor", "distributors", "main", "major",
    "key", "principal", "primary", "significant", "material", "business", "operations", "operation", "does",
    "mention", "mentions", "name", "names", "identify", "list", "filing", "filings", "report", "annual", "form",
    "company", "any", "also", "other", "like", "such", "item", "facing", "face", "faces", "describe",
})
_NAME_CAP_SKIP = frozenset({
    "What", "How", "Which", "Who", "Whom", "When", "Where", "Why", "Does", "Did", "Do", "Is", "Are", "Was", "Were", "Has",
    "Have", "Can", "Could", "Would", "Should", "The", "A", "An", "In", "On", "For", "Of", "And", "Or", "Its", "Their",
    "Tell", "Show", "Give", "List", "Describe", "Explain", "Compare", "Item", "Form", "SEC", "FY", "GAAP", "Q1", "Q2",
    "Q3", "Q4", "US", "USA", "Inc", "Corp", "Co", "Ltd", "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December", "Does", "Please", "Any", "Are",
})


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Requirement:
    """One thing the question asked for, and the spellings that would satisfy it."""

    kind: str
    label: str
    #: Any-of lower-case spellings for ``qualifier``/``subject``; the metric key or year for others.
    terms: tuple[str, ...] = ()
    metric: str = ""
    year: int = 0
    #: ``sub_question`` and ``subject``: the stems that must be reached.
    stems: frozenset[str] = frozenset()
    #: ``year`` count requirements ("last three years").
    count: int = 0

    def to_wire(self) -> dict[str, Any]:
        return {"kind": self.kind, "label": self.label}


@dataclass
class CoverageReport:
    """What the question asked, and what became of each ask."""

    requirements: list[Requirement] = field(default_factory=list)
    answered: list[Requirement] = field(default_factory=list)
    disclosed: list[Requirement] = field(default_factory=list)
    missing: list[Requirement] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return not self.missing

    def omissions(self) -> list[str]:
        """The plain-words list a reader is shown: what the answer left out."""
        return [f"{r.label}" for r in self.missing]

    def to_wire(self) -> dict[str, Any]:
        return {
            "requested": [r.to_wire() for r in self.requirements],
            "answered": [r.to_wire() for r in self.answered],
            "disclosed": [r.to_wire() for r in self.disclosed],
            "missing": [r.to_wire() for r in self.missing],
            "complete": self.complete,
        }


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------

def _years(question: str) -> list[int]:
    out: list[int] = []

    def add(y: int) -> None:
        if y not in out:
            out.append(y)

    for m in _YEAR_RANGE.finditer(question):
        lo, hi = int(m.group(1)), int(m.group(2))
        if lo <= hi and hi - lo <= 10:
            for y in range(lo, hi + 1):
                add(y)
    for m in _YEAR.finditer(question):
        before = question[: m.start()]
        if _YEAR_BOUND.search(before) or _MONTH_DAY.search(before):
            continue
        add(int(m.group(1)))
    return out


def _metric_labels(text: str) -> list[tuple[str, str]]:
    """``[(key, label)]`` for every metric *text* names, in order of appearance."""
    low = (text or "").lower()
    found: list[tuple[int, str, str]] = []
    covered: list[tuple[int, int]] = []
    for label, rx in _RATIO_WORDS.items():
        for m in rx.finditer(low):
            found.append((m.start(), "ratio:" + label, label))
            covered.append((m.start(), m.end()))
    for key, (s, e) in find_metrics(low):
        # "gross margin" must not also read as the "gross profit" it contains.
        if any(cs <= s < ce for cs, ce in covered):
            continue
        found.append((s, key, key.replace("_", " ")))
    seen: dict[str, str] = {}
    for _pos, key, label in sorted(found):
        seen.setdefault(key, label)
    return list(seen.items())


def _qualifiers(question: str) -> list[Requirement]:
    out: dict[str, Requirement] = {}
    for rx in (_SEGMENT_AFTER, _SEGMENT_BEFORE):
        for m in rx.finditer(question):
            words = [w for w in m.group(1).split()]
            while words and words[0].lower().strip("'s") in _NOT_SEGMENT:
                words.pop(0)
            while words and words[-1].lower() in _NOT_SEGMENT:
                words.pop()
            name = " ".join(words).strip(" .'")
            if len(name) < 3 or name.lower() in _NOT_SEGMENT:
                continue
            key = f"segment:{name.lower()}"
            out.setdefault(key, Requirement("qualifier", f"{name} segment", terms=(name.lower(),)))
    if _BY_SEGMENT.search(question) and not out:
        word = _BY_SEGMENT.search(question).group(1).lower()  # type: ignore[union-attr]
        out["by"] = Requirement("qualifier", f"breakdown by {word}",
                                terms=("segment", "region", "geograph", "product", "division", "category", word))
    quarters: list[int] = []
    for m in _QUARTER.finditer(question):
        q = int(m.group(1)) if m.group(1) else _QUARTER_WORDS[m.group(2).lower()]
        if q not in quarters:
            quarters.append(q)
    for q in quarters:
        out[f"q{q}"] = Requirement("qualifier", f"Q{q}", terms=(f"q{q}", f"{_ORDINAL[q]} quarter", f"{q}q"))
    for label, rx in _BASIS_RX.items():
        if label == "quarterly" and quarters:
            continue
        if rx.search(question):
            out[f"basis:{label}"] = Requirement("qualifier", label, terms=_BASIS[label])
    return list(out.values())


def _clauses(question: str) -> list[str]:
    parts = [p.strip(" ,;.?") for p in _CLAUSE_SPLIT.split(question or "") if p and p.strip(" ,;.?")]
    return parts


def _clause_stems(clause: str, names: Iterable[str]) -> frozenset[str]:
    words, _numbers = _terms(clause)
    drop: set[str] = set()
    for n in names:
        drop |= _terms(n)[0]
    drop |= {"compare", "versus", "year", "fiscal"}
    return frozenset(w for w in words - drop if w not in _GENERIC_SUBJECT)


def subject_terms(question: str, issuer_names: Iterable[str] = ()) -> tuple[str, ...]:
    """What a relationship or risk question is *about*, or ``()``.

    Named things first (``Foxconn``, ``TSMC``, ``China``); failing that the topic
    words left once the kind-of-thing words ("risk", "supplier", "depend") are
    removed. Only risk and relationship questions have a subject in this sense:
    "What are Apple's main risk factors?" is about everything, so it has none.
    """
    q = question or ""
    if not (RISK.search(q) or RELATION.search(q)):
        return ()
    names = {n.lower() for n in issuer_names}
    name_words = {w for n in names for w in re.findall(r"[a-z0-9]+", n)}
    entities: list[str] = []
    tokens = list(re.finditer(rf"{_CAP}", q))
    for m in tokens:
        word = m.group(0).strip(".'")
        if m.start() == 0 or word in _NAME_CAP_SKIP or word.lower() in name_words or word.lower() in names:
            continue
        if word.lower().rstrip("s") in {w.rstrip("s") for w in _GENERIC_SUBJECT}:
            continue
        low = re.sub(r"['’]s$", "", word.lower())
        if low and low not in entities:
            entities.append(low)
    if entities:
        return tuple(entities)
    stems = sorted(_clause_stems(q, names))
    return tuple(stems)


def extract_requirements(question: str, issuer_names: Iterable[str] = ()) -> list[Requirement]:
    """Every thing *question* asks for. ``[]`` when it names nothing checkable."""
    q = (question or "").strip()
    if not q:
        return []
    names = [n for n in issuer_names if n]
    out: list[Requirement] = []

    years = _years(q)
    metrics = _metric_labels(q)
    if years and metrics and (len(years) > 1 or len(metrics) > 1):
        for key, label in metrics:
            for y in years:
                out.append(Requirement("pair", f"{label} FY{y}", metric=key, year=y))
    else:
        for key, label in metrics:
            out.append(Requirement("metric", label, metric=key))
        for y in years:
            out.append(Requirement("year", f"FY{y}", year=y))
    count = _YEAR_COUNT.search(q)
    if count and len(years) < _NUMBER_WORDS[count.group(1).lower()]:
        n = _NUMBER_WORDS[count.group(1).lower()]
        out.append(Requirement("year", f"{n} fiscal years", count=n))
    out.extend(_qualifiers(q))

    clauses = _clauses(q)
    if len(clauses) > 1:
        for clause in clauses[1:]:
            stems = _clause_stems(clause, names)
            if len(stems) >= 2:
                out.append(Requirement("sub_question", clause.strip().rstrip("?") + "?", stems=stems))

    subject = subject_terms(q, names)
    if subject:
        out.append(Requirement("subject", ", ".join(subject), terms=subject,
                               stems=frozenset(_stem(t) for t in subject)))
    return out


# ---------------------------------------------------------------------------
# Checking
# ---------------------------------------------------------------------------

def _stems_of(text: str) -> set[str]:
    return {_stem(t) for t in re.findall(r"[a-z0-9]+", re.sub(r"['’]s\b", "", (text or "").lower()))}


def _has_year(text: str, year: int) -> bool:
    return bool(re.search(rf"(?<!\d)(?:fy\s?)?{year}(?!\d)|\bfy\s?{str(year)[2:]}\b", text or "", re.I))


def _years_in(text: str) -> set[int]:
    return {int(y) for y in re.findall(r"(?<!\d)((?:19[9]\d|20\d{2}))(?!\d)", text or "")}


def _names_metric(text: str, key: str) -> bool:
    return any(k == key for k, _ in _metric_labels(text))


def _satisfies(req: Requirement, text: str, stems: set[str], years_present: set[int]) -> bool:
    low = (text or "").lower()
    if req.kind == "year":
        if req.count:
            return len(years_present) >= req.count
        return req.year in years_present
    if req.kind == "metric":
        return _names_metric(low, req.metric)
    if req.kind == "pair":
        return req.year in years_present and _names_metric(low, req.metric)
    if req.kind == "qualifier":
        return any(t in low for t in req.terms)
    if req.kind in ("sub_question", "subject"):
        if not req.stems:
            return True
        need = 1 if req.kind == "subject" else max(1, -(-len(req.stems) // 2))
        return len(req.stems & stems) >= need
    return True


def check_coverage(
    question: str,
    verdicts: Sequence[Any],
    by_tag: dict[str, Any],
    issuer_names: Iterable[str] = (),
) -> CoverageReport:
    """Judge *verdicts* (the grader's, already issued) against what *question* asked.

    ``verdicts`` are :class:`provenance.Verdict`, ``by_tag`` maps a tag to its
    :class:`provenance.Evidence`. Nothing here changes a verdict.
    """
    names = list(issuer_names)
    requirements = extract_requirements(question, names)
    report = CoverageReport(requirements=requirements)
    if not requirements:
        return report

    # What each *verified* sentence reaches: its own words plus the evidence it cites.
    verified: list[tuple[str, set[str], set[int], set[str]]] = []
    cited_all_text: list[str] = []
    for v in verdicts:
        if v.provenance in ("GAP", "EXTERNAL"):
            continue
        parts = [v.text]
        cited_text: list[str] = []
        for c in v.cites:
            ev = by_tag.get(c)
            if ev is None:
                continue
            cited_text.append(ev.text)
            parts.append(ev.text)
            parts.append(ev.source.cite())
            if ev.source.fiscal_year:
                parts.append(f"FY{ev.source.fiscal_year}")
        cited_all_text.extend(cited_text)
        text = " ".join(parts)
        verified.append((text, _stems_of(text), _years_in(text) | {
            int(by_tag[c].source.fiscal_year) for c in v.cites
            if c in by_tag and str(by_tag[c].source.fiscal_year).isdigit()}, set(_stems_of(" ".join(cited_text)))))
    all_evidence_stems: set[str] = set()
    for ev in by_tag.values():
        all_evidence_stems |= _stems_of(ev.text)

    # What each *declared* gap discloses: the sentence and the GAP entry it cites.
    declared_text: list[str] = []
    for v in verdicts:
        if getattr(v, "declared", False):
            declared_text.append(" ".join([v.text] + [by_tag[c].text for c in v.cites if c in by_tag]))
    # A sentence that says the retrieved filings do not mention X is a disclosure
    # when X is in none of the evidence -- the claim is checkable, so check it.
    absence_text = [v.text for v in verdicts
                    if v.provenance != "EXTERNAL" and not v.unknown_cites and ABSENCE.search(v.text)]

    union_years: set[int] = set()
    for _t, _s, ys, _c in verified:
        union_years |= ys
    union_stems: set[str] = set()
    for _t, s, _y, _c in verified:
        union_stems |= s

    for req in requirements:
        answered = False
        if req.kind == "year" and req.count:
            answered = len(union_years) >= req.count
        elif req.kind == "year":
            answered = req.year in union_years
        elif req.kind == "sub_question":
            answered = _satisfies(req, "", union_stems, union_years)
        elif req.kind == "subject":
            cited_stems: set[str] = set()
            for t in cited_all_text:
                cited_stems |= _stems_of(t)
            answered = bool(req.stems & cited_stems)
        else:
            # Sentence-level: the metric and the year (or qualifier) must meet in one sentence's reach.
            answered = any(_satisfies(req, text, stems, years) for text, stems, years, _c in verified)
        if answered:
            report.answered.append(req)
            continue

        disclosed = False
        for text in declared_text:
            if _satisfies(req, text, _stems_of(text), _years_in(text)):
                disclosed = True
                break
        if not disclosed and req.kind == "subject":
            # Silent is only a true thing to say if the subject is in none of the evidence.
            if not (req.stems & all_evidence_stems):
                disclosed = any(_satisfies(req, t, _stems_of(t), set()) for t in absence_text)
        if not disclosed and req.kind == "sub_question":
            disclosed = any(len(req.stems & _stems_of(t)) >= max(1, len(req.stems) // 2) for t in declared_text)
        (report.disclosed if disclosed else report.missing).append(req)
    return report
