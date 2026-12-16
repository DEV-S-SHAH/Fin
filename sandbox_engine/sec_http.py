"""The one place SEC (and EDGAR) are reached over HTTP.

Everything that reads ``www.sec.gov`` or ``data.sec.gov`` calls
:func:`sec_get` through this module (``sec_http.sec_get(...)``, never a
``from`` import), so a test that must stay offline replaces exactly one name.
The SSRF allow-list applies to every request (AGENTS.md section 8).
"""

from __future__ import annotations

import gzip
import os
import random
import re
import time
import urllib.error
from typing import Callable

__all__ = [
    "SecUserAgentError",
    "compliant_user_agent",
    "sec_get",
    "sec_get_with_backoff",
    "sec_headers",
]

DEFAULT_SEC_USER_AGENT = "FinancialGraphRAG contact@domain.com"


def sec_headers() -> dict[str, str]:
    return {
        # A blank value (``SEC_USER_AGENT=`` in .env) is "not set": SEC refuses a request with no User-Agent.
        "User-Agent": os.environ.get("SEC_USER_AGENT", "").strip() or DEFAULT_SEC_USER_AGENT,
        "Accept-Encoding": "gzip",
    }


def sec_get(url: str, timeout: float) -> bytes:
    from .ssrf import DEFAULT_CONFIG, safe_urlopen, validate_url

    valid, error = validate_url(url, DEFAULT_CONFIG)
    if not valid:
        raise ValueError(f"SSRF validation failed for {url}: {error}")
    with safe_urlopen(url, timeout=timeout, config=DEFAULT_CONFIG, headers=sec_headers()) as resp:
        body = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        return body


# ---------------------------------------------------------------------------
# Bulk fetches (ingestion, not the Tier-1 runtime path)
# ---------------------------------------------------------------------------


class SecUserAgentError(ValueError):
    """``SEC_USER_AGENT`` is missing or is the shipped placeholder."""


_CONTACT_RE = re.compile(r"[^\s@]+@[^\s@]+\.[A-Za-z]{2,}")
_PLACEHOLDER_DOMAINS = ("domain.com", "example.com", "example.org", "yourcompany.com")
#: Statuses that mean "try again": rate limit and transient server errors.
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


def compliant_user_agent() -> str:
    """``SEC_USER_AGENT`` if it identifies the caller the way SEC's fair-access policy asks.

    SEC asks every automated client to say who it is: a name and a real contact
    address. The default in :func:`sec_headers` is a placeholder that keeps
    interactive paths working; bulk ingestion refuses it, because SEC blocks
    anonymous clients by address.
    """
    value = os.environ.get("SEC_USER_AGENT", "").strip()
    contact = _CONTACT_RE.search(value)
    name = value[: contact.start()].strip() if contact else ""
    if not contact or not name or value == DEFAULT_SEC_USER_AGENT or contact.group(0).lower().endswith(
        tuple("@" + d for d in _PLACEHOLDER_DOMAINS)
    ):
        raise SecUserAgentError(
            "SEC_USER_AGENT must name the caller and give a real contact address, "
            "e.g. 'Acme Research ops@acme.io'; the placeholder default is refused for bulk fetches."
        )
    return value


def _retry_after(exc: urllib.error.HTTPError) -> float:
    try:
        return max(0.0, float(exc.headers.get("Retry-After") or 0))
    except (AttributeError, TypeError, ValueError):
        return 0.0


def sec_get_with_backoff(
    url: str,
    timeout: float = 30.0,
    *,
    max_attempts: int = 5,
    base_delay: float = 0.5,
    max_delay: float = 30.0,
    sleep: Callable[[float], None] = time.sleep,
    rng: Callable[[], float] = random.random,
) -> bytes:
    """:func:`sec_get` with exponential backoff and jitter.

    Waits ``base_delay * 2**attempt`` scaled by a jitter in [0.5, 1.0), never
    less than a ``Retry-After`` the server sent, never more than ``max_delay``.
    Only 429, 5xx and network errors are retried; a 4xx, an SSRF refusal or a
    non-compliant User-Agent is final. Raises the last error once attempts run out.
    """
    compliant_user_agent()
    for attempt in range(max_attempts):
        try:
            return sec_get(url, timeout)
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRYABLE_STATUS:
                raise
            hinted = _retry_after(exc)
            error: Exception = exc
        except ValueError:
            raise  # SSRF refusal: retrying cannot help
        except OSError as exc:  # timeouts, resets, DNS
            hinted, error = 0.0, exc
        if attempt == max_attempts - 1:
            raise error
        sleep(min(max_delay, max(hinted, base_delay * 2**attempt * (0.5 + rng() / 2))))
    raise AssertionError("unreachable")  # pragma: no cover
