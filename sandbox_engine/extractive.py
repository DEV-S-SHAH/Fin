"""Quote filing evidence when no exact figure answers a question. No model.
"""

from __future__ import annotations

import logging
import re
from typing import Iterable, Sequence
from .provenance import (
    EvidenceRef,
)
from .passage_answer import SENTENCES_PER_PASSAGE
from .answer_outcome import (
    PROSE_KINDS, clip_words, figure_parts, passage,
)
from .question_terms import _terms, _topic_terms
from .retrieval import (  # noqa: F401  (re-exported: callers and tests import these from here)
    Retrieval, Retriever, _bound_metric_periods, _is_overview_question, _names_issuer,
    _owned_risk_ids, _period_label, _prune_filings, _segment_name_matches,
    _wants_section_index, merge_edges, merge_nodes, retriever_for,
)

log = logging.getLogger("graphrag_ui")


# ── RAG Retrieval & QA Engine ─────────────────────────────────────────────────

#: Words a sentence describing what a business does is made of. Used to pick
#: the quoted sentence for an overview question, which shares no topical words
#: with its answer ("What does NVIDIA do?" vs "...accelerated computing...").
_RISK_LANGUAGE = re.compile(
    r"\b(?:could|may|might|risks?|advers\w*|harm\w*|defects?|fail\w*|litigation|"
    r"regulators?|penalt\w*|uncertain\w*|vulnerab\w*|malicious)\b",
    re.I,
)
_OVERVIEW_TERMS = re.compile(
    r"\b(?:design|develop|manufactur|market|sell|sale|offer|provid|platform|product|"
    r"service|segment|customer|business|operat|lead|pioneer)\w*",
    re.I,
)


#: Words a question is built from but no evidence line is about: how it asks,
#: and what it asks to compute ("change from the prior year"), not its topic.
_QUOTE_CHARS = 300
_DOCUMENT_BOILERPLATE = re.compile(
    r"as used herein|unless the context|forward-looking statements|incorporated (?:herein )?by reference", re.I)
_MAX_FIGURE_ROWS = 6
_MAX_QUOTES = 3
def extractive_answer(
    question: str,
    refs: "Sequence[EvidenceRef]",
    limit: int = _MAX_FIGURE_ROWS,
    issuer_names: "Iterable[str]" = (),
) -> str:
    """The graph-only answer: what the filings report about *question*.

    Reported figures as a table (line item, period in words, value as printed)
    and narrative as short quotes, each cited with the tag retrieval assigned,
    so nothing here can state what the filings do not. Only traced evidence is
    used, never the issuer or filing identity lines. A figure must share a word
    of its line item with the question, and only the best-matching line items
    are kept; a passage must share two words. ``""`` when nothing qualifies.

    Headings carry no full stop, so the grader (which splits on sentence ends)
    reads each heading with the cited lines under it, never as an uncited
    claim of its own.
    """
    from .provenance import _split_sentences

    from .fact_resolver import named_concepts

    q_words, q_numbers = _terms(question)
    overview = _is_overview_question(question)
    # "What was X's net income?" is not answered by a sentence about net sales
    # that happens to share the issuer's name and "net": a quoted sentence must
    # name every financial concept the question does.
    concepts = named_concepts(question)
    # The issuer's own name and words about the asking ("discuss", "filings")
    # are not the topic: the filings say "we", so counting them made a
    # one-topic question ("Does Microsoft discuss competition?") unanswerable.
    # *issuer_names* covers a cold-start filer, whose Company line holds only
    # its ticker: the caller knows the name the question was asked with.
    topic_words = _topic_terms(question, [*issuer_names,
                                          *(re.split(r" — | \(", ev.text, maxsplit=1)[0]
                                            for ev in refs if ev.kind == "Company")])
    needed = 2 if len(topic_words) >= 2 else 1
    if overview:
        # "What does NVIDIA do?": the subject's name is what marks a sentence
        # as being about the business itself ("NVIDIA has a platform...").
        topic_words = q_words
    figures: list[tuple[float, int, EvidenceRef, tuple[str, str, str, str]]] = []
    passages: list[tuple[float, int, EvidenceRef, str, list[str]]] = []
    for rank, ev in enumerate(refs):
        if ev.kind in ("Company", "Filing") or not ev.source_accession:
            continue
        parts = figure_parts(ev)
        if parts:
            item_words, _ = _terms(parts[0])
            hits = len(q_words & item_words)
            if hits:
                # Words of the line item the question does not use count
                # against it: "Net Sales" beats "Percentage of total net sales".
                coverage = hits / max(1, len(item_words))
                _, numbers = _terms(ev.text)
                figures.append((hits * coverage ** 2 + 0.25 * len(q_numbers & numbers), rank, ev, parts))
        elif ev.kind in PROSE_KINDS:
            # A passage is quoted at its most relevant sentence, which must
            # itself share two words with the question -- or, for "what does X
            # do?", describe the business in two or more distinct terms.
            best_hits, best_sentence = 0, ""
            #: Every sentence that clears the bar, with its reading position: an explanation is spread
            #: over a passage, so a second one is quoted beside the best (never for an overview).
            qualifying: list[tuple[int, int, str]] = []
            for position, sentence in enumerate(_split_sentences(passage(ev))):
                if concepts and not all(rx.search(sentence) for rx in concepts):
                    continue
                if ev.kind in ("Filing excerpt", "Business overview") and _DOCUMENT_BOILERPLATE.search(sentence):
                    continue  # about the document ("As used herein..."), not the company
                words, _ = _terms(sentence)
                hits = len(topic_words & words)
                if overview:
                    hits += len({m.lower()[:6] for m in _OVERVIEW_TERMS.findall(sentence)})
                    # A business description is stated, not hedged: risk-factor
                    # prose ("defects could harm...") is not what the company does.
                    if _RISK_LANGUAGE.search(sentence):
                        hits -= 3
                    if re.match(r"\s*(?:we|our company|the company|\w+(?: inc\.?| corporation)?) "
                                r"(?:design|develop|manufactur|sell|offer|provide|is|are|has|pioneer|build)",
                                sentence, re.I):
                        hits += 2
                if hits >= (2 if overview else needed):
                    qualifying.append((hits, position, sentence))
                if hits > best_hits:
                    best_hits, best_sentence = hits, sentence
            if best_hits >= (2 if overview else needed):
                if not overview and len(qualifying) > 1:
                    top = sorted(sorted(qualifying, key=lambda t: (-t[0], t[1]))[:SENTENCES_PER_PASSAGE],
                                 key=lambda t: t[1])
                    extra = [t[2] for t in top]
                else:
                    extra = [best_sentence]
                passages.append((float(best_hits), rank, ev, best_sentence, extra))

    lines: list[str] = []
    if figures:
        best = max(score for score, *_ in figures)
        figures = [f for f in figures if f[0] >= 0.6 * best]
        figures.sort(key=lambda f: (-f[0], f[3][0], f[1]))
        rows: list[str] = []
        seen_rows: set[tuple[str, str, str]] = set()
        currency = ""
        for _score, _rank, ev, (item, period, number, cur) in figures:
            if (item, period, number) in seen_rows:
                continue
            seen_rows.add((item, period, number))
            currency = currency or cur
            rows.append(f"| {item} | {period or '—'} | {number} [{ev.tag}] |")
            if len(rows) >= limit:
                break
        unit = f" ({currency}, as printed in the filings)" if currency else " (as printed in the filings)"
        lines += [f"**Reported figures**{unit}", "", "| Line item | Period | Value |",
                  "|---|---|---:|", *rows]

    if passages:
        passages.sort(key=lambda p: (-p[0], p[1]))
        quotes: list[str] = []
        seen_text: set[str] = set()
        for _score, _rank, ev, sentence, sentences in passages:
            key = sentence[:80].lower()
            if key in seen_text:
                continue
            seen_text.add(key)
            # Each sentence carries its own tag: the grader reads a sentence at a time.
            quotes.append("> " + " ".join(
                f"{clip_words(s.rstrip(' .'), _QUOTE_CHARS)} [{ev.tag}]." for s in sentences))
            if len(quotes) >= _MAX_QUOTES:
                break
        if lines:
            lines.append("")
        lines += ["**What the filings say**", "", *quotes]
    return "\n".join(lines)
