"""In-memory session graph for one company, built just-in-time.

Built lazily on the user's first question, scoped to exactly one company (one
CIN), and destroyed when the session ends or times out. No LadybugDB, no
persistence between sessions — pure NetworkX in memory.

Nodes:
  Company    (cin, name, ticker, isin, sector, industry, exchange, fye_month, fye_day)
  Filing     (filing_id, form_type, filing_date, period_end, fiscal_year, fiscal_period, source_url, source)
  FinancialMetric (metric_id, metric_name, value, scale, unit, period, fiscal_year, fiscal_period)
  Announcement (announcement_id, title, date, category, source_url, source)
  BoardMeeting (meeting_date, purpose, description, source_url, source)
  Document     (source_url, parser, source)
  DocumentChunk (page, text, ocr, source, source_url)

Every node carries the session ``cin`` and a ``search_text`` for retrieval.

Edges:
  Company -[:SUBMITTED]-> Filing
  Filing -[:REPORTS_METRIC]-> FinancialMetric
  Company -[:HAS_ANNOUNCEMENT]-> Announcement
  Company -[:HAS_BOARD_MEETING]-> BoardMeeting
  Announcement|BoardMeeting -[:HAS_DOCUMENT]-> Document -[:HAS_CHUNK]-> DocumentChunk
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import networkx as nx


class SessionGraph:
    """One in-memory graph per user session, scoped to one company (one CIN)."""

    def __init__(self, cin: str, company_name: str = "") -> None:
        self.cin = cin
        self.company_name = company_name
        #: Exchange symbol for the session company (alias of the CIN), if resolved.
        self.ticker = ""
        self.graph = nx.DiGraph()
        self.built_at = datetime.now(timezone.utc).isoformat() + "Z"
        self._node_counter = 0
        #: Nodes that carry citable facts (tag -> node_id) for evidence building.
        self._tag_to_node: dict[str, str] = {}
        #: Edge descriptions for figures that live on relationships.
        self._edge_descriptions: dict[str, list[str]] = {}
        #: Non-fatal errors from sources/documents during the JIT build.
        self.build_errors: list[str] = []
        #: True once bundled SAMPLE fixture data was loaded into this graph.
        self.fixture = False

    # -- node helpers -------------------------------------------------------

    def _next_id(self, prefix: str) -> str:
        self._node_counter += 1
        return f"{prefix}_{self._node_counter}"

    #: Node fields whose text retrieval scores, folded into ``search_text``.
    _SEARCH_FIELDS = (
        "name", "label", "title", "metric_name", "category", "form_type",
        "purpose", "description", "period", "source", "ticker", "text",
    )

    def _add(self, node_id: str, **attrs: Any) -> None:
        """Add a node stamped with the session CIN and its own search text.

        Every node in a session graph belongs to the session's company
        (company isolation), so the CIN is stamped here rather than trusted
        from callers. ``search_text`` is what retrieval scores, so new node
        types are searchable without retrieval knowing their field names.
        """
        attrs["cin"] = self.cin
        if not attrs.get("ticker"):
            attrs["ticker"] = self.ticker
        if not attrs.get("search_text"):
            attrs["search_text"] = " ".join(
                str(attrs[f]) for f in self._SEARCH_FIELDS if attrs.get(f)
            )
        self.graph.add_node(node_id, **attrs)

    def set_ticker(self, ticker: str) -> None:
        """Record the session company's symbol; stamped on nodes added later."""
        self.ticker = ticker
        node = self.find_company_node()
        if node:
            self.graph.nodes[node]["ticker"] = ticker

    def add_company(self, cin: str, name: str, **metadata: Any) -> str:
        node_id = self._next_id("Company")
        self._add(
            node_id,
            type="Company",
            id=node_id,
            cin=cin,
            name=name,
            label=name,
            **metadata,
        )
        return node_id

    def add_filing(
        self,
        form_type: str,
        filing_date: str,
        period_end: str = "",
        fiscal_year: int | str = "",
        fiscal_period: str = "",
        source_url: str = "",
        source: str = "",
    ) -> str:
        node_id = self._next_id("Filing")
        self._add(
            node_id,
            type="Filing",
            id=node_id,
            form_type=form_type,
            filing_date=filing_date,
            period_end=period_end,
            fiscal_year=fiscal_year,
            fiscal_period=fiscal_period,
            source_url=source_url,
            source=source,
            label=f"{form_type} {filing_date}".strip(),
        )
        return node_id

    def add_metric(
        self,
        metric_name: str,
        value: Any = None,
        scale: str = "",
        unit: str = "",
        period: str = "",
        fiscal_year: int | str = "",
        fiscal_period: str = "",
        cin: str = "",
        ticker: str = "",
        source: str = "",
    ) -> str:
        node_id = self._next_id("Metric")
        self._add(
            node_id,
            type="FinancialMetric",
            id=node_id,
            metric_name=metric_name,
            value=value,
            scale=scale,
            unit=unit,
            period=period,
            fiscal_year=fiscal_year,
            fiscal_period=fiscal_period,
            cin=cin,
            ticker=ticker,
            source=source,
            label=metric_name,
        )
        return node_id

    def add_announcement(
        self,
        title: str,
        date: str = "",
        category: str = "",
        source_url: str = "",
        source: str = "",
    ) -> str:
        node_id = self._next_id("Announcement")
        self._add(
            node_id,
            type="Announcement",
            id=node_id,
            title=title,
            date=date,
            category=category,
            source_url=source_url,
            source=source,
            label=title,
        )
        return node_id

    def add_board_meeting(
        self,
        meeting_date: str,
        purpose: str,
        description: str = "",
        source_url: str = "",
        source: str = "",
    ) -> str:
        node_id = self._next_id("BoardMeeting")
        self._add(
            node_id,
            type="BoardMeeting",
            id=node_id,
            meeting_date=meeting_date,
            purpose=purpose,
            description=description,
            category="Board Meeting",
            source_url=source_url,
            source=source,
            label=f"Board meeting {meeting_date}: {purpose}".strip(),
        )
        return node_id

    def add_document(self, url: str, parser: str, source: str = "", title: str = "") -> str:
        node_id = self._next_id("Document")
        self._add(
            node_id, type="Document", id=node_id, source_url=url, parser=parser,
            source=source, label=f"Document: {title}" if title else "Document",
            search_text=" ",  # documents are found through their chunks
        )
        return node_id

    def add_document_chunk(self, page: int, text: str, ocr: bool, source: str = "",
                           source_url: str = "") -> str:
        node_id = self._next_id("Chunk")
        self._add(
            node_id, type="DocumentChunk", id=node_id, page=page, text=text, ocr=ocr,
            source=source, source_url=source_url, label=f"page {page}",
            # Scored on its own words only: inheriting the parent's title would
            # pull every page of a document into any question about it.
            search_text=text,
        )
        return node_id

    # -- edge helpers -------------------------------------------------------

    def submit(self, company_node: str, filing_node: str) -> None:
        self.graph.add_edge(company_node, filing_node, rel="SUBMITTED")

    def reports_metric(
        self,
        filing_node: str,
        metric_node: str,
        value: Any = None,
        scale: str = "",
        period: str = "",
        description: str = "",
    ) -> None:
        self.graph.add_edge(
            filing_node,
            metric_node,
            rel="REPORTS_METRIC",
            value=value,
            scale=scale,
            period=period,
            description=description,
        )
        # Figures live on the edge — store description for evidence building.
        if description:
            self._edge_descriptions.setdefault(metric_node, []).append(description)

    def has_announcement(self, company_node: str, announcement_node: str) -> None:
        self.graph.add_edge(company_node, announcement_node, rel="HAS_ANNOUNCEMENT")

    def has_board_meeting(self, company_node: str, meeting_node: str) -> None:
        self.graph.add_edge(company_node, meeting_node, rel="HAS_BOARD_MEETING")

    def has_document(self, parent_node: str, document_node: str) -> None:
        self.graph.add_edge(parent_node, document_node, rel="HAS_DOCUMENT")

    def has_chunk(self, document_node: str, chunk_node: str) -> None:
        self.graph.add_edge(document_node, chunk_node, rel="HAS_CHUNK")

    # -- traversal ----------------------------------------------------------

    def neighbors(self, node_id: str) -> list[str]:
        """Direct neighbors (outgoing edges), used for 1-hop retrieval."""
        return list(self.graph.successors(node_id))

    def find_company_node(self) -> str | None:
        """Return the single Company node id in this session graph."""
        for nid, data in self.graph.nodes(data=True):
            if data.get("type") == "Company":
                return nid
        return None

    def find_metrics(self, metric_name_contains: str = "") -> list[dict[str, Any]]:
        """Return metric nodes, optionally filtered by name substring."""
        out: list[dict[str, Any]] = []
        for nid, data in self.graph.nodes(data=True):
            if data.get("type") != "FinancialMetric":
                continue
            if metric_name_contains and metric_name_contains.lower() not in str(data.get("metric_name", "")).lower():
                continue
            out.append({**data, "id": nid})
        return out

    def find_filings(self) -> list[dict[str, Any]]:
        """Return all filing nodes."""
        return [
            {**data, "id": nid}
            for nid, data in self.graph.nodes(data=True)
            if data.get("type") == "Filing"
        ]

    def find_announcements(self) -> list[dict[str, Any]]:
        """Return all announcement nodes."""
        return [
            {**data, "id": nid}
            for nid, data in self.graph.nodes(data=True)
            if data.get("type") == "Announcement"
        ]

    def find_board_meetings(self) -> list[dict[str, Any]]:
        """Return all board meeting nodes."""
        return [
            {**data, "id": nid}
            for nid, data in self.graph.nodes(data=True)
            if data.get("type") == "BoardMeeting"
        ]

    def as_nodes(self) -> list[dict[str, Any]]:
        """All nodes as dicts, for evidence building."""
        return [
            {**data, "id": nid} for nid, data in self.graph.nodes(data=True)
        ]

    def as_edges(self) -> list[dict[str, Any]]:
        """All edges as dicts, for evidence building."""
        return [
            {
                "source": u,
                "target": v,
                "rel": data.get("rel", ""),
                "description": data.get("description", ""),
                "value": data.get("value"),
                "scale": data.get("scale", ""),
                "period": data.get("period", ""),
            }
            for u, v, data in self.graph.edges(data=True)
        ]

    def tag_node(self, tag: str, node_id: str) -> None:
        """Record that *tag* refers to *node_id* (retriever's tag map)."""
        self._tag_to_node[tag] = node_id

    def tag_map(self) -> dict[str, str]:
        return dict(self._tag_to_node)
