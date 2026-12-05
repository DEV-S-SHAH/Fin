"""The words that make a question about *text*, not about one reported figure.

"Why did operating margin fall in fiscal 2023?" names a metric and a year, and a
figure lookup would answer it with the margin and no reason. A question that asks
why, how, who, or about a risk or a relationship is answered by what the filing
says, so retrieval must search its narrative whatever numbers the question also
carries. One definition, shared by the classifier (:mod:`question_type`), the
fact parser (:mod:`fact_ask`), the fact resolver and the query plan, so they
cannot disagree about which questions are figure-only.

Pure regexes: no model, no database, no issuer.
"""

from __future__ import annotations

import re
from typing import Optional

__all__ = ["CAUSAL", "RELATION", "RISK", "narrative_cue"]

_I = re.I

#: Asks for a reason. "how did X affect Y" asks for a mechanism; a bare "how did X change" is a figure.
CAUSAL = re.compile(
    r"\bwhy\b|\bwhat (?:caused|drove|led to|explains?|is behind|was behind|'s behind)\b|\bdrove\b|\bdrivers?\b"
    r"|\bdriving\b|\breasons?\b|\bbecause\b|\bdue to\b|\bled to\b|\bexplain\w*|\battribut\w+ to\b"
    r"|\bhow (?:does|do|did|has|have|will|can|could|would|is|are)\b[^?.]{0,80}?"
    r"\b(?:affect\w*|impact\w*|manage\w*|mitigat\w+|address\w*|respond\w*|depend\w*|rel(?:y|ies)|contribut\w+"
    r"|influenc\w+|offset\w*|hedg\w+)\b",
    _I,
)
#: Risk and uncertainty questions: the 10-K answers them in Item 1A, not in a tag.
RISK = re.compile(
    r"\brisks?\b|\brisky\b|\bexposures?\b|\bexposed\b|\buncertaint\w+|\bthreats?\b|\bheadwinds?\b|\bvulnerab\w+"
    r"|\bchallenges\b|\bconcentrations?\b",
    _I,
)
#: Who or what an issuer is connected to. Words like "customers" or "officers" are left out: they
#: also name a figure ("receivables from customers", "number of officers"), so the classifier,
#: which may be generous, adds them itself.
RELATION = re.compile(
    r"\b(?:relationships?|suppliers?|competitors?|subsidiar(?:y|ies)|partners?|partnerships?|vendors?"
    r"|manufacturers?|supply chain|depend(?:s|ent|ence|encies)? on|relies? on|reliance|related[- ]party"
    r"|rivals?|joint ventures?|licensees?|distributors?)\b"
    r"|\bwho (?:does|are|is|supplies|makes|buys)\b",
    _I,
)


def narrative_cue(question: str) -> Optional[str]:
    """The cue that makes *question* a text question (``causal``, ``risk``, ``relation``), or ``None``."""
    q = question or ""
    if CAUSAL.search(q):
        return "causal"
    if RISK.search(q):
        return "risk"
    if RELATION.search(q):
        return "relation"
    return None
