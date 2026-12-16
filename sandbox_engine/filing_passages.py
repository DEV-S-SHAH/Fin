"""Question-ranked passages from every narrative Item of a filing.

Cold start used to read Item 1 (Business) and nothing else, so a question about
risks, litigation, liquidity, debt maturities or capital plans found no text to
quote. The filing HTML is already in hand when Item 1 is sliced; the other
Items sit in the same bytes and slice out in milliseconds.

Two steps, both pure and company-agnostic:

* :func:`read_passages` -- cut the 10-K / 10-Q / 20-F into passages, one Item
  at a time. Tables are kept, flattened to ``label | value | value`` rows,
  because debt maturities, lease commitments and segment results live there.
* :func:`rank_passages` -- score passages against a question: BM25 over this
  filing's own vocabulary (so a word every passage uses counts for little), a
  phrase bonus, and a small prior toward the Items that usually hold the answer.

No provenance is decided here: the caller wraps a passage as ``STATED`` evidence
sourced to the filing it was read from.
"""

from __future__ import annotations

import html
import math
import re
import threading
from collections import Counter, OrderedDict
from dataclasses import dataclass
from typing import Iterable

from .tier1_clean import _SCRIPT_STYLE_RE, PROSPECTUS_FORMS, _clean_markup
from .ufgs_extract import extract_sections, item_slice

__all__ = ["ITEM_TITLES", "Passage", "passages_for", "rank_passages", "read_passages", "sentence_hits",
           "topic_groups"]

#: Items read per form, in filing order. Item 9A / 10-14 add nothing a 10-K body holds.
_ITEMS: dict[str, tuple[str, ...]] = {
    "10-K": ("1", "1A", "3", "5", "7", "7A", "8"),
    "10-Q": ("2", "1A", "3", "1"),   # 10-Q: Part I Item 2 = MD&A, Item 1 = financials; Part II 1A, 1
    "20-F": ("4", "3", "5", "8"),
}
ITEM_TITLES: dict[str, str] = {
    "1": "Business", "1A": "Risk Factors", "3": "Legal Proceedings",
    "5": "Market for Registrant's Common Equity", "7": "Management's Discussion and Analysis",
    "7A": "Quantitative and Qualitative Disclosures About Market Risk",
    "8": "Financial Statements and Supplementary Data", "2": "Management's Discussion and Analysis",
    "4": "Information on the Company",
}
#: A question with this share of its topic terms absent from the filing is not answered from it.
MAX_MISSING_SHARE = 0.5
_TARGET_CHARS = 700
_MAX_CHARS = 1100
_MAX_TABLE_ROWS = 14

_TABLE_RE = re.compile(r"<table\b.*?</table>", re.I | re.S)
_ROW_RE = re.compile(r"<tr\b.*?</tr>", re.I | re.S)
_CELL_RE = re.compile(r"<t[dh]\b.*?</t[dh]>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_SENT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z“\"(])")


#: Item numbers mean different things per form; a 10-Q's Item 2 is MD&A, a 20-F's Item 5 the Operating Review.
_FORM_TITLES: dict[str, dict[str, str]] = {
    "10-K": ITEM_TITLES,
    "10-Q": {"1": "Financial Statements", "2": "Management's Discussion and Analysis", "1A": "Risk Factors",
             "3": "Quantitative and Qualitative Disclosures About Market Risk"},
    "20-F": {"3": "Key Information", "4": "Information on the Company", "5": "Operating and Financial Review",
             "8": "Financial Information"},
}


#: A prospectus has headings, not Items. Each heading is read as the Item whose
#: question-priors it shares, so "what are the risks" reaches "Risk Factors".
_PROSPECTUS_HEADINGS: dict[str, str] = {
    "prospectus summary": "1", "business": "1", "risk factors": "1A",
    "management's discussion and analysis of financial condition and results of operations": "7",
    "summary consolidated financial data": "8", "summary financial data": "8",
    "selected consolidated financial data": "8", "capitalization": "8", "dilution": "5",
    "description of capital stock": "5", "use of proceeds": "7", "executive compensation": "1",
    "legal proceedings": "3", "industry overview": "1", "our business": "1",
}
_PROSPECTUS_TITLES: dict[str, str] = {
    "1": "Business", "1A": "Risk Factors", "3": "Legal Proceedings",
    "5": "Description of Capital Stock", "7": "Management's Discussion and Analysis",
    "8": "Financial Data",
}
_PROSPECTUS_HEADING_RE = re.compile(
    r">(?:\s|&#160;|&nbsp;|&#8217;|&rsquo;)*([A-Za-z][A-Za-z '’,&;#0-9-]{3,100}?)(?:\s|&#160;|&nbsp;)*<")
_PAGE_AFTER = re.compile(r"^\s*\d{1,3}\b")
_MAX_PROSPECTUS_SLICE = 1_500_000


@dataclass(frozen=True)
class Passage:
    item: str          # "1A"
    text: str
    table: bool = False
    form: str = "10-K"

    @property
    def section(self) -> str:
        if self.form in PROSPECTUS_FORMS:
            return _PROSPECTUS_TITLES.get(self.item, "Prospectus")
        title = _FORM_TITLES.get(self.form, {}).get(self.item, "")
        return f"Item {self.item}. {title}".rstrip(". ")


def _cell_text(cell: str) -> str:
    return " ".join(html.unescape(_TAG_RE.sub(" ", cell)).replace("\xa0", " ").split())


def _flatten_table(match: re.Match) -> str:
    """A table as ``<p>`` rows of ``cell | cell``; ``$`` / ``)`` / ``%`` cells glued to their number."""
    rows: list[str] = []
    for row in _ROW_RE.findall(match.group(0)):
        cells = [c for c in (_cell_text(x) for x in _CELL_RE.findall(row)) if c]
        merged: list[str] = []
        for c in cells:
            if merged and c in {")", "%", ")%"}:
                merged[-1] += c
            elif merged and merged[-1] in {"$", "(", "$(", "($"}:
                merged[-1] += c
            else:
                merged.append(c)
        if len(merged) >= 2 and any(ch.isdigit() for ch in "".join(merged)):
            rows.append(" | ".join(merged))
        elif merged:
            rows.append(" ".join(merged))
    return "".join(f"<p>\x01{r}</p>" for r in rows[:400]) if rows else " "


def _passages_of(item: str, raw_slice: str, form: str = "10-K") -> list[Passage]:
    flat = _SCRIPT_STYLE_RE.sub(" ", raw_slice)
    flat = _TABLE_RE.sub(_flatten_table, flat)
    text = _clean_markup(flat)
    out: list[Passage] = []
    prose: list[str] = []
    rows: list[str] = []

    def flush_prose() -> None:
        if not prose:
            return
        joined = " ".join(prose)
        prose.clear()
        cur = ""
        for sentence in _SENT_RE.split(joined):
            if cur and len(cur) + 1 + len(sentence) > _TARGET_CHARS:
                out.append(Passage(item, cur, form=form))
                cur = sentence
            else:
                cur = f"{cur} {sentence}".strip()
        if cur:
            out.append(Passage(item, cur, form=form))

    def flush_rows() -> None:
        for i in range(0, len(rows), _MAX_TABLE_ROWS):
            chunk = rows[i:i + _MAX_TABLE_ROWS]
            body = " ; ".join(chunk)
            if len(body) > _MAX_CHARS * 2:   # cut between rows, never inside a figure
                body = body[:_MAX_CHARS * 2].rsplit(" ; ", 1)[0]
            if len(body) > 40:
                out.append(Passage(item, body, table=True, form=form))
        rows.clear()

    for line in text.splitlines():
        if line.startswith("\x01"):
            flush_prose()
            rows.append(line[1:])
        else:
            flush_rows()
            if len(line) >= 3 and not re.fullmatch(r"(?:table of contents|\d{1,3})", line, re.I):
                prose.append(line)
    flush_prose()
    flush_rows()
    return out


def _prospectus_passages(raw_html: str, form: str) -> list[Passage]:
    """Passages of a prospectus, cut at its own section headings (no Item numbers exist).

    A heading counts only as the whole text of an element and not when a page
    number follows it (a contents entry). Of several headings with one name the
    longest section is the body, not a cross-reference.
    """
    marks: list[tuple[int, str]] = []
    for m in _PROSPECTUS_HEADING_RE.finditer(raw_html):
        name = " ".join(html.unescape(m.group(1)).replace("’", "'").lower().split())
        if name not in _PROSPECTUS_HEADINGS and not (len(name) < 100 and name[:1].isalpha()
                                                      and name == name.strip() and m.group(1).isupper()):
            continue
        after = html.unescape(_TAG_RE.sub(" ", raw_html[m.end():m.end() + 4000])).replace("\xa0", " ")
        if _PAGE_AFTER.match(after):
            continue
        marks.append((m.start(), name))
    best: dict[str, str] = {}
    for i, (pos, name) in enumerate(marks):
        code = _PROSPECTUS_HEADINGS.get(name)
        if code is None:
            continue
        end = next((p for p, n in marks[i + 1:] if n != name and n in _PROSPECTUS_HEADINGS or
                    (p - pos) > _MAX_PROSPECTUS_SLICE), pos + _MAX_PROSPECTUS_SLICE)
        piece = raw_html[pos:min(end, pos + _MAX_PROSPECTUS_SLICE)]
        if len(piece) > len(best.get(code, "")):
            best[code] = piece
    out: list[Passage] = []
    for code, piece in best.items():
        if len(piece) >= 600:
            out.extend(_passages_of(code, piece, form))
    return out


def read_passages(raw_html: str, form: str = "10-K") -> list[Passage]:
    """Every passage of the form's narrative Items. ``[]`` when no Item can be located."""
    form = (form or "10-K").strip().upper()
    if raw_html and form in PROSPECTUS_FORMS:
        return _prospectus_passages(raw_html, form)
    codes = _ITEMS.get(form, _ITEMS["10-K"])
    if not raw_html:
        return []
    sections = extract_sections(raw_html, form)
    found = {s["item_code"] for s in sections.values()}
    out: list[Passage] = []
    for code in codes:
        if code not in found:
            continue
        piece = item_slice(raw_html, sections, code)
        # A contents-page entry resolves to a few hundred bytes; no real Item is that short.
        if len(piece) < 600:
            continue
        out.extend(_passages_of(code, piece, form))
    return out


_CACHE: "OrderedDict[tuple[str, str], list[Passage]]" = OrderedDict()
_CACHE_SIZE = 8
_CACHE_LOCK = threading.Lock()


def passages_for(raw_html: str, form: str, key: str) -> list[Passage]:
    """:func:`read_passages`, remembered per filing (*key*: its accession) for the next question.

    A session asks many questions of one filing; slicing and flattening a 2 MB
    document each time would cost more than ranking does.
    """
    ck = (key or "", (form or "").upper())
    if key:
        with _CACHE_LOCK:
            if ck in _CACHE:
                _CACHE.move_to_end(ck)
                return _CACHE[ck]
    read = read_passages(raw_html, form)
    if key and read:
        with _CACHE_LOCK:
            _CACHE[ck] = read
            while len(_CACHE) > _CACHE_SIZE:
                _CACHE.popitem(last=False)
    return read


# ------------------------------------------------------------------------- ranking
_STOP = frozenset("""a an and are as at be been being by can could do does did for from had has have how if in into is it
its of on or over than that the their them there these they this those to was were what when where which who
whom why will with would about all any each more most much many other out per so some such then very you your
we our us company companies firm business year years annual currently current s""".split())
_SUFFIXES = ("ations", "ation", "ments", "ment", "ities", "ity", "ings", "ing", "ies", "ied", "ed", "es", "s")

#: Question vocabulary -> Items that usually answer it. A prior, never a filter.
_PRIORS: tuple[tuple[re.Pattern, tuple[str, ...]], ...] = tuple(
    (re.compile(p, re.I), items) for p, items in (
        (r"\brisk|could|regulat|privacy|antitrust|cyber|breach|recession|downturn|restrict|"
         r"misinformation|safety|underutili|fail", ("1A",)),
        (r"lawsuit|litigation|legal|fine|settle|liabilit|exposure|investigation|proceeding", ("3", "8", "1A")),
        (r"currency|foreign exchange|interest rate|market risk|hedg", ("7A", "1A")),
        (r"compet|market share|advantage|moat|replicate|switch|pricing power", ("1", "1A")),
        (r"debt|borrow|notes? due|matur|repay|lease|commitment|obligation|contractual", ("8", "7")),
        (r"capital expenditure|capex|expect|outlook|guidance|invest|data cent|infrastructure|"
         r"liquidity|cash flow", ("7",)),
        (r"segment|region|geograph|by product|revenue by", ("8", "7")),
        (r"share|repurchase|buyback|dividend|class [abc]|stockholder|vot", ("5", "8", "1A")),
        (r"employee|headcount|talent|human capital|compensation|stock-based", ("1", "8", "7")),
        (r"tax", ("8", "7")),
    )
)


#: Financial words a question uses where a filing uses another. Keys and values are
#: stems (see :func:`_tokens`); a passage matches a key when it holds the key or
#: any value. Wording only -- no company, product or segment name belongs here.
_SYNONYMS: dict[str, tuple[str, ...]] = {
    "user": ("people", "dap", "map", "mau", "dau", "member", "subscriber"),
    "buyback": ("repurchas",),
    "spend": ("expens", "expenditur", "cost", "invest", "purchas"),
    "invest": ("capital", "expenditur", "purchas", "expens"),
    "lose": ("loss",),
    "profitabl": ("income", "loss", "margin"),
    "profit": ("income", "margin"),
    "lawsuit": ("litigation", "legal", "proceeding", "class"),
    "debt": ("note", "borrowing", "credit", "senior"),
    "borrowing": ("debt", "note", "credit"),
    "insider": ("director", "officer"),
    "dilut": ("issuanc", "issue", "convert"),
    "compensation": ("pay", "salari", "equity", "stock"),
    "headcount": ("employee",),
    "talent": ("employee", "engineer", "retain", "recruit"),
    "price": ("pricing", "impression", "average"),
    "recession": ("econom", "downturn", "macroeconom"),
    "infrastructure": ("data", "center", "server", "network"),
    "due": ("matur", "principal", "payabl"),
    "repay": ("matur", "principal", "payment"),
    "repayment": ("matur", "principal", "payment"),
    "outstanding": ("principal", "aggregate"),
    "buy": ("purchas", "acquir"),
    "sell": ("sale", "dispos"),
}


def _stem(tok: str) -> str:
    for suf in _SUFFIXES:
        if tok.endswith(suf) and len(tok) - len(suf) >= 4:
            tok = tok[: -len(suf)]
            break
    return tok[:-1] if tok.endswith("e") and len(tok) > 4 else tok


def _tokens(text: str) -> list[str]:
    out = []
    for tok in re.findall(r"[a-z0-9][a-z0-9\-]*", re.sub(r"['’]s\b", "", text.lower())):
        if tok in _STOP or len(tok) < 3 and not tok.isdigit():
            continue
        out.append(_stem(tok))
    return out


def _related(term: str, vocab: Iterable[str]) -> set[str]:
    """Vocabulary words that are the term, share its 5-letter stem, or are a listed synonym."""
    pool = {term, *_SYNONYMS.get(term, ())}
    out: set[str] = set()
    for w in vocab:
        for t in pool:
            if w == t or (len(w) >= 5 and len(t) >= 5 and w[:5] == t[:5]):
                out.add(w)
                break
    return out or {term}


def topic_groups(question: str, vocab: Iterable[str] = (), drop_terms: Iterable[str] = ()) -> list[set[str]]:
    """The question's topic terms, each as the set of stems that count as mentioning it."""
    drop = {t for name in drop_terms for t in _tokens(name)}
    terms = [t for t in dict.fromkeys(_tokens(question)) if t not in drop]
    vocab = set(vocab)
    return [_related(t, vocab) if vocab else {t, *_SYNONYMS.get(t, ())} for t in terms]


def sentence_hits(sentence: str, groups: list[set[str]]) -> int:
    """How many of the topic groups *sentence* mentions."""
    toks = set(_tokens(sentence))
    return sum(1 for g in groups if any(w in toks or any(len(w) >= 5 and len(t) >= 5 and w[:5] == t[:5] for t in toks)
                                        for w in g))


def rank_passages(
    passages: Iterable[Passage], question: str, *, limit: int = 8, per_item: int = 4,
    drop_terms: Iterable[str] = (),
) -> list[Passage]:
    """The *limit* passages that best answer *question*, best first.

    ``drop_terms`` are words about the asking, not the topic (the issuer's own
    name: a filing says "we", so a name would match nothing and mislead nothing).
    A passage must hold at least half of the question's topic terms (a term
    counts through its stem and its listed synonyms): below that it merely
    shares a word with the question, and quoting it would answer another one.
    A question half of whose terms the filing never uses gets no passages.
    """
    docs = list(passages)
    if not docs:
        return []
    drop = {t for name in drop_terms for t in _tokens(name)}
    q_terms = [t for t in dict.fromkeys(_tokens(question)) if t not in drop]
    if not q_terms:
        return []
    tokenised = [Counter(_tokens(p.text)) for p in docs]
    vocab = set().union(*(c.keys() for c in tokenised))
    groups = [_related(t, vocab) for t in q_terms]
    lengths = [sum(c.values()) or 1 for c in tokenised]
    avg = sum(lengths) / len(lengths)
    n = len(docs)
    gtf = [[sum(c.get(w, 0) for w in g) for g in groups] for c in tokenised]
    df = [sum(1 for row in gtf if row[i]) for i in range(len(groups))]
    k1, b = 1.4, 0.7
    prior_items = {i for rx, items in _PRIORS if rx.search(question) for i in items}
    q_bigrams = {f"{a} {b_}" for a, b_ in zip(q_terms, q_terms[1:])}
    # A question most of whose topic words appear nowhere in the filing asks about
    # something the filing does not discuss ("exposed to submarine cable risk"):
    # the leftover common words ("exposed", "risk") must not stand in for it. One
    # stray soft word ("money", "biggest") is normal and does not count against it.
    missing = sum(1 for d in df if not d)
    if len(groups) >= 2 and missing / len(groups) >= MAX_MISSING_SHARE:
        return []
    need = max(1, min(2, len(q_terms))) if len(q_terms) < 3 else math.ceil(len(q_terms) / 2)
    scored: list[tuple[float, int]] = []
    for idx, (p, row) in enumerate(zip(docs, gtf)):
        score = 0.0
        matched = 0
        for i, f in enumerate(row):
            if not f:
                continue
            matched += 1
            idf = math.log(1 + (n - df[i] + 0.5) / (df[i] + 0.5))
            score += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * lengths[idx] / avg))
        if matched < need:
            continue
        score *= 1 + 0.35 * (matched / len(q_terms))        # breadth: most of the question's words
        low = " ".join(_tokens(p.text))
        score += 1.5 * sum(1 for bg in q_bigrams if bg in low)  # phrase
        if p.item in prior_items:
            score *= 1.25
        if p.table:
            # A table answers a quantity; for anything else it is rows without a sentence.
            quantity = re.search(r"\bhow (?:much|many)|\bwhen\b|\btotal|\bamount|\bmatur|\bdue\b", question, re.I)
            score *= 1.15 if quantity else 0.6
        scored.append((score, idx))
    scored.sort(key=lambda s: -s[0])
    out: list[Passage] = []
    taken: Counter = Counter()
    seen: set[str] = set()
    for _score, idx in scored:
        p = docs[idx]
        key = p.text[:90].lower()
        if key in seen or taken[p.item] >= per_item:
            continue
        seen.add(key)
        taken[p.item] += 1
        out.append(p)
        if len(out) >= limit:
            break
    return out
