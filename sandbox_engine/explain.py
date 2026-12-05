"""``EXPLAINED_BY``: link each reported number to the prose that discusses it.

Deterministic and model-free (AGENTS.md section 2). For one parsed filing, a
statement line item is linked to the MD&A passages *of the same filing* whose
text names the line item's label as whole words. Nothing here can cross
issuers: both ends come from one :class:`~sandbox_engine.parser.ExtractionResult`.

The link says "this passage discusses this number", not "this passage proves
it": ``score`` (the number of mentions) orders candidates and never changes a
provenance tag, which retrieval assigns from the node's source.
"""

from __future__ import annotations

import re
from typing import Any

__all__ = ["MAX_LINKS_PER_FACT", "explained_by_rows"]

#: Links kept per number: enough to cite, few enough to stay readable.
MAX_LINKS_PER_FACT = 3
#: Item codes that hold management's discussion, per form. 8-K prose is short and
#: all of it is the event's own explanation, so any item counts.
_MDNA_ITEMS = {"10-K": {"7"}, "10-Q": {"2"}}
#: Line items too generic to say anything about a passage ("Other" appears in
#: nearly every paragraph of every filing).
_GENERIC = frozenset({
    "other", "total", "net", "income", "expense", "expenses", "assets", "liabilities",
    "equity", "cash", "tax", "taxes", "interest", "gain", "loss", "change", "other income",
    "other expense", "other assets", "other liabilities", "other income (expense), net",
})
_PERIOD_SUFFIX = re.compile(r"\s*\((?:FY|\d+M|Q\d)[^)]*\)\s*$")


def _label(metric: dict[str, Any]) -> str:
    """The line item's plain-English name: ``canonical_name`` without its
    ``(FY-2025-09-27)`` period suffix. (``reported_label`` is the *column
    header* as printed, not the line item, so it is not used.)"""
    raw = _PERIOD_SUFFIX.sub("", str(metric.get("canonical_name", "")))
    return re.sub(r"\s+", " ", raw).strip().lower()


def explained_by_rows(
    metrics: dict[str, dict[str, Any]],
    chunks: list[dict[str, Any]],
    form_type: str,
) -> list[dict[str, Any]]:
    """``EXPLAINED_BY`` rows for one filing.

    *chunks* are the filing's ``NarrativeChunk`` rows (with ``item_code`` and
    ``text``), in document order. Ties on score break by document order, so the
    output is the same on every run.
    """
    allowed = _MDNA_ITEMS.get(form_type.upper())
    pool = [c for c in chunks if allowed is None or c["item_code"] in allowed]
    rows: list[dict[str, Any]] = []
    for metric_id, metric in metrics.items():
        label = _label(metric)
        if len(label) < 5 or label in _GENERIC:
            continue  # "tax", "other": says nothing about a passage
        pattern = re.compile(r"(?<![a-z0-9])" + re.escape(label) + r"(?![a-z0-9])")
        scored = []
        for chunk in pool:
            hits = len(pattern.findall(str(chunk["text"]).lower()))
            if hits:
                scored.append((-hits, chunk["chunk_index"], chunk["id"], hits))
        for _, _, chunk_id, hits in sorted(scored)[:MAX_LINKS_PER_FACT]:
            rows.append({"from": metric_id, "to": chunk_id,
                         "method": "label-match", "score": float(hits)})
    return rows
