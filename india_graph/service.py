"""The India session flow behind the HTTP adapter (``ui/fingraph/india_api.py``).

The adapter validates input and shapes JSON; everything between -- resolving a
pick to a company identity, binding it to a session, building the session
graph, answering -- happens here, so the web layer holds no business logic
(ADR-0001, spec §3).

Identity (spec §4): the CIN is canonical; NSE symbol, BSE code and ISIN are
aliases. A CIN is never guessed. When it cannot be resolved the bind is
refused with ``cin_unresolved: true`` and the would-be key ``ISIN:<isin>``;
binding on the ISIN alone needs the orchestrator to query sources without a
CIN, which is issue 04.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from .config import IndiaConfig
from .directory import CompanyDirectory
from .orchestrator import IndiaOrchestrator
from .resolver import TickerCINResolver
from .session import SessionManager

_ISIN = re.compile(r"^IN[A-Z0-9]{10}$")
_BSE_CODE = re.compile(r"^\d{6}$")


class SessionNotFound(LookupError):
    """The session id is unknown or its TTL expired."""


class CompanyNotBound(RuntimeError):
    """The session has no company bound yet."""


class IndiaService:
    """One process-wide India backend: directory, resolver and sessions."""

    def __init__(
        self,
        config: IndiaConfig | None = None,
        resolver: TickerCINResolver | None = None,
        directory: CompanyDirectory | None = None,
        sessions: SessionManager | None = None,
        orchestrator_factory: Callable[[], IndiaOrchestrator] | None = None,
    ) -> None:
        self.config = config or IndiaConfig()
        self.resolver = resolver or TickerCINResolver(self.config)
        self.directory = directory or CompanyDirectory(config=self.config)
        self.sessions = sessions or SessionManager(self.config)
        self._orchestrator_factory = orchestrator_factory or (
            lambda: IndiaOrchestrator(config=self.config, resolver=self.resolver)
        )

    # -- directory ----------------------------------------------------------

    def search(self, query: str, limit: int) -> dict[str, Any]:
        results = self.directory.search(query, limit)
        return {
            "query": query,
            "results": [
                {
                    "symbol": c.get("symbol", ""),
                    "name": c.get("name", ""),
                    "isin": c.get("isin", ""),
                    "exchange": c.get("exchange", ""),
                }
                for c in results
            ],
            "errors": self.directory.snapshot()["errors"],
        }

    # -- sessions -----------------------------------------------------------

    def create_session(self) -> str:
        return self.sessions.create_session()

    def delete_session(self, session_id: str) -> None:
        if not self.sessions.destroy_session(session_id):
            raise SessionNotFound(session_id)

    def _session(self, session_id: str) -> dict[str, Any]:
        sess = self.sessions.get_session(session_id)
        if sess is None:
            raise SessionNotFound(session_id)
        return sess

    def identify(self, key: str) -> dict[str, Any]:
        """Resolve a symbol / BSE code / ISIN to an India company identity."""
        key = key.strip().upper()
        isin = key if _ISIN.match(key) else ""
        bse_code = key if _BSE_CODE.match(key) else ""
        symbol = "" if (isin or bse_code) else key

        entry = self.directory.find(symbol=symbol or None, isin=isin or None)
        if entry:
            symbol = symbol or (entry.get("symbol", "") if entry.get("exchange") == "NSE" else "")
            isin = isin or entry.get("isin", "")

        cin = None
        if symbol:
            cin = self.resolver.resolve(symbol)
        if cin is None and isin:
            cin = self.resolver.resolve_isin(isin)
        if cin is None and symbol:
            cin = self.resolver.resolve_live(symbol)
        if cin and not symbol:
            symbol = self.resolver.reverse_resolve(cin) or ""

        return {
            "cin": cin or "",
            "nse_symbol": symbol,
            "bse_code": bse_code,
            "isin": isin,
            "cin_unresolved": cin is None,
            "name": (entry or {}).get("name") or symbol or key,
        }

    def bind(self, session_id: str, key: str) -> dict[str, Any]:
        """Bind the session to the company named by *key* and build its graph."""
        self._session(session_id)
        ident = self.identify(key)
        name = ident.pop("name")
        identity = dict(ident)
        if ident["cin_unresolved"]:
            return {
                "ok": False,
                "canonical_key": f"ISIN:{ident['isin']}" if ident["isin"] else None,
                "cin": None,
                "cin_unresolved": True,
                "fixture": False,
                "company_name": name,
                "identity": identity,
                "error": f"CIN not resolved for {key.strip().upper()}; it is never guessed.",
            }

        cin = ident["cin"]
        if not self.sessions.bind_company(session_id, cin, name):
            raise SessionNotFound(session_id)
        graph = self._orchestrator_factory().build_for_cin(cin, name)
        if not self.sessions.set_graph(session_id, graph):
            raise SessionNotFound(session_id)
        return {
            "ok": True,
            "canonical_key": cin,
            "cin": cin,
            "cin_unresolved": False,
            "fixture": graph.fixture,
            "company_name": name,
            "identity": identity,
            "build_errors": list(graph.build_errors),
        }

    def ask(self, session_id: str, question: str) -> dict[str, Any]:
        sess = self._session(session_id)
        graph = sess.get("graph")
        if not sess.get("cin") or graph is None:
            raise CompanyNotBound(session_id)
        self.sessions.record_question(session_id)
        result = self._orchestrator_factory().answer(graph, question)
        result["fixture"] = graph.fixture
        return result

    def graph(self, session_id: str) -> dict[str, Any]:
        sess = self._session(session_id)
        graph = sess.get("graph")
        if not sess.get("cin") or graph is None:
            raise CompanyNotBound(session_id)
        return {
            "cin": graph.cin,
            "company_name": graph.company_name,
            "fixture": graph.fixture,
            "nodes": graph.as_nodes(),
            "edges": graph.as_edges(),
        }

    def stop(self) -> None:
        self.sessions.stop()
