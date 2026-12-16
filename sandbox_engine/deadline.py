"""One time limit for a question, seen by every outside call made for it.

``within`` sets it, ``remaining`` and ``expired`` read it. It is a context
variable: work moved to another thread keeps it only when the context is copied
(``contextvars.copy_context().run``).
"""

from __future__ import annotations

import contextlib
import time
from contextvars import ContextVar
from typing import Iterator, Optional

__all__ = ["expired", "remaining", "within"]

_END: ContextVar[Optional[float]] = ContextVar("fingraph_deadline", default=None)


@contextlib.contextmanager
def within(seconds: float) -> Iterator[None]:
    """Run the block under a limit of *seconds*; a tighter outer limit still holds."""
    end, outer = time.monotonic() + seconds, _END.get()
    token = _END.set(end if outer is None else min(end, outer))
    try:
        yield
    finally:
        _END.reset(token)


def remaining(cap: float = float("inf")) -> float:
    """Seconds left, never more than *cap* and never below zero."""
    end = _END.get()
    return cap if end is None else max(0.0, min(cap, end - time.monotonic()))


def expired() -> bool:
    return remaining() <= 0
