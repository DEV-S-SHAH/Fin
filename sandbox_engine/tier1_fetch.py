"""Runtime SEC EDGAR fetching module for Tier 1 Cold Start.

Strictly enforces:
- Hard 2.5s total timeout SLA.
- Sockets timeout at 2.0s max.
- Zero silent drops (typed exceptions: FetchError, FetchTimeoutError,
  EDGARRateLimitError / RateLimitError, FilingNotFoundError).
- HTTP 429 Retry-After parsing with single jittered retry within budget.
- SSRF protection for all outbound requests.
"""

from __future__ import annotations

import gzip
import hashlib
import threading
import zlib
import json
import logging
import os
import random
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional, Sequence

from .observability import (
    get_request_id,
    record_sec_fetch,
    record_retry,
    record_external_api_failure,
    record_rate_limit_rejection,
    new_span_id,
)
from .cache_budget import DiskCache
from .ssrf import DEFAULT_CONFIG, safe_urlopen, validate_url
from .config import env_number

log = logging.getLogger("graphrag.sec")


class FetchError(Exception):
    """Base exception for SEC EDGAR runtime fetching errors."""
    pass


class FetchTimeoutError(FetchError, TimeoutError):
    """Raised when fetching exceeds the SLA timeout budget."""
    pass


class EDGARRateLimitError(FetchError):
    """Raised when SEC EDGAR returns HTTP 429 Too Many Requests."""
    pass


#: Alias for EDGARRateLimitError
RateLimitError = EDGARRateLimitError


class TransientFetchError(FetchError):
    """EDGAR was unreachable or failed server-side (network error, HTTP 5xx).

    Asking again may succeed, unlike a blocked URL or a filing that does not
    exist. See :func:`is_transient`.
    """
    pass


def is_transient(exc: BaseException) -> bool:
    """Whether retrying the same fetch later may succeed.

    Timeouts, rate limits and outages are transient. A missing filing, an SSRF
    block or an unparseable document are not: retrying them only repeats the
    failure, so a caller must not promise the reader that asking again helps.
    """
    return isinstance(exc, (FetchTimeoutError, EDGARRateLimitError, TransientFetchError))


class FilingNotFoundError(FetchError):
    """Raised when no matching filing or document could be found."""
    pass


DEFAULT_SEC_USER_AGENT = "FinancialGraphRAG contact@domain.com"


def user_agent_advice(user_agent: Optional[str]) -> Optional[str]:
    """What to tell the operator when SEC would see no real contact, else ``None``.

    SEC's fair-access policy asks automated clients to declare who they are, and
    it throttles undeclared traffic. The shipped default is a placeholder, so a
    deployment that never set ``SEC_USER_AGENT`` is fetching as an anonymous bot.
    """
    value = (user_agent or "").strip()
    if value and value != DEFAULT_SEC_USER_AGENT and "contact@domain.com" not in value:
        return None
    return (
        "SEC_USER_AGENT is not set to a real contact, so EDGAR sees a placeholder "
        "client and may throttle it, which shows up as slow or timed-out filing "
        "fetches. Set it to 'AppName your-contact@your-domain' "
        "(https://www.sec.gov/os/accessing-edgar-data)."
    )


MAX_TOTAL_BUDGET_SECONDS = 2.5
MAX_SOCKET_TIMEOUT_SECONDS = 2.0

#: The most of one filing document the Tier-1 fetch reads. A newly listed
#: issuer's prospectus is 14 MB and could not arrive inside the 2.5 s budget,
#: but every section the cold start slices sits near the front (Anthropic's
#: Prospectus Summary body starts at byte 232,431), so the stream is read to
#: this size and closed. Override with TIER1_MAX_DOCUMENT_BYTES.
MAX_DOCUMENT_BYTES = env_number("TIER1_MAX_DOCUMENT_BYTES", 4000000)
_READ_CHUNK = 64 * 1024

#: How long a cached submissions index is trusted. It changes when the issuer
#: files something new; a filing document never changes once filed, so it is
#: cached without expiry. Override with TIER1_SUBMISSIONS_TTL.
SUBMISSIONS_TTL_SECONDS = env_number("TIER1_SUBMISSIONS_TTL", 900.0)
#: SEC's ticker list changes daily at most.
TICKER_LIST_TTL_SECONDS = 24 * 60 * 60

#: Narrative sources for cold start, most authoritative first. Periodic
#: reports beat a prospectus; the final prospectus (424B4/424B1) beats the
#: registration statement it superseded. 40-F is left out: its primary
#: document is a cover page around an exhibit, with no narrative to slice.
COLDSTART_FORM_PREFERENCE: tuple[str, ...] = (
    "10-K", "20-F", "10-Q",
    "424B4", "424B1", "S-1/A", "S-1", "F-1/A", "F-1",
)

#: Built-in CIK mappings for major issuers
DEFAULT_TICKER_CIK: dict[str, str] = {
    "AAPL": "0000320193",
    "MSFT": "0000789019",
    "NVDA": "0001045810",
    "RIVN": "0001874178",
    "TSLA": "0001318605",
    "AMZN": "0001018724",
    "GOOG": "0001652044",
    "GOOGL": "0001652044",
    "META": "0001326801",
    "NFLX": "0001065280",
    "JPM": "0000019617",
}


class SECRuntimeFetcher:
    """Production runtime fetcher for SEC EDGAR submissions and filings."""

    def __init__(
        self,
        user_agent: Optional[str] = None,
        max_document_bytes: int = MAX_DOCUMENT_BYTES,
        cache_dir: Optional[str | os.PathLike[str]] = None,
        submissions_ttl: float = SUBMISSIONS_TTL_SECONDS,
        total_budget: float = MAX_TOTAL_BUDGET_SECONDS,
        socket_timeout: float = MAX_SOCKET_TIMEOUT_SECONDS,
    ) -> None:
        # A blank ``SEC_USER_AGENT=`` in .env counts as unset: SEC refuses an empty User-Agent.
        self.user_agent = (user_agent or os.environ.get("SEC_USER_AGENT", "").strip()
                           or DEFAULT_SEC_USER_AGENT)
        self._cik_cache: dict[str, str] = dict(DEFAULT_TICKER_CIK)
        self.max_document_bytes = max_document_bytes
        #: Opt-in disk cache. ``None`` (the default, and every test) writes
        #: nothing; the query server passes a directory.
        self.cache_dir = Path(cache_dir) if cache_dir else None
        #: Keeps the folder under FINGRAPH_CACHE_MAX_MB, evicting what was used longest ago.
        self._budget = DiskCache(self.cache_dir) if self.cache_dir else None
        self.submissions_ttl = submissions_ttl
        #: The Tier-1 SLA by default. Only a background cache warm-up -- which
        #: no reader waits on -- constructs a fetcher with a larger budget.
        self.total_budget = total_budget
        self.socket_timeout = socket_timeout

    # -- cache ------------------------------------------------------------
    def _cache_path(self, kind: str, key: str) -> Optional[Path]:
        if self.cache_dir is None:
            return None
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        return self.cache_dir / f"{kind}-{digest}.bin"

    def _cache_get(self, path: Optional[Path], ttl: Optional[float] = None) -> Optional[bytes]:
        if path is None:
            return None
        try:
            if ttl is not None and time.time() - path.stat().st_mtime > ttl:
                return None
            data = path.read_bytes()
            os.utime(path)  # a read is a use, for the cache's least-recently-used eviction
            return data
        except OSError:
            return None

    def _document_get(self, path: Optional[Path]) -> Optional[tuple[bytes, bool]]:
        """``(body, truncated)`` when the cached copy serves this fetcher's cap.

        A complete copy always serves. A cut copy serves only a fetcher whose
        cap it already covers; one with a larger cap fetches again, which is how
        a warm-up replaces a cut copy with the whole document.
        """
        raw = self._cache_get(path)
        if raw is None:
            return None
        head, sep, body = raw.partition(b"\n")
        try:
            meta = json.loads(head) if sep else None
        except ValueError:
            meta = None
        if not isinstance(meta, dict) or "truncated" not in meta:
            return None  # an entry from before caps were recorded
        truncated = bool(meta["truncated"])
        if truncated and int(meta.get("cap", 0)) < self.max_document_bytes:
            return None
        return body, truncated

    def _document_put(self, path: Optional[Path], body: bytes, truncated: bool) -> None:
        """Store *body*, never replacing a complete copy with a cut one."""
        if path is None:
            return
        existing = self._cache_get(path)
        if existing is not None and truncated:
            try:
                old = json.loads(existing.partition(b"\n")[0])
                if not old.get("truncated") or int(old.get("cap", 0)) >= len(body):
                    return
            except (ValueError, AttributeError):
                pass
        header = json.dumps({"cap": self.max_document_bytes, "truncated": truncated}).encode()
        self._cache_put(path, header + b"\n" + body)

    def _cache_put(self, path: Optional[Path], data: bytes) -> None:
        """Atomic: a reader sees the old file or the whole new one, never part."""
        if path is None:
            return
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(data)
            os.replace(tmp, path)
        except OSError as exc:
            log.warning("filing cache write failed for %s: %s", path.name, exc)
            try:
                tmp.unlink()
            except OSError:
                pass
            return
        if self._budget is not None:
            self._budget.enforce()

    def _resolve_cik(self, ticker: str, timeout: float, start_time: float) -> str:
        """Resolve ticker to a 10-digit zero-padded CIK string."""
        clean = ticker.strip().upper()
        if clean.startswith("CIK"):
            num = clean[3:].lstrip("0") or "0"
            if num.isdigit():
                return num.zfill(10)
        if clean.isdigit():
            return clean.zfill(10)
        if clean in self._cik_cache:
            return self._cik_cache[clean]

        # The router's own index of SEC's company list, already in memory. The
        # network lookup below downloads that whole list inside the 2.5 s
        # budget, and when it was slow the failure surfaced as "not found".
        try:
            from .company_resolver import get_default_resolver

            record = get_default_resolver().index.lookup_ticker(clean)
            if record is not None and record.cik:
                self._cik_cache[clean] = str(record.cik).zfill(10)
                return self._cik_cache[clean]
        except Exception as exc:
            log.debug("local company index lookup for %s failed: %s", clean, exc)

        # SEC's ticker list, from the cache when a fetch (or a warm-up) already
        # read it. A timeout or rate limit here is an outage and propagates as
        # one; it used to be swallowed and reported as "not found".
        url = "https://www.sec.gov/files/company_tickers.json"
        list_cache = self._cache_path("tickers", url)
        payload = self._cache_get(list_cache, ttl=TICKER_LIST_TTL_SECONDS)
        fresh = payload is None
        if fresh:
            payload = self._request(url, timeout=timeout, start_time=start_time)
        try:
            data = json.loads(payload.decode("utf-8"))
        except ValueError as exc:
            raise TransientFetchError(f"SEC ticker list was not JSON: {exc}") from exc
        if fresh:
            self._cache_put(list_cache, payload)
        for entry in data.values():
            t = str(entry.get("ticker", "")).strip().upper()
            c = str(entry.get("cik_str", "")).zfill(10)
            if t and c:
                self._cik_cache[t] = c
        if clean in self._cik_cache:
            return self._cik_cache[clean]

        raise FilingNotFoundError(f"Could not resolve CIK for ticker '{ticker}'")

    @staticmethod
    def _read_bounded(response: Any, gzipped: bool, max_bytes: int,
                      start_time: float, timeout: float, url: str) -> bytes:
        """At most ``max_bytes + 1`` decoded bytes, within the total budget.

        Read in chunks so the budget is checked between them: the socket
        timeout bounds one read, not a server that trickles data, and only this
        check keeps such a server inside the Tier-1 SLA. Gzip is inflated with
        an output limit per chunk, so a highly compressed body cannot expand
        past the cap in memory before the length is checked.
        """
        limit = max_bytes + 1
        out = bytearray()
        inflater = zlib.decompressobj(16 + zlib.MAX_WBITS) if gzipped else None
        while len(out) < limit:
            if time.monotonic() - start_time > timeout:
                record_sec_fetch(success=False)
                record_external_api_failure("sec_edgar", "timeout")
                raise FetchTimeoutError(
                    f"Read exceeded the {timeout:.2f}s budget fetching {url} "
                    f"({len(out):,} bytes so far)"
                )
            if inflater is not None and inflater.unconsumed_tail:
                out += inflater.decompress(inflater.unconsumed_tail, limit - len(out))
                continue
            # Never ask the socket for more plain bytes than the cap still needs.
            want = _READ_CHUNK if inflater is not None else min(_READ_CHUNK, limit - len(out))
            chunk = response.read(want)
            if not chunk:
                break
            if inflater is not None:
                out += inflater.decompress(chunk, limit - len(out))
            else:
                out += chunk
                # A response read returns short only at end of body.
                if len(chunk) < want:
                    break
        return bytes(out[:limit])

    def _request(
        self,
        url: str,
        timeout: float,
        start_time: float,
        retry_count: int = 0,
        max_bytes: Optional[int] = None,
    ) -> bytes:
        """Issue an HTTP GET request respecting timeouts, compression, and rate limits.

        With *max_bytes*, at most ``max_bytes + 1`` decoded bytes are returned,
        so the caller can tell a document that was cut from one that fit.
        """
        request_id = get_request_id()
        span_id = new_span_id()

        elapsed = time.monotonic() - start_time
        remaining = timeout - elapsed
        if remaining <= 0:
            record_sec_fetch(success=False)
            record_external_api_failure("sec_edgar", "timeout")
            raise FetchTimeoutError(
                f"Operation timed out ({elapsed:.2f}s >= {timeout:.2f}s) before fetching {url}"
            )

        socket_timeout = min(self.socket_timeout, max(0.01, remaining))

        # Validate URL against SSRF protection before making request
        valid, error = validate_url(url, DEFAULT_CONFIG)
        if not valid:
            record_sec_fetch(success=False)
            record_external_api_failure("sec_edgar", "ssrf_blocked")
            raise FetchError(f"SSRF validation failed for {url}: {error}")

        req_start = time.monotonic()
        try:
            # Use safe_urlopen which validates redirects
            request_headers = {
                "User-Agent": self.user_agent,
                "Accept-Encoding": "gzip",
                "Accept": "text/html,application/json,*/*",
            }
            with safe_urlopen(url, timeout=socket_timeout, config=DEFAULT_CONFIG, headers=request_headers) as response:
                headers = response.headers
                content_encoding = (
                    headers.get("Content-Encoding") if hasattr(headers, "get") else None
                )
                if max_bytes is None:
                    payload = response.read()
                    if content_encoding == "gzip":
                        payload = gzip.decompress(payload)
                else:
                    payload = self._read_bounded(
                        response, content_encoding == "gzip", max_bytes,
                        start_time, timeout, url,
                    )
                record_sec_fetch(success=True)
                log.info(
                    "sec_request_complete",
                    extra={
                        "request_id": request_id,
                        "span_id": span_id,
                        "url": url,
                        "status_code": response.status,
                        "elapsed_ms": round((time.monotonic() - req_start) * 1000, 2),
                    },
                )
                return payload
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                record_sec_fetch(success=False, rate_limited=True)
                record_rate_limit_rejection("sec_edgar")
                record_external_api_failure("sec_edgar", "rate_limited")
                retry_after_hdr = None
                if exc.headers and hasattr(exc.headers, "get"):
                    retry_after_hdr = exc.headers.get("Retry-After")

                retry_delay = 1.0
                if retry_after_hdr:
                    try:
                        retry_delay = float(retry_after_hdr)
                    except (ValueError, TypeError):
                        retry_delay = 1.0

                now_elapsed = time.monotonic() - start_time
                now_remaining = timeout - now_elapsed
                jitter = random.uniform(0.1, 0.3)
                total_delay = retry_delay + jitter

                if (
                    retry_count > 0
                    or total_delay >= now_remaining
                    or (now_elapsed + total_delay) >= min(timeout, self.socket_timeout)
                ):
                    log.warning(
                        "sec_rate_limit_exceeded",
                        extra={
                            "request_id": request_id,
                            "span_id": span_id,
                            "url": url,
                            "retry_after": retry_after_hdr,
                            "remaining_budget_ms": round(now_remaining * 1000, 2),
                        },
                    )
                    raise EDGARRateLimitError(
                        f"SEC EDGAR rate limit (HTTP 429). Retry-After={retry_after_hdr}s "
                        f"exceeds budget (remaining={now_remaining:.2f}s)"
                    ) from exc

                record_retry("sec_edgar", retry_count + 1)
                log.warning(
                    "sec_rate_limit_retry",
                    extra={
                        "request_id": request_id,
                        "span_id": span_id,
                        "url": url,
                        "retry_after": retry_after_hdr,
                        "delay_ms": round(total_delay * 1000, 2),
                        "attempt": retry_count + 1,
                    },
                )
                time.sleep(total_delay)
                return self._request(
                    url,
                    timeout=timeout,
                    start_time=start_time,
                    retry_count=retry_count + 1,
                    max_bytes=max_bytes,
                )
            elif exc.code == 404:
                record_sec_fetch(success=False)
                record_external_api_failure("sec_edgar", "not_found")
                raise FilingNotFoundError(
                    f"Resource not found (HTTP 404) at {url}: {exc.reason}"
                ) from exc
            else:
                record_sec_fetch(success=False)
                record_external_api_failure("sec_edgar", f"http_{exc.code}")
                error = TransientFetchError if exc.code >= 500 else FetchError
                raise error(
                    f"HTTP {exc.code} {exc.reason} while fetching {url}"
                ) from exc
        except (TimeoutError, socket.timeout) as exc:
            record_sec_fetch(success=False)
            record_external_api_failure("sec_edgar", "timeout")
            elapsed = time.monotonic() - start_time
            raise FetchTimeoutError(
                f"Socket timed out after {elapsed:.2f}s fetching {url}: {exc}"
            ) from exc
        except urllib.error.URLError as exc:
            record_sec_fetch(success=False)
            record_external_api_failure("sec_edgar", "network_error")
            elapsed = time.monotonic() - start_time
            if (
                isinstance(exc.reason, (TimeoutError, socket.timeout))
                or "timed out" in str(exc.reason).lower()
            ):
                raise FetchTimeoutError(
                    f"Request timed out after {elapsed:.2f}s fetching {url}: {exc}"
                ) from exc
            raise TransientFetchError(f"Network error fetching {url}: {exc}") from exc
        except Exception as exc:
            if isinstance(
                exc,
                (FetchError, FetchTimeoutError, EDGARRateLimitError, FilingNotFoundError),
            ):
                raise
            record_sec_fetch(success=False)
            record_external_api_failure("sec_edgar", "unexpected_error")
            elapsed = time.monotonic() - start_time
            if elapsed >= timeout:
                raise FetchTimeoutError(
                    f"Request timed out after {elapsed:.2f}s: {exc}"
                ) from exc
            raise FetchError(f"Unexpected error fetching {url}: {exc}") from exc

    def get_budgeted(self, url: str) -> bytes:
        """GET *url* inside this fetcher's own budget (the Tier-1 2.5s SLA by default).

        SSRF-checked, socket timeout capped at ``socket_timeout``, a single
        jittered retry on 429 that fits the budget; typed errors, no silent drops.
        For one JSON document (SEC Company Facts), not a filing.
        """
        return self._request(url, self.total_budget, time.monotonic())

    def fetch_latest_filing_html(
        self, ticker: str, form_type: str = "10-K", timeout: float = 2.0
    ) -> tuple[str, dict[str, Any]]:
        """Fetch the latest raw filing HTML and metadata for a ticker and form type.

        Parameters:
        - ticker: Stock ticker symbol (e.g. 'AAPL', 'RIVN').
        - form_type: SEC form type ('10-K', '10-Q').
        - timeout: Total timeout in seconds (capped at 2.5s SLA budget).

        Returns:
        - (raw_html_str, metadata_dict)
        """
        return self._fetch_preferred(ticker, (form_type,), timeout)

    def fetch_best_filing_html(
        self,
        ticker: str,
        forms: Sequence[str] = COLDSTART_FORM_PREFERENCE,
        timeout: float = 2.0,
    ) -> tuple[str, dict[str, Any]]:
        """Fetch the most authoritative narrative filing the issuer has.

        ``forms`` is a preference order, not a recency order: the first form
        in it that appears anywhere in the issuer's recent submissions wins,
        and within a form the newest filing wins. A company that listed last
        month has no 10-K yet but does have its final prospectus; a foreign
        private issuer files a 20-F instead. Same cost as
        :meth:`fetch_latest_filing_html` (one submissions call, one document),
        so the Tier-1 SLA is unchanged. ``metadata["form"]`` is the form that
        was actually fetched, for the section cleaner.

        Raises :class:`FilingNotFoundError` when none of ``forms`` is on file.
        """
        return self._fetch_preferred(ticker, tuple(forms), timeout)

    def _fetch_preferred(
        self, ticker: str, forms: tuple[str, ...], timeout: float
    ) -> tuple[str, dict[str, Any]]:
        start_time = time.monotonic()
        effective_timeout = min(timeout, self.total_budget)

        # 1. Resolve ticker to CIK
        cik10 = self._resolve_cik(ticker, timeout=effective_timeout, start_time=start_time)

        # 2. Fetch submissions index
        submissions_url = f"https://data.sec.gov/submissions/CIK{cik10}.json"
        sub_cache = self._cache_path("submissions", submissions_url)
        payload = self._cache_get(sub_cache, ttl=self.submissions_ttl)
        fresh = payload is None
        if fresh:
            payload = self._request(
                submissions_url, timeout=effective_timeout, start_time=start_time
            )
        try:
            submissions = json.loads(payload.decode("utf-8"))
        except Exception as exc:
            # An HTML error page (a throttle notice) in place of the index is
            # an outage, and must never be cached as if it were the index.
            raise TransientFetchError(
                f"Failed to parse SEC submissions JSON for {ticker}: {exc}"
            ) from exc
        if fresh:
            self._cache_put(sub_cache, payload)

        # 3. Locate the newest filing of the most preferred form on file
        recent = submissions.get("filings", {}).get("recent", {})
        filed_forms = [str(f).strip().upper() for f in recent.get("form", [])]
        accessions = recent.get("accessionNumber", [])
        primary_docs = recent.get("primaryDocument", [])
        filing_dates = recent.get("filingDate", [])
        report_dates = recent.get("reportDate", [])

        target_form = ""
        match_idx = -1
        for wanted in (f.strip().upper() for f in forms):
            if wanted in filed_forms:
                target_form, match_idx = wanted, filed_forms.index(wanted)
                break

        if (
            match_idx == -1
            or match_idx >= len(accessions)
            or match_idx >= len(primary_docs)
        ):
            wanted_desc = " / ".join(forms) if len(forms) > 1 else f"'{forms[0]}'"
            raise FilingNotFoundError(
                f"No filing with form {wanted_desc} found in recent submissions for {ticker}"
            )

        accession = accessions[match_idx]
        primary_doc = primary_docs[match_idx]
        filing_date = filing_dates[match_idx] if match_idx < len(filing_dates) else ""
        report_date = report_dates[match_idx] if match_idx < len(report_dates) else ""

        # 4. Construct archive URL and fetch document
        cik_nodash = str(int(cik10))
        accession_nodash = accession.replace("-", "")
        doc_url = (
            f"https://www.sec.gov/Archives/edgar/data/"
            f"{cik_nodash}/{accession_nodash}/{primary_doc}"
        )

        doc_cache = self._cache_path("document", doc_url)
        cached = self._document_get(doc_cache)
        if cached is not None:
            # A cached copy is served as stored -- including a complete copy a
            # warm-up fetched past this fetcher's cap -- because reading disk
            # costs nothing against the budget.
            body, truncated = cached
        else:
            doc_payload = self._request(
                doc_url, timeout=effective_timeout, start_time=start_time,
                max_bytes=self.max_document_bytes,
            )
            truncated = len(doc_payload) > self.max_document_bytes
            body = doc_payload[: self.max_document_bytes]
            self._document_put(doc_cache, body, truncated)
        raw_html = body.decode("utf-8", errors="replace")

        metadata = {
            "ticker": ticker.strip().upper(),
            "cik": cik10,
            "form": target_form,
            "accession_number": accession,
            "primary_document": primary_doc,
            "filing_date": filing_date,
            "report_date": report_date,
            "url": doc_url,
            # Read up to max_document_bytes; the narrative sections sit well
            # inside it. Recorded so a missing section can be explained.
            "truncated": truncated,
        }

        return raw_html, metadata
