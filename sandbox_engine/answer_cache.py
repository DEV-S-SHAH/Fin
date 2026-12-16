"""A short-lived memory of model-written answers, so a repeated question costs nothing.

The model path takes tens of seconds (a research loop, then the write-up), and the
same question is asked again within minutes: a reload, a follow-up that returns, a
second reader. The graph is a fixed in-memory copy for the life of a server, so the
same question over the same graph, model and mode has the same grounded answer.

Only a finished, graded answer is kept. An error, a refusal that came from a model
that was down, or an answer the grader could not run on is never stored, so a
transient failure cannot be replayed. Entries expire (``ANSWER_CACHE_TTL`` seconds,
0 turns the cache off) and the oldest go first when ``ANSWER_CACHE_MAX`` is reached.
"""

from __future__ import annotations

import copy
import re
import threading
import time
from collections import OrderedDict
from typing import Any, Hashable, Optional

from . import env_settings

TTL_SECONDS = float(env_settings.number("ANSWER_CACHE_TTL", 3600.0))
MAX_ENTRIES = int(env_settings.number("ANSWER_CACHE_MAX", 128))

_lock = threading.Lock()
_entries: "OrderedDict[Hashable, tuple[float, dict[str, Any]]]" = OrderedDict()


def key(question: str, *parts: Any) -> Hashable:
    """Case, spacing and a trailing '?' do not make a different question."""
    words = re.sub(r"[\s?.!]+$", "", " ".join(question.lower().split()))
    return (words, *parts)


def _storable(payload: dict[str, Any]) -> bool:
    return bool(payload.get("answer")) and not payload.get("error") and not payload.get("status")


def get(k: Hashable) -> Optional[dict[str, Any]]:
    """A copy of the stored answer, marked as remembered, or ``None``."""
    if TTL_SECONDS <= 0:
        return None
    with _lock:
        hit = _entries.get(k)
        if hit is None:
            return None
        stored_at, payload = hit
        if time.monotonic() - stored_at > TTL_SECONDS:
            del _entries[k]
            return None
        _entries.move_to_end(k)
        out = copy.deepcopy(payload)
    out["from_memory"] = True
    return out


def put(k: Hashable, payload: dict[str, Any]) -> None:
    if TTL_SECONDS <= 0 or MAX_ENTRIES <= 0 or not _storable(payload):
        return
    with _lock:
        _entries[k] = (time.monotonic(), copy.deepcopy(payload))
        _entries.move_to_end(k)
        while len(_entries) > MAX_ENTRIES:
            _entries.popitem(last=False)


def clear() -> None:
    with _lock:
        _entries.clear()


def stats() -> dict[str, Any]:
    with _lock:
        return {"entries": len(_entries), "max_entries": MAX_ENTRIES, "ttl_seconds": TTL_SECONDS}
