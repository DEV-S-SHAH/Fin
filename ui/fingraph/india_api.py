"""Thin HTTP adapter exposing ``india_graph`` on the FinGraph server.

Routes (dispatched from :mod:`ui.fingraph.server`)::

    GET    /api/india/companies/search?q=&limit=   directory typeahead
    POST   /api/india/session                      -> {session_id}
    POST   /api/india/session/{id}/bind            {symbol} -> identity, bind, build
    POST   /api/india/session/{id}/ask             {question} -> graded answer
    GET    /api/india/session/{id}/graph           nodes/edges for the graph view
    DELETE /api/india/session/{id}

This module only validates input, calls :class:`india_graph.service.IndiaService`
and shapes JSON. Resolution, scraping, provenance and grading all live in
``india_graph`` (ADR-0001, spec §3).

Auth and limits follow the US routes: reading and asking are public like
``/api/ask`` and ``/api/companies/search``. A bind or ask can run a live,
multi-source build, so those take a slot from a small bounded pool and are
refused with 503 + ``Retry-After`` when it is full -- the same shape as the
SSE stream ceiling in ``sandbox_engine.query_ui``.

Logging: session ids are redacted from access-log lines and questions are
never logged.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from typing import Any
from urllib.parse import parse_qs

from india_graph.service import CompanyNotBound, IndiaService, SessionNotFound
from sandbox_engine.observability import record_rate_limit_rejection

log = logging.getLogger("fingraph_ui.india")

PREFIX = "/api/india/"

#: Accepted company keys: NSE symbol, 6-digit BSE code, or ISIN.
SYMBOL_RE = re.compile(r"^[A-Z0-9&.\-]{1,20}$")
BSE_CODE_RE = re.compile(r"^\d{6}$")
ISIN_RE = re.compile(r"^IN[A-Z0-9]{10}$")
#: Session ids are ``uuid4().hex``; anything else is not looked up.
SESSION_ID_RE = re.compile(r"^[0-9a-f]{32}$")

MAX_QUESTION_CHARS = 1000
SEARCH_LIMIT = 10
SEARCH_MAX_QUERY = 200
MAX_BODY = 4096

#: Concurrent bind/ask builds. Each can fan out to five live sources.
MAX_CONCURRENT = int(os.environ.get("FINGRAPH_INDIA_MAX_CONCURRENT", "4") or 4)
RETRY_AFTER_SECONDS = 5

_slots = threading.BoundedSemaphore(MAX_CONCURRENT)
_service: IndiaService | None = None
_service_lock = threading.Lock()

_SESSION_PATH = re.compile(r"^/api/india/session/([^/]+)(/(bind|ask|graph))?$")
_REDACT = re.compile(r"(/api/india/session/)[^/\s?\"]+")


def get_service() -> IndiaService:
    """The process-wide service, created on first use (starts the TTL sweeper)."""
    global _service
    with _service_lock:
        if _service is None:
            _service = IndiaService()
        return _service


def set_service(service: IndiaService | None) -> None:
    """Swap the process-wide service (tests)."""
    global _service
    with _service_lock:
        _service = service


def redact(line: str) -> str:
    """Replace India session ids in a log line with ``<redacted>``."""
    return _REDACT.sub(r"\1<redacted>", line)


# -- validation ------------------------------------------------------------

class BadRequest(ValueError):
    pass


def valid_company_key(raw: Any) -> str:
    if not isinstance(raw, str):
        raise BadRequest("symbol is required")
    key = raw.strip().upper()
    if not key:
        raise BadRequest("symbol is required")
    if not (SYMBOL_RE.match(key) or BSE_CODE_RE.match(key) or ISIN_RE.match(key)):
        raise BadRequest("symbol must be an NSE symbol, a 6-digit BSE code or an ISIN")
    return key


def valid_question(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise BadRequest("question is required")
    question = raw.strip()
    if len(question) > MAX_QUESTION_CHARS:
        raise BadRequest(f"question is longer than {MAX_QUESTION_CHARS} characters")
    return question


def valid_search(query: str) -> tuple[str, int]:
    qs = parse_qs(query)
    q = (qs.get("q") or [""])[0].strip()
    if not q:
        raise BadRequest("q is required")
    if len(q) > SEARCH_MAX_QUERY:
        raise BadRequest(f"q is longer than {SEARCH_MAX_QUERY} characters")
    raw_limit = (qs.get("limit") or [str(SEARCH_LIMIT)])[0]
    try:
        limit = int(raw_limit)
    except ValueError:
        raise BadRequest("limit must be an integer") from None
    return q, max(1, min(SEARCH_LIMIT, limit))


def _read_body(handler: Any) -> dict[str, Any]:
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        raise BadRequest("invalid Content-Length") from None
    if length <= 0:
        raise BadRequest("empty body")
    if length > MAX_BODY:
        raise BadRequest("body too large")
    try:
        payload = json.loads(handler.rfile.read(length).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise BadRequest("invalid JSON") from None
    if not isinstance(payload, dict):
        raise BadRequest("expected a JSON object")
    return payload


# -- responses -------------------------------------------------------------

def _reply(handler: Any, status: int, payload: Any, headers: dict[str, str] | None = None) -> bool:
    body = json.dumps(payload, default=str).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    for name, value in (headers or {}).items():
        handler.send_header(name, value)
    handler._send_cors_headers()
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(body)
    return True


def _error(handler: Any, status: int, message: str, **extra: Any) -> bool:
    return _reply(handler, status, {"error": message, **extra})


def _with_slot(handler: Any, fn: Any) -> bool:
    if not _slots.acquire(blocking=False):
        record_rate_limit_rejection("india_build")
        return _reply(
            handler, 503,
            {"error": f"too many India builds in flight (limit {MAX_CONCURRENT}); retry shortly",
             "limit": "india_max_concurrent"},
            {"Retry-After": str(RETRY_AFTER_SECONDS)},
        )
    try:
        return fn()
    finally:
        _slots.release()


# -- dispatch --------------------------------------------------------------

def handle(handler: Any, method: str, path: str, query: str = "") -> bool:
    """Serve one ``/api/india/...`` request. Always writes a response."""
    try:
        return _route(handler, method, path, query)
    except BadRequest as exc:
        return _error(handler, 400, str(exc))
    except SessionNotFound:
        return _error(handler, 404, "session not found or expired")
    except CompanyNotBound:
        return _error(handler, 409, "no company bound to this session")
    except (BrokenPipeError, ConnectionResetError):
        raise
    except Exception:  # noqa: BLE001 -- no stack trace or internals to the client
        log.exception("india api error: %s %s", method, redact(path))
        return _error(handler, 500, "internal error")


def _route(handler: Any, method: str, path: str, query: str) -> bool:
    if path == "/api/india/companies/search":
        if method != "GET":
            return _error(handler, 405, "method not allowed")
        q, limit = valid_search(query)
        return _reply(handler, 200, get_service().search(q, limit))

    if path == "/api/india/session":
        if method != "POST":
            return _error(handler, 405, "method not allowed")
        return _reply(handler, 200, {"session_id": get_service().create_session()})

    m = _SESSION_PATH.match(path)
    if not m:
        return _error(handler, 404, "no such India route")
    session_id, action = m.group(1), m.group(3)
    if not SESSION_ID_RE.match(session_id):
        raise SessionNotFound(session_id)
    svc = get_service()

    if action is None:
        if method != "DELETE":
            return _error(handler, 405, "method not allowed")
        svc.delete_session(session_id)
        return _reply(handler, 200, {"ok": True})
    if action == "graph":
        if method != "GET":
            return _error(handler, 405, "method not allowed")
        return _reply(handler, 200, svc.graph(session_id))
    if method != "POST":
        return _error(handler, 405, "method not allowed")
    body = _read_body(handler)
    if action == "bind":
        key = valid_company_key(body.get("symbol"))
        return _with_slot(handler, lambda: _reply(handler, 200, svc.bind(session_id, key)))
    question = valid_question(body.get("question"))
    return _with_slot(handler, lambda: _reply(handler, 200, svc.ask(session_id, question)))


__all__ = ["PREFIX", "get_service", "handle", "redact", "set_service"]
