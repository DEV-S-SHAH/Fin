"""Exact graph answers for corpus/event and structural questions (ticket 14).

"How many 8-Ks did Apple file?", "Which 8-K reported Q3 results?", "Which 10-K
item holds risk factors?" are questions about the *shape of the corpus*, not
about a figure in it. The graph answers them exactly, so no model is involved:
every sentence is composed here from Filing, Event and Section nodes of **one
issuer**, and every counted or named node is cited, so the grader (and a
reader) can check the count against its evidence.

Rules this module keeps (AGENTS.md section 2):

* One issuer. No ticker, or a question that names several, returns ``None`` and
  the existing path runs unchanged.
* Never claims absence. "No such section" is not proof the filing lacks one
  (the graph holds what was parsed), so a miss returns ``None`` too.
* Provenance is assigned by ``build_evidence`` from the cited nodes, never here.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from .parser import WELL_FORMED_ITEM_CODE
from .fact_resolver import ResolvedAnswer, _company_label, _graded_answer

#: A count must cite every filing it counts, so refuse to build a very long one.
MAX_LISTED = 12

#: 8-K Item codes by what the question talks about.
_EVENT_TOPICS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(p, re.I), code) for p, code in (
        (r"\bitem 2\.02\b|\bresults? of operations\b|\bearnings\b|\bfinancial results\b|\bquarterly results\b|\bresults\b", "Item 2.02"),
        (r"\bitem 5\.02\b|\b(ceo|cfo|officer|director|executive|appoint\w*|resign\w*|depart\w*|transition|succe\w+)\b", "Item 5.02"),
        (r"\bitem 5\.07\b|\bshareholder vote\b|\bannual meeting\b|\bsubmission of matters\b", "Item 5.07"),
        (r"\bitem 7\.01\b|\breg(ulation)? fd\b", "Item 7.01"),
        (r"\bitem 8\.01\b|\bother events\b", "Item 8.01"),
        (r"\bitem 1\.01\b|\bmaterial (definitive )?agreement\b", "Item 1.01"),
    )
)
_ITEM_CODE = re.compile(r"\bitem\s+(\d\.\d{2})\b", re.I)
_FORM = re.compile(r"\b(8-?K|10-?K|10-?Q)\b", re.I)
_COUNT = re.compile(r"\bhow many\b", re.I)
_ORDINALS = {"first": "first", "second": "second", "third": "third", "fourth": "fourth",
             "q1": "first", "q2": "second", "q3": "third", "q4": "fourth"}
_ORD_RE = re.compile(r"\b(first|second|third|fourth|q[1-4])\b", re.I)
_YEAR = re.compile(r"\b(20\d{2})\b")
# Function words in a section title ("Management's Discussion and Analysis"); never a topic.
_STOP = {"the", "a", "an", "of", "and", "in", "for", "to"}
_FORM_TYPES = re.compile(r"\b(which|what) (sec )?(form types?|forms|filing types?)\b", re.I)
#: Most issuers a corpus-wide answer will list; past this it would need paging.
MAX_ISSUERS = 12
_ITEM_NO = re.compile(r"\bitem\s+(\d{1,2}[A-C]?)\b(?!\.\d)", re.I)


def _form(question: str, default: str) -> str:
    m = _FORM.search(question)
    return re.sub(r"(?i)^(\d+)-?([kq])$", lambda x: f"{x.group(1)}-{x.group(2).upper()}", m.group(1)) if m else default


def _date(v: Any) -> str:
    return v.isoformat() if hasattr(v, "isoformat") else str(v)


def _clip(text: str, n: int = 180) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _stem(w: str) -> str:
    w = re.sub(r"['’]s$", "", w.lower())
    return w[:-1] if len(w) > 3 and w.endswith("s") else w


def _tokens(s: str) -> set[str]:
    return {_stem(w) for w in re.findall(r"[A-Za-z]+(?:['\u2019][A-Za-z]+)?", s)} - {_stem(x) for x in _STOP}


def resolve_corpus_answer(
    kg: Any, question: str, ticker: Optional[str], question_type: str
) -> Optional[ResolvedAnswer]:
    """Answer a corpus/event or structural question for one issuer, or ``None``.

    ``None`` always means "fall back to the existing path unchanged".
    """
    if not ticker or not question:
        return None
    try:
        if question_type == "corpus_event":
            if _FORM_TYPES.search(question):
                return _form_types(kg, question, ticker.upper())
            return _filings(kg, question, ticker.upper())
        if question_type == "structural":
            return _sections(kg, question, ticker.upper())
    except Exception:
        return None
    return None


# --------------------------------------------------------------------------
# corpus / event
# --------------------------------------------------------------------------

def _event_item(question: str) -> Optional[str]:
    m = _ITEM_CODE.search(question)
    if m:
        return f"Item {m.group(1)}"
    for pat, code in _EVENT_TOPICS:
        if pat.search(question):
            return code
    return None


#: A well-formed 8-K Item code. Some ingested filings carry a truncated code
#: ("Item 2.0" for 2.02), so a filter by Item cannot be trusted for them.
_GOOD_ITEM = WELL_FORMED_ITEM_CODE


def _item_codes_trustworthy(kg: Any, ticker: str) -> bool:
    rows = kg.execute(
        "MATCH (c:Company {ticker: $t})-[:SUBMITTED]->(f:Filing)-[:DISCLOSES_EVENT]->(e:Event) "
        "RETURN DISTINCT e.item_code", {"t": ticker})
    return all(_GOOD_ITEM.match(str(r[0] or "")) for r in rows)


def _filings(kg: Any, question: str, ticker: str) -> Optional[ResolvedAnswer]:
    form = _form(question, "8-K")
    item = _event_item(question) if form == "8-K" else None
    if item and not _item_codes_trustworthy(kg, ticker):
        return None      # never count by an Item code the parser may have cut short
    year_m = _YEAR.search(question)
    if item:
        rows = kg.execute(
            "MATCH (c:Company {ticker: $t})-[:SUBMITTED]->(f:Filing {form_type: $ft})"
            "-[:DISCLOSES_EVENT]->(e:Event {item_code: $it}) "
            "RETURN f.id, f.filing_date, e.item_title, e.summary ORDER BY f.filing_date",
            {"t": ticker, "ft": form, "it": item})
    else:
        rows = [[*r, "", ""] for r in kg.execute(
            "MATCH (c:Company {ticker: $t})-[:SUBMITTED]->(f:Filing {form_type: $ft}) "
            "RETURN f.id, f.filing_date ORDER BY f.filing_date", {"t": ticker, "ft": form})]
    rows = [(r[0], r[1], r[2] or "", r[3] or "") for r in rows]
    # A named person or phrase ("Tim Cook") must appear in the event text; an
    # Item 5.02 filing about someone else is not an answer.
    names = _names(question, _company_label(kg, ticker))
    if names and item:
        rows = [r for r in rows if all(n.lower() in r[3].lower() for n in names)]
    # One filing can carry several Event rows; cite each filing once.
    seen: set[str] = set()
    rows = [r for r in rows if not (r[0] in seen or seen.add(r[0]))]
    if year_m and not _is_fiscal_period_year(question):
        rows = [r for r in rows if str(r[1]).startswith(year_m.group(1))]
    ordinal = _ORD_RE.search(question)
    if ordinal and item == "Item 2.02":
        word = _ORDINALS[ordinal.group(1).lower()]
        narrowed = [r for r in rows if re.search(rf"\b{word}\b[^.]{{0,25}}quarter|quarter[^.]{{0,25}}\b{word}\b", r[3], re.I)]
        rows = narrowed or rows
    who = _company_label(kg, ticker)
    if not rows and item and _COUNT.search(question):
        return _zero_count(kg, question, ticker, form, item, who)
    if not rows or len(rows) > MAX_LISTED:
        return None

    nodes, parts = [], []
    for i, (fid, filed, title, summary) in enumerate(rows, 1):
        desc = f"{form} filed {_date(filed)}" + (f"; {item}, {title}" if item else "")
        if summary and item:
            desc += f". {_clip(summary)}"
        nodes.append({"id": fid, "name": f"{ticker} {form}", "type": "Filing", "description": desc})
        parts.append(f"{_date(filed)} [E{i}]")
    n = len(rows)
    what = f"{form} filing{'' if n == 1 else 's'}" + (f" that disclose {item} ({rows[0][2]})" if item else "")
    if _COUNT.search(question):
        tally = " + ".join(["1"] * n)
        text = (f"{who} has {n} {what} in the corpus, filed on " + ", ".join(parts) + ". "
                f"Counting one per cited filing: {tally} = {n} " + "".join(f"[E{i}]" for i in range(1, n + 1)) + ".")
    else:
        text = f"{who}'s {what} in the corpus were filed on " + ", ".join(parts) + "."
    return _graded_answer(kg, ticker, question, text, nodes, "corpus:filings")


def _zero_count(kg: Any, question: str, ticker: str, form: str, item: str, who: str) -> Optional[ResolvedAnswer]:
    """"0 of N": none of the issuer's filings of this form discloses *item*.

    A zero has no filing to cite, so it cites every filing it looked at, each
    with the Items it does disclose. The claim is about the corpus ("in the
    corpus"), never about what the company filed.
    """
    rows = kg.execute(
        "MATCH (c:Company {ticker: $t})-[:SUBMITTED]->(f:Filing {form_type: $ft}) "
        "OPTIONAL MATCH (f)-[:DISCLOSES_EVENT]->(e:Event) "
        "RETURN f.id, f.filing_date, e.item_code ORDER BY f.filing_date",
        {"t": ticker, "ft": form})
    by_filing: dict[str, tuple[Any, list[str]]] = {}
    for fid, filed, code in rows:
        entry = by_filing.setdefault(fid, (filed, []))
        if code and code not in entry[1]:
            entry[1].append(code)
    if not by_filing or len(by_filing) > MAX_LISTED:
        return None
    if any(item in codes for _, codes in by_filing.values()):
        return None                       # a filing does disclose it: not a zero
    nodes, parts = [], []
    for i, (fid, (filed, codes)) in enumerate(by_filing.items(), 1):
        shown = ", ".join(codes) if codes else "no Item recorded"
        nodes.append({"id": fid, "name": f"{ticker} {form}", "type": "Filing",
                      "description": f"{form} filed {_date(filed)}; Items disclosed: {shown}; {item} not disclosed"})
        parts.append(f"{_date(filed)} ({shown}) [E{i}]")
    n = len(by_filing)
    tally = " + ".join(["0"] * n)
    text = (f"{who} has 0 {form} filings that disclose {item} in the corpus: none of the {form} "
            f"filings it has there does, namely " + "; ".join(parts) + ". "
            f"Counting one per cited filing that discloses {item}: {tally} = 0 "
            + "".join(f"[E{i}]" for i in range(1, n + 1)) + ".")
    return _graded_answer(kg, ticker, question, text, nodes, "corpus:filings")


def _form_types(kg: Any, question: str, ticker: str) -> Optional[ResolvedAnswer]:
    """The form types the graph holds for one issuer, each cited by one filing."""
    rows = kg.execute(
        "MATCH (c:Company {ticker: $t})-[:SUBMITTED]->(f:Filing) "
        "RETURN f.form_type, f.id, f.filing_date ORDER BY f.form_type, f.filing_date", {"t": ticker})
    first: dict[str, tuple[str, Any]] = {}
    count: dict[str, int] = {}
    for form, fid, filed in rows:
        count[form] = count.get(form, 0) + 1
        first.setdefault(form, (fid, filed))
    if not first or len(first) > MAX_LISTED:
        return None
    who = _company_label(kg, ticker)
    nodes, parts = [], []
    for i, (form, (fid, filed)) in enumerate(first.items(), 1):
        nodes.append({"id": fid, "name": f"{ticker} {form}", "type": "Filing",
                      "description": f"{form} filed {_date(filed)} ({count[form]} {form} filing(s) in the corpus)"})
        parts.append(f"{form} [E{i}]")
    text = f"{who}'s filings in the corpus are of {len(first)} form type(s): " + ", ".join(parts) + "."
    return _graded_answer(kg, ticker, question, text, nodes, "corpus:forms")


def _names(question: str, company: str) -> list[str]:
    """A person's name in the question: capitalised words that are not the company.

    Skips the first word, possessives ("Apple's") and anything in the company's
    own label, so "Which 8-K concerns Tim Cook?" yields ``["Tim", "Cook"]`` and
    "How many 8-Ks does Apple file?" yields nothing.
    """
    own = {w.lower() for w in re.findall(r"[A-Za-z]+", company)}
    skip = {"item", "form", "which", "what", "how", "does", "did", "was", "were", "the"}
    found = [m.group(1) for m in re.finditer(r"\b([A-Z][a-z]{2,})\b(?![\'’]s)", question) if m.start() > 0]
    return [w for w in found if w.lower() not in own and w.lower() not in skip][:3]


def _is_fiscal_period_year(question: str) -> bool:
    """"fiscal 2026" / "FY2026" names a fiscal year, not the year a filing was filed."""
    return bool(re.search(r"\b(fiscal|fy)\s?(year\s)?20\d{2}\b|\bq[1-4]\b|\bquarter\b", question, re.I))


# --------------------------------------------------------------------------
# structural
# --------------------------------------------------------------------------

def _sections(kg: Any, question: str, ticker: str) -> Optional[ResolvedAnswer]:
    form = _form(question, "10-K")
    if form == "8-K":
        return None
    year_m = _YEAR.search(question)
    params: dict[str, Any] = {"t": ticker, "ft": form}
    where = ""
    if year_m:
        where, params["fy"] = " AND f.fiscal_year = $fy", int(year_m.group(1))
    rows = kg.execute(
        "MATCH (c:Company {ticker: $t})-[:SUBMITTED]->(f:Filing {form_type: $ft})"
        "-[:CONTAINS_SECTION]->(s:Section) WHERE true" + where + " "
        "RETURN f.fiscal_year, s.id, s.item_code, s.section_title ORDER BY f.fiscal_year DESC",
        params)
    if not rows:
        return None
    latest = rows[0][0]
    secs = [(r[1], str(r[2]), r[3]) for r in rows if r[0] == latest]

    who = _company_label(kg, ticker)
    label = f"{who}'s FY{latest} {form}"
    no = _ITEM_NO.search(question)
    if no and re.search(r"\b(title|called|named|what is item)\b", question, re.I):
        hit = [s for s in secs if s[1].upper() == no.group(1).upper()]
        if len(hit) != 1:
            return None
        sid, code, title = hit[0]
        text = f"Item {code} of {label} is titled \"{title}\" [E1]."
    else:
        q = _tokens(question)
        scored = [(len(_tokens(s[2])), s) for s in secs if _tokens(s[2]) and _tokens(s[2]) <= q]
        if not scored:
            return None
        best = max(n for n, _ in scored)
        top = [s for n, s in scored if n == best]
        if len(top) != 1:
            return None
        sid, code, title = top[0]
        if re.match(r"\s*(does|do|is|are)\b", question, re.I):
            text = f"Yes, {label} has Item {code}, \"{title}\" [E1]."
        else:
            text = f"{label} covers \"{title}\" in Item {code} [E1]."
    nodes = [{"id": sid, "name": f"{ticker} {form} Item {code}", "type": "Section",
              "description": f"{form} FY{latest} Item {code}: {title}"}]
    return _graded_answer(kg, ticker, question, text, nodes, "corpus:sections")


# --------------------------------------------------------------------------
# corpus-wide questions that name no issuer (ticket 15)
# --------------------------------------------------------------------------

def corpus_issuers(kg: Any) -> list[str]:
    """Tickers that have at least one filing in the graph."""
    rows = kg.execute("MATCH (c:Company)-[:SUBMITTED]->(f:Filing) RETURN DISTINCT c.ticker ORDER BY c.ticker")
    return [str(r[0]) for r in rows if r and r[0]]


def resolve_corpus_scope(kg: Any, question: str, question_type: str) -> Optional[ResolvedAnswer]:
    """Answer a corpus-wide question as one separate answer per issuer, or ``None``.

    Company isolation is kept by construction: each issuer is resolved alone by
    :func:`resolve_corpus_answer`, which cites only that issuer's nodes, and the
    results are joined as text. No evidence is ever merged across issuers; the
    combined grade then re-checks that no sentence cites another issuer's node.
    All-or-nothing: an issuer the graph cannot answer for makes the whole
    question fall back, so "for each company" is never silently a subset.
    """
    from .provenance import EvidenceRef, SECGradingAdapter, build_evidence

    if question_type not in ("corpus_event", "structural") or not question:
        return None
    try:
        tickers = corpus_issuers(kg)
        if not tickers or len(tickers) > MAX_ISSUERS:
            return None
        parts = []
        for t in tickers:
            a = resolve_corpus_answer(kg, question, t, question_type)
            if a is None:
                return None
            parts.append((t, a))

        nodes: list[dict[str, Any]] = []
        texts: list[str] = []
        owner: dict[str, str] = {}
        for t, a in parts:
            offset = len(nodes)
            texts.append(re.sub(r"\[E(\d+)\]", lambda m: f"[E{int(m.group(1)) + offset}]", a.text))
            for n in a.nodes:
                owner[f"E{len(nodes) + 1}"] = t
                nodes.append(n)
        tag_map = {f"E{i + 1}": n["id"] for i, n in enumerate(nodes)}
        evidence = build_evidence(nodes, kg, tag_map, [], scope_ticker=None)
        refs = [EvidenceRef.from_evidence(e) for e in evidence]
        # Every cited line must belong to the issuer its sentence is about.
        for e in evidence:
            if (e.source.ticker or "").upper() != owner.get(e.tag, ""):
                return None
        text = "\n\n".join(texts)
        graded = SECGradingAdapter().grade(text, refs, question)
        if graded.gap or graded.invented_tags or graded.misattributed or any(
                v.provenance not in ("STATED", "DERIVED") for v in graded.verdicts):
            return None
        return ResolvedAnswer(text=text, evidence_refs=refs, nodes=nodes, edges=[], tag_map=tag_map,
                              graded=graded, operation="corpus:scope", facts=[])
    except Exception:
        return None


_QUOTED = re.compile(r"""(?<!\w)'(.+?)'(?!\w)|["\u201c](.+?)["\u201d]""")


def unquoted(question: str) -> str:
    """The question without quoted phrases: "'Management's Discussion and Analysis'" is a title, not a company."""
    return _QUOTED.sub(" ", question)


def corpus_scope_applies(question: str, name_spans: list[str]) -> bool:
    """True when a question with no resolvable company is about the corpus itself.

    ``name_spans`` are the name-like phrases found in the *unquoted* question. Any
    left over ("Zorblax") may be a company the user means, so the question is
    **not** about the corpus even if it says "in the corpus": it keeps its
    refusal instead of being answered for every other company.
    """
    return not name_spans
