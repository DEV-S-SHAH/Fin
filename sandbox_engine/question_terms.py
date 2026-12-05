"""Question vocabulary: the stems and topic words a question is matched on.

Shared by retrieval (which ranks narrative chunks by the question's topic) and
the extractive answerer, so neither imports the other.
"""

from __future__ import annotations

import re
from typing import Iterable

_QUESTION_STOP_WORDS = frozenset({
    "what", "which", "who", "whom", "when", "where", "why", "how", "was", "were",
    "is", "are", "the", "and", "for", "its", "their", "did", "does", "do", "has",
    "have", "had", "with", "from", "about", "into", "that", "this", "these",
    "there", "tell", "show", "give", "describe", "explain", "list", "main",
    "company", "companies", "can", "could", "would", "should", "much", "many",
    "change", "changes", "changed", "prior", "previous", "year", "years", "fiscal",
    "latest", "last", "recent", "current", "compare", "compared", "versus",
    "around", "regarding",
})
#: Two-letter terms that are topics, not filler ("AI risk", "EV demand").
_SHORT_TERMS = frozenset({"ai", "ev", "fx", "ip"})
_STEM_SUFFIXES = ("ings", "ing", "ions", "ion", "ies", "es", "ed", "s")
#: Words about the asking, not the topic ("does it discuss X in its filings").
_META_WORDS = frozenset({"discuss", "mention", "say", "says", "talk", "disclose", "report",
                         "filing", "filed", "document", "state", "note", "address"})

def _stem(token: str) -> str:
    """Fold "operating", "operations" and "operation" onto one key."""
    for suffix in _STEM_SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 4:
            return token[: -len(suffix)]
    return token


def _terms(text: str) -> tuple[set[str], set[str]]:
    """``(word stems, numbers)`` of *text*, question-shape words left out."""
    words: set[str] = set()
    numbers: set[str] = set()
    for token in re.findall(r"[a-z0-9]+", re.sub(r"['’]s\b", "", text.lower())):
        if token.isdigit():
            numbers.add(token)
        elif (len(token) >= 3 or token in _SHORT_TERMS) and token not in _QUESTION_STOP_WORDS:
            words.add(_stem(token))
    return words, numbers


def _topic_terms(question: str, issuer_names: "Iterable[str]" = ()) -> set[str]:
    """The question's topic stems: no issuer name, no words about the asking.

    "Does Microsoft discuss competition in its filings?" is about competition.
    The filings say "we", not "Microsoft", and every MD&A "discusses", so
    those words matched everything and outranked the topic.
    """
    words, _ = _terms(question)
    names: set[str] = set()
    for name in issuer_names:
        names |= _terms(name or "")[0]
    return words - names - {_stem(w) for w in _META_WORDS}
