"""HTTP client for a running FinGraph server's ``/api/ask`` (shared by the benchmarks)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from typing import Any

BASE = "http://127.0.0.1:9100"


class Client:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    def _post(self, path: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with self.opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
        return json.loads(raw) if raw else {}

    def login(self) -> None:
        self._post("/api/auth/session", {"provider": "dev", "token": "dev"}, 10)

    def ask(self, question: str, timeout: float = 180.0) -> dict[str, Any]:
        try:
            return self._post("/api/ask", {"question": question}, timeout)
        except urllib.error.HTTPError as exc:
            return {"error": f"HTTP {exc.code}"}
        except Exception as exc:
            return {"error": f"{type(exc).__name__}: {exc}"}
