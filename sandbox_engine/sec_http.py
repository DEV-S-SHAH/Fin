"""The one place SEC (and EDGAR) are reached over HTTP.

Everything that reads ``www.sec.gov`` or ``data.sec.gov`` calls
:func:`sec_get` through this module (``sec_http.sec_get(...)``, never a
``from`` import), so a test that must stay offline replaces exactly one name.
The SSRF allow-list applies to every request (AGENTS.md section 8).
"""

from __future__ import annotations

import gzip
import os

__all__ = ["sec_get", "sec_headers"]

DEFAULT_SEC_USER_AGENT = "FinancialGraphRAG contact@domain.com"


def sec_headers() -> dict[str, str]:
    return {
        "User-Agent": os.environ.get("SEC_USER_AGENT", DEFAULT_SEC_USER_AGENT),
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
