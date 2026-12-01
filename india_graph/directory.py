"""Listed-company directory: every NSE equity, for client-side typeahead.

This is a *directory*, not company data: symbol, name and ISIN per listed
company, taken from the exchange's own published equity list. It lets the UI
offer every listed company without a database. Company identity stays the MCA
CIN, resolved only when a company is picked (see TickerCINResolver).

The list is downloaded server-side (SSRF allow-list, https only, no
redirects, size cap), written atomically to one small JSON file and refreshed
weekly. If a refresh fails the last good file is kept; if there has never been
a good file, the NIFTY 50 symbols are served (not cached) and the failure is
reported in ``errors`` so the UI can say why the list is short.

BSE's scrip list API answers 403 to non-browser clients, so only NSE is
fetched today; ``exchange`` is recorded per entry so BSE can be merged later.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .config import NIFTY_50, IndiaConfig

#: NSE's published list of all listed equities (CSV).
NSE_EQUITY_LIST_URL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"

#: Default on-disk location (metadata only, like the resolver cache).
DIRECTORY_PATH = Path("data/india/company_directory.json")

#: How long a downloaded list is trusted before a refresh.
DIRECTORY_TTL = timedelta(days=7)

#: After a failed refresh, wait this long before contacting NSE again.
RETRY_COOLDOWN = timedelta(hours=1)

#: The CSV is ~200 KB; anything far larger is not the equity list.
MAX_LIST_BYTES = 5 * 1024 * 1024

#: url -> (http_status, body). Must not follow redirects.
Fetch = Callable[[str], "tuple[int, bytes]"]


def _requests_fetch(url: str) -> tuple[int, bytes]:
    import requests

    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "text/csv,*/*",
    }
    with requests.get(url, headers=headers, timeout=20.0, stream=True,
                      allow_redirects=False) as resp:
        body = b""
        for chunk in resp.iter_content(64 * 1024):
            body += chunk
            if len(body) > MAX_LIST_BYTES:
                raise ValueError(f"equity list larger than {MAX_LIST_BYTES} bytes")
        return resp.status_code, body


def parse_nse_equity_list(text: str) -> list[dict[str, str]]:
    """Parse NSE's EQUITY_L.csv into directory entries (headers have stray spaces)."""
    reader = csv.DictReader(io.StringIO(text))
    out: list[dict[str, str]] = []
    for row in reader:
        row = {(k or "").strip().upper(): (v or "").strip() for k, v in row.items()}
        symbol = row.get("SYMBOL", "").upper()
        if not symbol:
            continue
        out.append({
            "symbol": symbol,
            "name": row.get("NAME OF COMPANY", "") or symbol,
            "isin": row.get("ISIN NUMBER", "").upper(),
            "exchange": "NSE",
        })
    return out


class CompanyDirectory:
    """Disk-backed, weekly-refreshed list of listed companies."""

    def __init__(
        self,
        path: Path | None = None,
        fetch: Fetch | None = None,
        config: IndiaConfig | None = None,
        url: str = NSE_EQUITY_LIST_URL,
    ) -> None:
        self.path = Path(path or DIRECTORY_PATH)
        self.config = config or IndiaConfig()
        self._fetch = fetch or _requests_fetch
        self.url = url
        self._lock = threading.Lock()
        self._payload: dict[str, Any] | None = None
        self._errors: list[str] = []
        self._retry_after: datetime | None = None

    # -- public API ---------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """``{version, generated_at, companies, errors}``, refreshing if stale."""
        with self._lock:
            self._ensure_fresh()
            payload = self._payload or self._fallback()
            return {
                "version": payload["version"],
                "generated_at": payload["generated_at"],
                "companies": payload["companies"],
                "errors": list(self._errors),
            }

    def find(self, symbol: str | None = None, isin: str | None = None) -> dict[str, str] | None:
        """The directory entry for *symbol* or *isin*, or None."""
        companies = self.snapshot()["companies"]
        sym = (symbol or "").strip().upper()
        code = (isin or "").strip().upper()
        for c in companies:
            if (sym and c["symbol"] == sym) or (code and c.get("isin") == code):
                return c
        return None

    def search(self, query: str, limit: int = 10) -> list[dict[str, str]]:
        """Typeahead over the directory, best match first, at most *limit* rows.

        Ranking: exact symbol or ISIN > symbol prefix > name prefix > name
        substring. Ties keep the directory's (symbol) order.
        """
        q = (query or "").strip().upper()
        if not q or limit <= 0:
            return []
        buckets: list[list[dict[str, str]]] = [[], [], [], []]
        for c in self.snapshot()["companies"]:
            symbol = c.get("symbol", "").upper()
            name = c.get("name", "").upper()
            if symbol == q or c.get("isin", "").upper() == q:
                buckets[0].append(c)
            elif symbol.startswith(q):
                buckets[1].append(c)
            elif name.startswith(q):
                buckets[2].append(c)
            elif q in name:
                buckets[3].append(c)
        return [c for bucket in buckets for c in bucket][:limit]

    # -- internals ----------------------------------------------------------

    def _ensure_fresh(self) -> None:
        if self._payload is None:
            self._payload = self._read()
        if self._payload is not None and not self._stale(self._payload):
            return
        now = datetime.now(timezone.utc)
        if self._retry_after is not None and now < self._retry_after:
            return  # keep reporting the last failure until the cooldown ends
        self._errors = []
        try:
            companies = self._download()
        except Exception as exc:  # noqa: BLE001 — keep serving the last good list
            companies = []
            self._errors.append(f"NSE equity list: {exc}")
        else:
            if not companies:
                self._errors.append("NSE equity list: empty response")
        if not companies:
            self._retry_after = now + RETRY_COOLDOWN
            return
        self._retry_after = None
        self._payload = self._make_payload(companies)
        self._write(self._payload)

    def _download(self) -> list[dict[str, str]]:
        parsed = urlparse(self.url)
        if parsed.scheme != "https" or not self.config.is_allowed_host(parsed.hostname or ""):
            raise ValueError(f"SSRF: {self.url!r} is not an allow-listed https URL")
        status, body = self._fetch(self.url)
        if status != 200:
            raise ValueError(f"HTTP {status}")
        return parse_nse_equity_list(body.decode("utf-8-sig", errors="replace"))

    @staticmethod
    def _make_payload(companies: list[dict[str, str]]) -> dict[str, Any]:
        companies = sorted({c["symbol"]: c for c in companies}.values(), key=lambda c: c["symbol"])
        digest = hashlib.sha256(json.dumps(companies, sort_keys=True).encode()).hexdigest()[:16]
        return {
            "version": digest,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "companies": companies,
        }

    @staticmethod
    def _stale(payload: dict[str, Any]) -> bool:
        try:
            generated = datetime.fromisoformat(payload["generated_at"])
        except (KeyError, TypeError, ValueError):
            return True
        return datetime.now(timezone.utc) - generated > DIRECTORY_TTL

    def _read(self) -> dict[str, Any] | None:
        try:
            payload = json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict) or not isinstance(payload.get("companies"), list):
            return None
        return payload

    def _write(self, payload: dict[str, Any]) -> None:
        """Atomic write: ``.tmp`` then ``os.replace``."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, separators=(",", ":")))
        tmp.replace(self.path)

    @staticmethod
    def _fallback() -> dict[str, Any]:
        companies = [{"symbol": s, "name": s, "isin": "", "exchange": "NSE"} for s in NIFTY_50]
        return {"version": "nifty50-fallback", "generated_at": "", "companies": companies}
