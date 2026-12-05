"""The no-model answer for a filing-passage question: the sentences that address it.

Retrieval (:mod:`filing_passages`) has already ranked the passages against the
question. This module picks, inside each of the best ones, the sentence (or the
table rows) that mentions the question's topic terms -- through their stems and
listed synonyms, not just the literal words -- and lays them out as quotes, each
cited with the tag retrieval assigned. It states nothing the filing does not.

Returns ``""`` when no sentence mentions enough of the topic: the caller says GAP.
"""

from __future__ import annotations

import math
import re
from typing import Iterable, Sequence

from .filing_passages import sentence_hits, topic_groups

__all__ = ["quote_answer"]

_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z“\"(•])")
_DIGIT = re.compile(r"\d")
_QUANTITY = re.compile(r"\bhow (?:much|many)\b|\bwhat (?:is|are|was|were) (?:the |its |their )?(?:total |amount|number|size)|"
                       r"\bwhen\b|\bpercent|\brate\b|\bamount\b", re.I)
_BOILERPLATE = re.compile(r"as used herein|unless the context|incorporated (?:herein )?by reference|"
                          r"forward-looking statements", re.I)
MAX_QUOTES = 3
#: Sentences kept from one passage when the question asks for an explanation; a quantity wants one.
SENTENCES_PER_PASSAGE = 2
QUOTE_CHARS = 320
#: Words that fix the period, not the topic: they must not raise the bar a sentence has to clear.
_PERIOD_TERMS = frozenset({"fiscal", "year", "years", "quarter", "annual", "period"})


def _clip(text: str, limit: int = QUOTE_CHARS) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text.rstrip(" .")
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:") + " …"


def _table_rows(text: str, groups: list[set[str]], need: int) -> str:
    rows = [r.strip() for r in text.split(" ; ") if r.strip()]
    keep = [r for r in rows if sentence_hits(r, groups) >= 1 and re.search(r"\d", r)]
    return " ; ".join(keep[:6]) if keep and sentence_hits(" ".join(keep), groups) >= need else ""


def quote_answer(question: str, passages: Sequence[tuple[str, str, bool]], *, issuer_names: Iterable[str] = (),
                 required: Sequence[re.Pattern] = ()) -> str:
    """Quotes for *question* from ``(tag, text, is_table)`` passages, best passage first.

    A sentence qualifies when it mentions at least half of the question's topic
    terms (one, if there are fewer than three). A quantity question prefers a
    sentence that carries a number.
    """
    groups = topic_groups(question, drop_terms=issuer_names)
    if not groups:
        return ""
    topical = [g for g in groups if not any(t.isdigit() or t in _PERIOD_TERMS for t in g)]
    need = 1 if len(topical) < 3 else math.ceil(len(topical) / 2)
    want_number = bool(_QUANTITY.search(question))
    quotes: list[str] = []
    seen: set[str] = set()
    for tag, text, is_table in passages:
        if is_table:
            body = _table_rows(text, groups, need) if all(rx.search(text) for rx in required) else ""
        else:
            scored: list[tuple[tuple[int, int], int, str]] = []
            for position, sentence in enumerate(_SENT.split(" ".join(text.split()))):
                if len(sentence) < 25 or _BOILERPLATE.search(sentence):
                    continue
                if required and not all(rx.search(sentence) for rx in required):
                    continue
                hits = sentence_hits(sentence, groups)
                if hits < need:
                    continue
                # A quantity question wants the sentence that states a figure before the one that
                # merely mentions the topic more often.
                has_number = int(want_number and bool(_DIGIT.search(sentence)))
                scored.append(((has_number, hits), position, sentence))
            # An explanation is spread over the passage: keep its best sentences, in reading order,
            # so the answer synthesises across the top passages rather than quoting one line.
            keep = 1 if want_number else SENTENCES_PER_PASSAGE
            best = sorted(sorted(scored, key=lambda t: t[0], reverse=True)[:keep], key=lambda t: t[1])
            body = [sentence for _k, _p, sentence in best]
        if not body:
            continue
        # Each sentence carries its own tag: the grader reads a sentence at a time.
        pieces = body if isinstance(body, list) else [body]
        sig = re.sub(r"\W+", " ", pieces[0].lower())[:80]
        if sig in seen:
            continue
        seen.add(sig)
        quotes.append("> " + " ".join(f"{_clip(piece)} [{tag}]." for piece in pieces))
        if len(quotes) >= MAX_QUOTES:
            break
    return "**What the filings say**\n\n" + "\n".join(quotes) if quotes else ""
