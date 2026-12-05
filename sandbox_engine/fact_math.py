"""Exact arithmetic over reported figures: delta, percentage change, ratio.

``decimal.Decimal`` throughout, so a 12-digit revenue figure is never rounded by
a float on its way to a difference. Every result carries the arithmetic as text
(``DERIVED`` means the sum is shown, AGENTS.md section 2), and a zero denominator
yields ``None``: a gap is the absence of a number, never 0 or infinity.

Pure functions; which facts to pair, and that both belong to the issuers asked
about, is the caller's job (:mod:`sandbox_engine.hybrid_retrieval`).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Optional

__all__ = ["Computed", "PLACES", "delta", "pct_change", "plain", "ratio"]

#: Decimal places kept on a ratio or percentage change (matches ``derived_metrics.PLACES``).
PLACES = 6
_QUANT = Decimal(1).scaleb(-PLACES)


@dataclass(frozen=True)
class Computed:
    kind: str                # "delta" | "pct_change" | "ratio"
    value: Decimal
    arithmetic: str          # the sum, as a reader would redo it
    unit: str                # unit of ``value``: the operands' for a delta, "pure" otherwise


def plain(x: Decimal) -> str:
    """*x* without exponent or trailing zeros: ``Decimal('4.0E+11')`` -> ``400,000,000,000``."""
    text = f"{x.normalize():,f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def delta(new: Decimal, old: Decimal, unit: str = "USD") -> Computed:
    """``new - old``, exact."""
    value = new - old
    return Computed("delta", value, f"{plain(new)} − {plain(old)} = {plain(value)}", unit)


def pct_change(new: Decimal, old: Decimal) -> Optional[Computed]:
    """``(new - old) / old`` as a fraction; ``None`` when *old* is zero."""
    if old == 0:
        return None
    with localcontext() as ctx:
        ctx.prec = 40
        value = ((new - old) / old).quantize(_QUANT, rounding=ROUND_HALF_EVEN)
    return Computed("pct_change", value, f"({plain(new)} − {plain(old)}) ÷ {plain(old)} = {plain(value)}", "pure")


def ratio(numerator: Decimal, denominator: Decimal) -> Optional[Computed]:
    """``numerator / denominator``; ``None`` when the denominator is zero."""
    if denominator == 0:
        return None
    with localcontext() as ctx:
        ctx.prec = 40
        value = (numerator / denominator).quantize(_QUANT, rounding=ROUND_HALF_EVEN)
    return Computed("ratio", value, f"{plain(numerator)} ÷ {plain(denominator)} = {plain(value)}", "pure")
