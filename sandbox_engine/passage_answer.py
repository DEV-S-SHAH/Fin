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
QUOTE_CHARS = 320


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
    need = 1 if len(groups) < 3 else math.ceil(len(groups) / 2)
    want_number = bool(_QUANTITY.search(question))
    quotes: list[str] = []
    seen: set[str] = set()
    for tag, text, is_table in passages:
        if is_table:
            body = _table_rows(text, groups, need) if all(rx.search(text) for rx in required) else ""
        else:
            best, best_key = "", (-1, -1)
            for sentence in _SENT.split(" ".join(text.split())):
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
                key = (has_number, hits)
                if key > best_key:
                    best, best_key = sentence, key
            body = best
        if not body:
            continue
        sig = re.sub(r"\W+", " ", body.lower())[:80]
        if sig in seen:
            continue
        seen.add(sig)
        quotes.append(f"> {_clip(body)} [{tag}].")
        if len(quotes) >= MAX_QUOTES:
            break
    return "**What the filings say**\n\n" + "\n".join(quotes) if quotes else ""
