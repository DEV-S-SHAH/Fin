"""Cold start for an issuer the graph does not hold: XBRL facts, live, in a bounded overlay.

A ticker with no ingested filings used to wait for a filing read and an LLM
extraction. Its *numbers* need neither: SEC publishes every tagged figure at
``data.sec.gov/api/xbrl/companyfacts`` (ADR-0008). This module fetches that one
document inside the Tier-1 SLA (``tier1_fetch``: 2.5s total, 2.0s socket, one
jittered retry on 429, SSRF allow-list), turns it into canonical ``MetricFact``
rows with :mod:`xbrl_companyfacts` and :mod:`derived_metrics`, and keeps them in
:class:`FactsOverlay` -- an in-memory, **LRU-bounded** table keyed by CIK -- so
the question is answered at once and the next one costs nothing.

Alongside the facts, the issuer's **submissions** document
(``data.sec.gov/submissions``) is fetched in parallel: it gives the exact
``fiscalYearEnd`` that puts every fact on the issuer's own fiscal calendar, plus the
entity's identity and its recent 10-K/10-Q/8-K accession numbers, kept in the overlay
beside the rows. It is supplementary: if it fails or is late, the answer is built from
the facts alone, with the year-end read off the facts' own annual periods.

Narrative is not fetched here: the caller queues background ingestion
(:mod:`background`), and until it lands the issuer's text is a reported GAP.

* **Budget.** :meth:`ColdFactsLoader.facts_for` returns or raises within the
  budget. The fetch runs on a worker; the caller waits only what is left and
  raises ``FetchTimeoutError`` otherwise. The worker is not cancelled, so a slow
  fetch that finishes late still fills the overlay for the next question.
* **Isolation.** The overlay is keyed by canonical CIK, the payload's own CIK
  must equal the CIK asked for, and :meth:`FactsOverlay.get` can only return that
  issuer's rows.
* **One fetch per issuer.** Concurrent asks for the same CIK share one in-flight
  fetch (single-flight), so a burst does not multiply SEC requests.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any, Callable, Optional

from .derived_metrics import derive_metrics
from .edgar_submissions import entity_profile
from .edgar_submissions import fetch_submissions as fetch_submissions_document
from .query_plan import Issuer
from .tier1_fetch import (
    MAX_SOCKET_TIMEOUT_SECONDS,
    MAX_TOTAL_BUDGET_SECONDS,
    FetchTimeoutError,
    SECRuntimeFetcher,
)
from .xbrl_companyfacts import TAG_TO_METRIC, canonical_cik, fetch_company_facts, normalize_company_facts

__all__ = ["ColdFactsLoader", "FactsOverlay"]

log = logging.getLogger("sandbox_engine.coldstart_overlay")

#: Issuers kept at once. A normalised issuer is tens of thousands of rows (measured: ~8-10 MB
#: each), so this bounds the server's resident memory; the 500 MB peak budget needs it small.
#: Override with ``FINGRAPH_OVERLAY_MAX_ISSUERS``.
def _max_issuers_from_env(default: int = 8) -> int:
    """``FINGRAPH_OVERLAY_MAX_ISSUERS`` as an int >= 1; a bad value falls back rather than failing import."""
    try:
        return max(1, int(os.environ.get("FINGRAPH_OVERLAY_MAX_ISSUERS", default)))
    except ValueError:
        return default


DEFAULT_MAX_ISSUERS = _max_issuers_from_env()
#: Company Facts change when a filing lands; a quarter's lag matters less than a refetch per question.
DEFAULT_TTL_SECONDS = 6 * 3600.0


class FactsOverlay:
    """Least-recently-used, TTL'd map ``CIK -> MetricFact rows``. Thread-safe."""

    def __init__(self, max_issuers: int = DEFAULT_MAX_ISSUERS, ttl: float = DEFAULT_TTL_SECONDS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if max_issuers < 1:
            raise ValueError("an overlay must hold at least one issuer")
        self.max_issuers = max_issuers
        self.ttl = ttl
        self._clock = clock
        # cik -> (stored_at, rows, raw concept nodes, entity profile from the submissions document)
        self._rows: "OrderedDict[str, tuple[float, tuple[dict[str, Any], ...], dict[str, Any], Optional[dict[str, Any]]]]" = OrderedDict()
        self._lock = threading.Lock()

    def _live(self, key: str) -> Optional[tuple[float, tuple[dict[str, Any], ...], dict[str, Any], Optional[dict[str, Any]]]]:
        """The entry for *key* if fresh, marked most recently used; a stale one is dropped. Caller holds the lock."""
        held = self._rows.get(key)
        if held is None:
            return None
        if self._clock() - held[0] > self.ttl:
            del self._rows[key]
            return None
        self._rows.move_to_end(key)
        return held

    def get(self, cik: str) -> Optional[tuple[dict[str, Any], ...]]:
        key = canonical_cik(cik)
        with self._lock:
            held = self._live(key)
            return held[1] if held is not None else None

    def entity(self, cik: str) -> Optional[dict[str, Any]]:
        """The issuer's submissions profile (name, fiscal year-end, recent accessions), or ``None``.

        It lives and dies with the rows: same TTL, same LRU slot.
        """
        key = canonical_cik(cik)
        with self._lock:
            held = self._live(key)
            return held[3] if held is not None else None

    def concept(self, cik: str, tag: str) -> Optional[dict[str, Any]]:
        """The raw ``companyconcept``-shaped node of one us-gaap tag, kept for the canonical tags only."""
        key = canonical_cik(cik)
        with self._lock:
            held = self._rows.get(key)
            return held[2].get(tag) if held is not None else None

    def put(self, cik: str, rows: "list[dict[str, Any]]", concepts: Optional[dict[str, Any]] = None,
            entity: Optional[dict[str, Any]] = None) -> None:
        key = canonical_cik(cik)
        foreign = {r.get("cik") for r in rows} - {key}
        if entity is not None and entity.get("cik") != key:
            foreign.add(entity.get("cik"))
        if foreign:
            raise ValueError(f"rows for {sorted(map(str, foreign))} offered to the overlay of CIK {key}")
        with self._lock:
            self._rows[key] = (self._clock(), tuple(rows), dict(concepts or {}), dict(entity) if entity else None)
            self._rows.move_to_end(key)
            while len(self._rows) > self.max_issuers:
                evicted, _ = self._rows.popitem(last=False)
                log.info("overlay evicted CIK %s", evicted)

    def __len__(self) -> int:
        with self._lock:
            return len(self._rows)

    def __contains__(self, cik: object) -> bool:
        try:
            return self.get(str(cik)) is not None
        except ValueError:
            return False


def _live_payload(cik: str, budget: float, socket_timeout: float) -> dict[str, Any]:
    fetcher = SECRuntimeFetcher(total_budget=budget, socket_timeout=socket_timeout)
    return fetch_company_facts(cik, get=lambda url, _timeout: fetcher.get_budgeted(url))


def _live_submissions(cik: str, budget: float, socket_timeout: float) -> dict[str, Any]:
    fetcher = SECRuntimeFetcher(total_budget=budget, socket_timeout=socket_timeout)
    return fetch_submissions_document(cik, get=lambda url, _timeout: fetcher.get_budgeted(url))


#: The share of the budget the submissions document may take. The facts are the answer;
#: this leaves the rest of the budget to normalise them once both have landed.
_SUBMISSIONS_SHARE = 0.8


class ColdFactsLoader:
    """Fetch, normalise and cache one issuer's XBRL facts within the Tier-1 budget."""

    def __init__(
        self,
        overlay: Optional[FactsOverlay] = None,
        *,
        fetch_payload: Optional[Callable[[str], dict[str, Any]]] = None,
        fetch_submissions: Optional[Callable[[str], dict[str, Any]]] = None,
        budget: float = MAX_TOTAL_BUDGET_SECONDS,
        socket_timeout: float = MAX_SOCKET_TIMEOUT_SECONDS,
        max_workers: int = 4,
    ) -> None:
        self.overlay = overlay if overlay is not None else FactsOverlay()
        self.budget = budget
        self._fetch = fetch_payload or (lambda cik: _live_payload(cik, budget, socket_timeout))
        self._fetch_submissions = fetch_submissions or (lambda cik: _live_submissions(cik, budget, socket_timeout))
        #: Never longer than the socket timeout, and always short of the whole budget.
        self._submissions_wait = min(socket_timeout, _SUBMISSIONS_SHARE * budget)
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="cold-facts")
        # Separate from the facts pool: a load waits on its submissions, so sharing one could deadlock.
        self._submissions_pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="cold-submissions")
        self._inflight: dict[str, "Future[tuple[dict[str, Any], ...]]"] = {}
        self._lock = threading.Lock()

    def _profile(self, pending: "Future[dict[str, Any]]", issuer: Issuer, started: float) -> Optional[dict[str, Any]]:
        """The issuer's submissions profile, or ``None`` (logged) if it failed, was late or was another issuer's."""
        wait = max(0.0, self._submissions_wait - (time.monotonic() - started))
        try:
            return entity_profile(pending.result(timeout=wait), expected_cik=issuer.cik)
        except FutureTimeout:
            log.warning("submissions for %s (CIK %s) not back in %.1fs; using the facts' own year-ends",
                        issuer.ticker, issuer.cik, self._submissions_wait)
        except Exception as exc:  # noqa: BLE001 - supplementary: any failure leaves the facts-only answer
            log.warning("submissions for %s (CIK %s) unavailable: %s: %s",
                        issuer.ticker, issuer.cik, type(exc).__name__, exc)
        return None

    def _load(self, issuer: Issuer) -> tuple[dict[str, Any], ...]:
        started = time.monotonic()
        pending = self._submissions_pool.submit(self._fetch_submissions, issuer.cik)   # in parallel with the facts
        payload = self._fetch(issuer.cik)
        profile = self._profile(pending, issuer, started)
        stated = normalize_company_facts(
            payload, ticker=issuer.ticker, expected_cik=issuer.cik,
            fiscal_year_end=profile["fiscal_year_end"] if profile else None,
        )
        rows = stated + derive_metrics(stated)
        # Raw nodes for the canonical tags only (a few dozen of the ~500 a filer reports), so the
        # existing per-concept renderers read this one document instead of fetching one per tag.
        nodes = (payload.get("facts", {}).get("us-gaap", {}))
        concepts = {tag: {"tag": tag, "units": nodes[tag].get("units", {})} for tag in TAG_TO_METRIC if tag in nodes}
        self.overlay.put(issuer.cik, rows, concepts, entity=profile)
        return tuple(rows)

    def _flight(self, issuer: Issuer) -> "Future[tuple[dict[str, Any], ...]]":
        with self._lock:
            future = self._inflight.get(issuer.cik)
            if future is not None:
                return future
            held = self.overlay.get(issuer.cik)       # a fetch that finished between the caller's check and this lock
            if held is not None:
                done: "Future[tuple[dict[str, Any], ...]]" = Future()
                done.set_result(held)
                return done
            future = self._pool.submit(self._load, issuer)
            self._inflight[issuer.cik] = future
        # Outside the lock: a future that is already done runs its callback at once, in this thread.
        future.add_done_callback(lambda _f, cik=issuer.cik: self._land(cik))
        return future

    def _land(self, cik: str) -> None:
        with self._lock:
            self._inflight.pop(cik, None)

    def facts_for(self, issuer: Issuer, *, budget: Optional[float] = None) -> tuple[dict[str, Any], ...]:
        """*issuer*'s rows, from the overlay or live; raises ``FetchTimeoutError`` past the budget.

        Any other failure (not found, rate limited, a payload for another CIK,
        no fiscal calendar) propagates for the caller to report as a gap.
        """
        held = self.overlay.get(issuer.cik)
        if held is not None:
            return held
        wait = self.budget if budget is None else budget
        try:
            return self._flight(issuer).result(timeout=max(0.0, wait))
        except FutureTimeout as exc:
            raise FetchTimeoutError(
                f"XBRL facts for {issuer.ticker} (CIK {issuer.cik}) did not arrive within {wait:.1f}s"
            ) from exc

    def concept_fetcher(self, issuer: Issuer) -> Callable[[str, str], Optional[dict[str, Any]]]:
        """``fetch(cik, tag)`` for :mod:`sec_facts`, served from this issuer's one Company Facts document.

        It can only answer for *issuer*: another CIK is refused, and a tag the filer does
        not report is ``None`` (the same answer the per-concept endpoint's 404 gives).
        """
        def fetch(cik: str, tag: str) -> Optional[dict[str, Any]]:
            if canonical_cik(cik) != issuer.cik:
                raise ValueError(f"overlay fetcher for CIK {issuer.cik} asked for CIK {cik}")
            self.facts_for(issuer)
            return self.overlay.concept(issuer.cik, tag)
        return fetch

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._submissions_pool.shutdown(wait=False, cancel_futures=True)


# ---------------------------------------------------------------------------
# The process-wide loader the answer path shares
# ---------------------------------------------------------------------------

_DEFAULT: Optional[ColdFactsLoader] = None
_DEFAULT_LOCK = threading.Lock()


def default_loader() -> ColdFactsLoader:
    """One loader (and so one LRU overlay and one single-flight table) per process."""
    global _DEFAULT
    with _DEFAULT_LOCK:
        if _DEFAULT is None:
            _DEFAULT = ColdFactsLoader()
        return _DEFAULT


def concept_for_cik(cik: str, tag: str) -> tuple[bool, Optional[dict[str, Any]]]:
    """``(handled, concept)`` for the per-concept readers of :mod:`sec_facts`.

    ``handled`` is False when the CIK is not in SEC's company directory, so there is no
    ticker to normalise against and the caller keeps its per-concept request. A fetch that
    fails or runs past the Tier-1 budget is *handled* with ``None``: the caller reports it
    the way it reports an outage, and does not spend a second budget on another request.
    """
    from .company_resolver import get_default_resolver

    record = get_default_resolver().index.lookup_cik(cik)
    if record is None or not record.tickers:
        return False, None
    issuer = Issuer(record.tickers[0], canonical_cik(cik), record.name)
    try:
        return True, default_loader().concept_fetcher(issuer)(issuer.cik, tag)
    except Exception as exc:  # noqa: BLE001 - timeout, 404, 429, foreign CIK: all "unavailable"
        log.info("XBRL company facts unavailable for %s (CIK %s): %s: %s", issuer.ticker, issuer.cik, type(exc).__name__, exc)
        return True, None
