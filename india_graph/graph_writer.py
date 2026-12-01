"""Writes typed source records into a SessionGraph.

The one place that knows how each record type becomes graph nodes and edges.
Sources (:mod:`india_graph.records`) know their payloads; the orchestrator
knows the build order; this module knows the graph shape.
"""

from __future__ import annotations

import re
from datetime import date

from .config import IndiaConfig
from .documents import ParsedDocument
from .graph import SessionGraph
from .records import (
    Announcement,
    BoardMeeting,
    CompanyMaster,
    Metric,
    Record,
    ResultFiling,
)

#: Longest chunk of page text written as one citable node.
MAX_CHUNK_CHARS = 1200


def split_page(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    """Split page text into chunks at sentence boundaries, each <= *max_chars*.

    A single sentence longer than *max_chars* is kept whole rather than cut
    mid-figure.
    """
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", " ".join(text.split())) if s.strip()]
    chunks: list[str] = []
    current = ""
    for sentence in sentences:
        if current and len(current) + 1 + len(sentence) > max_chars:
            chunks.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        chunks.append(current)
    return chunks


def fiscal_year_for(iso_date: str, fye_month: int, fye_day: int) -> int | None:
    """Fiscal year (named by the calendar year it ends in) containing *iso_date*.

    With India's March 31 year end, 2026-09-30 falls in FY2027 and
    2027-03-31 still falls in FY2027. Returns None for unparseable dates.
    """
    try:
        d = date.fromisoformat((iso_date or "")[:10])
    except ValueError:
        return None
    return d.year if (d.month, d.day) <= (fye_month, fye_day) else d.year + 1


class GraphWriter:
    """Maps records onto one company's session graph."""

    def __init__(self, graph: SessionGraph, company_node: str, config: IndiaConfig) -> None:
        self.graph = graph
        self.company_node = company_node
        self.config = config

    def write(self, record: Record) -> str | None:
        """Write one record; returns the node it created (None for updates)."""
        if isinstance(record, CompanyMaster):
            self._company_master(record)
            return None
        if isinstance(record, Announcement):
            return self._announcement(record)
        if isinstance(record, BoardMeeting):
            return self._board_meeting(record)
        if isinstance(record, ResultFiling):
            return self._result_filing(record)
        if isinstance(record, Metric):
            return self._metric(record)
        raise TypeError(f"GraphWriter cannot write {type(record).__name__}")

    # -- per record type ----------------------------------------------------

    def _company_master(self, rec: CompanyMaster) -> None:
        node = self.graph.graph.nodes[self.company_node]
        for key, value in rec.fields.items():
            if value in (None, ""):
                continue  # populated fields are never overwritten by blanks
            if key == "company_name":
                if not self.graph.company_name:
                    self.graph.company_name = value
                    node["name"] = node["label"] = value
                continue
            node[key] = value

    def _announcement(self, rec: Announcement) -> str | None:
        if not rec.title:
            return None
        nid = self.graph.add_announcement(
            title=rec.title, date=rec.date, category=rec.category,
            source_url=rec.source_url, source=rec.source,
        )
        if rec.description:
            self.graph.graph.nodes[nid]["description"] = rec.description
        self.graph.has_announcement(self.company_node, nid)
        return nid

    def _board_meeting(self, rec: BoardMeeting) -> str | None:
        if not rec.meeting_date and not rec.purpose:
            return None
        nid = self.graph.add_board_meeting(
            meeting_date=rec.meeting_date, purpose=rec.purpose,
            description=rec.description, source_url=rec.source_url, source=rec.source,
        )
        self.graph.has_board_meeting(self.company_node, nid)
        return nid

    def _result_filing(self, rec: ResultFiling) -> str:
        fy = fiscal_year_for(rec.period_end, self.config.fye_month, self.config.fye_day)
        nid = self.graph.add_filing(
            form_type=f"{rec.period} Financial Results".strip(),
            filing_date=rec.filing_date,
            period_end=rec.period_end,
            fiscal_year=fy if fy is not None else "",
            fiscal_period=rec.period,
            source_url=rec.source_url,
            source=rec.source,
        )
        node = self.graph.graph.nodes[nid]
        node.update({
            "period_start": rec.period_start,
            "audited": rec.audited,
            "consolidated": rec.consolidated,
            "description": " ".join(
                p for p in (rec.audited, rec.consolidated, rec.period, "results for period",
                            rec.period_start, "to", rec.period_end) if p
            ),
        })
        self.graph.submit(self.company_node, nid)
        return nid

    def _metric(self, rec: Metric) -> str | None:
        if rec.value is None:
            return None
        # A dated period (quarter end) gets the company's fiscal year.
        fy = fiscal_year_for(rec.period, self.config.fye_month, self.config.fye_day)
        nid = self.graph.add_metric(
            metric_name=f"{rec.source} {rec.name}".strip(),
            value=rec.value, scale=rec.unit, unit=rec.unit, period=rec.period,
            fiscal_year=fy if fy is not None else "",
            source=rec.source,
        )
        description = rec.description or (
            f"{rec.source} {rec.name} {rec.value}"
            + (f" ({rec.period})" if rec.period else "")
        )
        self.graph.reports_metric(self.company_node, nid, value=rec.value,
                                  description=description)
        return nid

    def write_document(self, parent_node: str, doc: ParsedDocument) -> list[str]:
        """Attach a parsed document under *parent_node*; returns its chunk nodes.

        Chunks inherit the parent's source (the exchange that published the
        attachment) and keep their page number and OCR flag for provenance.
        """
        parent = self.graph.graph.nodes[parent_node]
        source = parent.get("source", "")
        doc_node = self.graph.add_document(doc.url, doc.parser, source=source,
                                           title=parent.get("title") or parent.get("purpose", ""))
        self.graph.has_document(parent_node, doc_node)
        chunk_nodes: list[str] = []
        for page in doc.pages:
            for text in split_page(page.text):
                nid = self.graph.add_document_chunk(page.page, text, page.ocr,
                                                    source=source, source_url=doc.url)
                self.graph.has_chunk(doc_node, nid)
                chunk_nodes.append(nid)
        return chunk_nodes
