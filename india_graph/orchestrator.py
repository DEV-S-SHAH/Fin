"""Orchestrates source fetching -> graph building for one company, one session.

Called lazily on the user's first question. Each Source (india_graph.sources:
MCA, NSE, BSE, Yahoo Finance, Google Finance) yields typed records for the
company; GraphWriter maps them onto the in-memory SessionGraph. The most recent
announcement / board-meeting attachments are then parsed into page-cited
DocumentChunk nodes (india_graph.documents). Provenance is assigned later by
retrieval from each node's source: exchanges/MCA = STATED, aggregators =
EXTERNAL, OCR'd pages = INFERRED.

Exchanges key on trading *symbol*, not MCA CIN. The orchestrator resolves
cin -> symbol before calling sources, and SessionGraph stamps the canonical CIN
on every node so provenance/isolation stay correct.

When live sources return nothing (anti-bot, no network), the orchestrator falls
back to bundled fixtures so the full graph -> evidence -> Q&A flow can be
demonstrated offline. Fixtures are clearly marked as sample data.
"""

from __future__ import annotations

import re
from typing import Any

from .config import IndiaConfig
from .documents import DocumentIngester, default_ingester
from .fixtures import load as load_fixture
from .graph import SessionGraph
from .graph_writer import GraphWriter
from .provenance import Evidence, build_evidence, grade_answer
from .records import CompanyRef, Source
from .resolver import TickerCINResolver
from .retrieval import keywords as question_keywords
from .retrieval import retrieve
from .sources import default_sources

#: Sentinel: "use the default LiteParse ingester if LiteParse is installed".
_DEFAULT = object()

#: Attachments parsed per session build (most recent first). Each is a
#: network fetch + parse, so the JIT build stays bounded.
MAX_DOCUMENTS = 6


class IndiaOrchestrator:
    """Builds a SessionGraph for one company from its India sources."""

    def __init__(
        self,
        config: IndiaConfig | None = None,
        resolver: TickerCINResolver | None = None,
        use_fixtures: bool = False,
        sources: list[Source] | None = None,
        document_ingester: DocumentIngester | None | object = _DEFAULT,
        max_documents: int = MAX_DOCUMENTS,
    ) -> None:
        self.config = config or IndiaConfig()
        self.resolver = resolver or TickerCINResolver(config)
        self.use_fixtures = use_fixtures
        self.sources: list[Source] = (
            sources if sources is not None else default_sources(self.config)
        )
        self.documents: DocumentIngester | None = (
            default_ingester(self.config) if document_ingester is _DEFAULT
            else document_ingester  # type: ignore[assignment]
        )
        #: True when documents were wanted but LiteParse isn't installed, so
        #: the build can say why no document pages appear.
        self.documents_unavailable = document_ingester is _DEFAULT and self.documents is None
        self.max_documents = max_documents

    # -- public API ---------------------------------------------------------

    def build_for_cin(self, cin: str, company_name: str = "") -> SessionGraph:
        """Fetch every source for *cin* and build the session graph.

        When *use_fixtures* is True, live sources are skipped entirely and
        only bundled sample fixtures are loaded — useful for offline demos
        and for keeping the graph deterministic.
        """
        graph = SessionGraph(cin=cin, company_name=company_name)
        company_node = graph.add_company(cin=cin, name=company_name, source="MCA")

        if self.use_fixtures:
            self._load_fixtures(graph, cin, company_name)
            self._tag_graph(graph)
            return graph

        # Exchanges key on trading symbol, not CIN; the CIN stays canonical.
        symbol = self.resolver.reverse_resolve(cin) or ""
        graph.set_ticker(symbol)
        company = CompanyRef(cin=cin, symbol=symbol or cin, name=company_name)
        writer = GraphWriter(graph, company_node, self.config)

        for source in self.sources:
            name = getattr(source, "name", type(source).__name__)
            try:
                result = source.fetch(company)
            except Exception as exc:  # noqa: BLE001 — one bad source must not sink the build
                graph.build_errors.append(f"{name}: {exc}")
                continue
            graph.build_errors.extend(f"{name}: {e}" for e in result.errors)
            for record in result.records:
                writer.write(record)

        self._ingest_documents(graph, writer)

        # --- Offline fallback: bundled fixtures (sample data only) ---
        # Only when live sources produced no citable facts at all.
        if not self._has_facts(graph):
            self._load_fixtures(graph, cin, company_name)

        self._tag_graph(graph)
        return graph

    def _ingest_documents(self, graph: SessionGraph, writer: GraphWriter) -> None:
        """Parse the most recent announcement / board-meeting attachments."""
        if self.documents_unavailable and self.max_documents > 0:
            graph.build_errors.append(
                "documents: LiteParse not installed, exchange PDFs skipped "
                "(pip install liteparse)"
            )
        if self.documents is None or self.max_documents <= 0:
            return
        parents = [
            n for n in graph.as_nodes()
            if n.get("type") in ("Announcement", "BoardMeeting") and n.get("source_url")
        ]
        parents.sort(key=lambda n: str(n.get("date") or n.get("meeting_date") or ""), reverse=True)
        seen: set[str] = set()
        for node in parents:
            url = node["source_url"]
            if url in seen:
                continue
            if len(seen) >= self.max_documents:
                break
            seen.add(url)
            result = self.documents.ingest(url)
            if not result.ok or result.document is None:
                graph.build_errors.append(f"document: {result.error}")
                continue
            writer.write_document(node["id"], result.document)

    @staticmethod
    def _has_facts(graph: SessionGraph) -> bool:
        """True if the graph holds anything citable beyond the Company node."""
        return any(n.get("type") != "Company" for n in graph.as_nodes())

    def _tag_graph(self, graph: SessionGraph) -> None:
        """Tag all nodes for evidence building."""
        for idx, node in enumerate(graph.as_nodes(), start=1):
            graph.tag_node(f"E{idx}", node["id"])

    # -- fixtures -----------------------------------------------------------

    def _load_fixtures(self, graph: SessionGraph, cin: str, company_name: str) -> None:
        """Load bundled sample data when live scraping returned nothing.

        Fixtures are clearly sample data — they let the graph, evidence and
        Q&A flow be demonstrated offline without hitting NSE/BSE/MCA.
        """
        payload = load_fixture(cin)
        if payload is None:
            return
        graph.fixture = True

        # Company master
        master = payload.get("mca_company", {})
        if master:
            graph.graph.nodes[graph.find_company_node() or graph.add_company(cin, company_name)].update({
                "sector": master.get("sector", ""),
                "industry": master.get("industry", ""),
                "date_of_incorporation": master.get("date_of_incorporation", ""),
                "registered_office_address": master.get("registered_office_address", ""),
                "source": "MCA (fixture)",
            })

        # Announcements
        for ann in payload.get("announcements", []):
            ann_node = graph.add_announcement(
                title=ann.get("title", ""),
                date=ann.get("date", ""),
                category=ann.get("category", ""),
                source_url=ann.get("attachment", ""),
                source=ann.get("source", "NSE"),
            )
            comp = graph.find_company_node()
            if comp:
                graph.has_announcement(comp, ann_node)

        # Financial metrics
        for fin in payload.get("financials", []):
            metric_node = graph.add_metric(
                metric_name=fin.get("metric_name", ""),
                value=fin.get("value"),
                scale=fin.get("scale", "INR"),
                unit=fin.get("unit", "INR"),
                period=fin.get("period", ""),
                fiscal_year=fin.get("fiscal_year", ""),
                cin=cin,
                ticker=fin.get("ticker", ""),
            )
            comp = graph.find_company_node()
            if comp:
                graph.reports_metric(
                    comp, metric_node,
                    value=fin.get("value"),
                    description=fin.get("description", ""),
                )

    # -- Q&A ---------------------------------------------------------------

    def answer(self, graph: SessionGraph, question: str) -> dict[str, Any]:
        """Produce a deterministic, provenance-grounded answer for *question*.

        Retrieves relevant evidence from the graph, renders a short answer,
        and grades it. Returns a dict suitable for the API response.
        """
        evidence = retrieve(graph, question)
        nodes = graph.as_nodes()
        edges = graph.as_edges()
        tag_map = graph.tag_map()
        # Rebuild full evidence for grading context (all nodes, not just retrieved).
        full_evidence = build_evidence(nodes, edges, tag_map)

        answer_parts: list[str] = []
        citations = []

        # Determine whether the graph has any citable facts beyond the
        # Company node (announcements or financial metrics). If not, there
        # is genuinely no data to answer with — report GAP clearly instead
        # of just echoing the company name.
        has_facts = self._has_facts(graph)

        if evidence and has_facts:
            # No periods in the intro: "Pvt. Ltd." would otherwise split off an
            # uncited sentence, which the grader scores as GAP.
            answer_parts.append(f"Here's what I found for {cin_label(graph).replace('.', '')}:")
            kws = question_keywords(question)
            for ev in evidence:
                answer_parts.append(render_evidence_line(ev, kws))
                citations.append({
                    "tag": ev.tag,
                    "text": ev.text,
                    "source": ev.source.cite(),
                    "url": ev.source.url,
                    "page": ev.source.page,
                })
        else:
            answer_parts.append(
                f"No citable financial data found yet for {cin_label(graph)} ({graph.cin}). "
                "This is reported as GAP — no figures were fabricated."
            )
            citations.append({"tag": "GAP", "text": "No citable evidence found.", "source": ""})

        answer = "\n".join(answer_parts)
        graded = grade_answer(answer, full_evidence, question=question)

        return {
            "answer": answer,
            "verdict": graded.verdict,
            "citations": citations,
            "evidence": [
                {
                    "tag": ev.tag,
                    "text": ev.text,
                    "provenance": ev.provenance,
                    "source": ev.source.cite(),
                    "kind": ev.kind,
                    "url": ev.source.url,
                    "page": ev.source.page,
                }
                for ev in full_evidence
            ],
            "violations": graded.violations(),
        }


#: Same sentence boundary the grader uses (provenance.grade_answer).
_SENTENCE_END = re.compile(r"[.!?]+(?=\s|$)")


def render_evidence_line(ev: Evidence, keywords: list[str] | None = None) -> str:
    """One answer bullet in which *every* sentence carries the evidence's tag.

    The grader scores sentence by sentence. A multi-sentence evidence text
    with one tag would leave uncited sentences (graded GAP), and several
    bullets run together as one sentence would let a STATED citation mask an
    EXTERNAL one. Ending each piece with its own ``[tag].`` keeps the graded
    provenance equal to the evidence's provenance.
    """
    pieces = [p.strip() for p in _SENTENCE_END.split(ev.text or "") if p.strip()]
    if ev.kind == "document_page" and len(pieces) > 3:
        # A page is long: quote only the sentences the question is about.
        hits = [p for p in pieces if any(k in p.lower() for k in (keywords or []))]
        pieces = hits[:3] or pieces[:2]
    if not pieces:
        pieces = [ev.source.label or ev.tag]
    body = " ".join(f"{p} [{ev.tag}]." for p in pieces[:-1])
    last = f"{pieces[-1]} [{ev.tag}] ⟵ {ev.source.cite()}."
    return f"• {body} {last}".replace("•  ", "• ")


def cin_label(graph: SessionGraph) -> str:
    """A display label for the graph's company."""
    return graph.company_name or graph.cin


def build_graph_for_session(session_id: str, cin: str, company_name: str = "",
                            config: IndiaConfig | None = None,
                            resolver: TickerCINResolver | None = None,
                            use_fixtures: bool = False) -> SessionGraph:
    """Convenience: build a SessionGraph for a session's company."""
    orch = IndiaOrchestrator(config=config, resolver=resolver, use_fixtures=use_fixtures)
    return orch.build_for_cin(cin, company_name)
