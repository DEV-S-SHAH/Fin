"""One vocabulary for ``MetricFact.period_code``.

Statement-table facts, inline-XBRL facts and Company Facts API rows used to
spell the same idea three ways (``''``/``3M``, ``duration``/``instant``,
``FY``/``instant``), and 1,451 table facts had no code at all. Every fact now
carries exactly one of :data:`PERIOD_CODES`:

``3M`` ``6M`` ``9M`` ``FY``
    A duration of about a quarter, half year, nine months, or a (52/53-week)
    year, by the length of the span.
``instant``
    A point in time (a balance-sheet date; ``start == end``).
``other``
    A duration that is none of the above (a month, two years, five years). It
    is *named*, not left blank: an unknown span is a fact about the number.

The span bands are the ones ``xbrl_companyfacts._period_code`` uses (a test
holds the two equal), so facts read from the HTML and from the API classify the
same span the same way.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

__all__ = [
    "PERIOD_CODES",
    "classify_span",
    "normalize_duration",
    "table_period_code",
]

PERIOD_CODES: tuple[str, ...] = ("3M", "6M", "9M", "FY", "instant", "other")

#: ``(code, min days, max days)`` of a duration. 52- and 53-week years and
#: 13-/14-week quarters all fall inside these bands.
_BANDS: tuple[tuple[str, int, int], ...] = (
    ("3M", 80, 100), ("6M", 170, 195), ("9M", 260, 285), ("FY", 340, 380),
)


def _date(value: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def classify_span(start: Any, end: Any) -> str:
    """Period code of the span ``start``..``end`` (ISO dates).

    No start, or a start equal to the end, is an ``instant``. A span outside
    every band is ``other``. An unreadable *end* is also ``other``: the code is
    never blank.
    """
    stop = _date(end)
    if stop is None:
        return "other"
    begin = _date(start)
    if begin is None or begin == stop:
        return "instant"
    days = (stop - begin).days
    for code, low, high in _BANDS:
        if low <= days <= high:
            return code
    return "other"


def normalize_duration(code: str) -> str:
    """A banner's duration (``3M``, ``12M``, ``FY``, ``""``) as a code, or ``""`` if it names none."""
    token = str(code or "").strip().upper()
    if token in ("3M", "6M", "9M", "FY"):
        return token
    if token == "12M":
        return "FY"
    return "other" if token else ""


_KEY_PREFIX = re.compile(r"^(3M|6M|9M|FY)(?:-|\d)")
_DATED_KEY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FLOW = ("income_statement", "cash_flow")


def table_period_code(duration: str, period_key: str, category: str, form_type: str) -> str:
    """Period code of a statement-table cell. Never blank.

    The column banner's duration wins. Without one the key decides: ``3M-FY2026``
    and ``FY2025`` name their span in the key itself. A bare date has no span at
    all, so it is an ``instant`` -- except a 10-K income or cash-flow statement,
    where an undated-span column is the annual one by the convention every filer
    in the corpus follows. A flow statement elsewhere with no banner has an
    unknown span and is ``other``.
    """
    given = normalize_duration(duration)
    if given:
        return given
    match = _KEY_PREFIX.match(str(period_key or ""))
    if match:
        return match.group(1)
    if _DATED_KEY.match(str(period_key or "")):
        if category in _FLOW:
            return "FY" if str(form_type or "").upper().startswith("10-K") else "other"
        return "instant"
    return "other"
