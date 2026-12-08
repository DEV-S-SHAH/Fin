"""One evidence ledger per question.

Every tool records what it read here, and the ledger issues the tag. An agent can
only cite a tag it was shown, so provenance stays assigned by code (AGENTS.md
section 2) however many agents take part.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import Any, Iterable

from ..provenance import Evidence, EvidenceRef, _model_line

#: Prose is cut to this many characters for an agent; figures are never cut.
_LINE_CHARS = 600
#: What one question may record. Below the writer's 60,000-character block, so a
#: tag a report cites is always one the writer can read.
_MAX_CHARS = 45_000


class Ledger:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_key: dict[tuple[str, str], Evidence] = {}
        self._chars = 0
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: list[dict[str, Any]] = []

    def add(self, found: Iterable[Evidence]) -> list[Evidence]:
        """Record *found* and return it with this question's tags."""
        out = []
        with self._lock:
            for ev in found:
                key = (ev.source.node_id, ev.text)
                if key not in self._by_key:
                    tagged = replace(ev, tag=f"E{len(self._by_key) + 1}")
                    # The writer's block holds whole figure lines, so count them whole.
                    size = len(EvidenceRef.from_evidence(tagged).block())
                    if self._chars + size > _MAX_CHARS:
                        continue
                    self._chars += size
                    self._by_key[key] = tagged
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
    return "\n".join(_model_line(EvidenceRef.from_evidence(ev), _LINE_CHARS) for ev in found)
