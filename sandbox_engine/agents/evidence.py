"""One evidence ledger per question.

Every tool records what it read here, and the ledger issues the tag. An agent can
only cite a tag it was shown, so provenance stays assigned by code (AGENTS.md
section 2) however many agents take part.
"""

from __future__ import annotations

import html
import threading
from dataclasses import replace
from typing import Any, Iterable

from ..provenance import Evidence

#: One evidence line as an agent reads it. The grader checks the full text.
_LINE_CHARS = 600


class Ledger:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_key: dict[tuple[str, str], Evidence] = {}
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: list[dict[str, Any]] = []

    def add(self, found: Iterable[Evidence]) -> list[Evidence]:
        """Record *found* and return it with this question's tags."""
        out = []
        with self._lock:
            for ev in found:
                key = (ev.source.node_id, ev.text)
                if key not in self._by_key:
                    self._by_key[key] = replace(ev, tag=f"E{len(self._by_key) + 1}")
                out.append(self._by_key[key])
        return out

    def add_graph(self, nodes: Iterable[dict], edges: Iterable[dict]) -> None:
        with self._lock:
            for node in nodes:
                self.nodes.setdefault(node["id"], node)
            self.edges.extend(edges)

    @property
    def evidence(self) -> list[Evidence]:
        with self._lock:
            return list(self._by_key.values())


def lines(found: Iterable[Evidence]) -> str:
    return "\n".join(
        f"[{ev.tag}] {ev.provenance} · {' '.join(html.unescape(ev.text).split())[:_LINE_CHARS]}"
        f"  ⟵ {ev.source.cite()}"
        for ev in found)
