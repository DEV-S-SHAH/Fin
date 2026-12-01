"""Typed records that Source modules yield, and the Source seam itself.

A Source knows one origin (NSE, BSE, MCA, Yahoo Finance, ...) and how to turn
its payloads into these records. It knows nothing about the session graph:
:mod:`india_graph.graph_writer` owns the mapping from record to graph nodes.

Records never carry a CIN. The writer stamps the session's CIN on every node,
so a source cannot attribute a fact to a different company.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class CompanyRef:
    """The company a session is about: canonical CIN plus its exchange symbol."""

    cin: str
    symbol: str
    name: str = ""


@dataclass(frozen=True)
class CompanyMaster:
    """Registry facts about the company (MCA). Blank fields never overwrite."""

    fields: dict[str, Any]
    source: str


@dataclass(frozen=True)
class Announcement:
    """A corporate announcement filed with an exchange."""

    title: str
    date: str
    category: str
    source: str
    source_url: str = ""
    description: str = ""


@dataclass(frozen=True)
class BoardMeeting:
    """A board meeting intimation: when the board meets and why."""

    meeting_date: str
    purpose: str
    source: str
    description: str = ""
    source_url: str = ""


@dataclass(frozen=True)
class ResultFiling:
    """A financial-results filing (quarterly/half-yearly/annual) on an exchange."""

    period: str            # "Quarterly", "Half-Yearly", "Annual"
    period_start: str      # ISO date
    period_end: str        # ISO date
    source: str
    audited: str = ""
    consolidated: str = ""
    filing_date: str = ""
    source_url: str = ""   # XBRL / PDF


@dataclass(frozen=True)
class Metric:
    """One reported figure (revenue, net income, last price, ...)."""

    name: str
    value: Any
    source: str
    unit: str = "INR"
    period: str = ""
    description: str = ""


Record = CompanyMaster | Announcement | BoardMeeting | ResultFiling | Metric


@dataclass
class SourceResult:
    """What one Source returned: records plus any non-fatal errors."""

    source: str
    records: list[Record] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class Source(Protocol):
    """One origin of company facts. Must not raise for ordinary failures."""

    name: str

    def fetch(self, company: CompanyRef) -> SourceResult: ...
