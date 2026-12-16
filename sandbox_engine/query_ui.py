"""GraphRAG Question-Answering & Interactive Explorer for the filing graph.

The JSON/SSE API and the question-answering engine behind the browser UI
(``python -m ui.fingraph``). It serves no page of its own.

Run::

    source .venv/bin/activate
    python -m sandbox_engine.query_ui            # API only, http://127.0.0.1:9000/api/...
    python -m sandbox_engine.query_ui --port 9001

The port defaults to ``$PORT_QUERY_UI``, then to 9000. It is a separate service
from the graphrag UI on ``$PORT_GRAPHRAG_UI`` (8765); the two defaults live in
this module and ``graphrag/config.py`` so they cannot be made to collide by
editing a literal.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import threading
import time
import webbrowser
from dataclasses import replace
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import parse_qs, urlparse
from . import related
from .scope import normalise_scope
from .http_limits import (
    BoundedThreadingHTTPServer,
    Limits,
)
from .general_answer import (
    GENERAL_ROUTE,
)
from .answer_outcome import (
    graph_metrics,
)
from .retrieval import (  # noqa: F401  (re-exported: callers and tests import these from here)
    Retrieval, Retriever, _bound_metric_periods, _is_overview_question, _names_issuer,
    _owned_risk_ids, _period_label, _prune_filings, _segment_name_matches,
    _wants_section_index, merge_edges, merge_nodes, retriever_for,
)
from .shutdown import (
    ShutdownCoordinator,
    ShutdownStarted,
    install_signal_handlers,
    serve_until_signalled,
)
from .observability import (
    StageTimer,
    generate_request_id,
    get_request_id,
    set_request_id,
    clear_request_id,
)
from . import answering
from . import coldstart_flow
from . import env_settings
from . import graph_store
from . import llm_client

log = logging.getLogger("graphrag_ui")


def _configure_logging() -> None:
    """Install the UI's log format.

    Called from the entry points, never at import: ``basicConfig`` mutates the
    process-wide root logger, and a library that reconfigures logging merely
    because something imported it changes the output of every other module in
    the process. A server needs it; ``import`` does not.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-7s  %(message)s",
        datefmt="%H:%M:%S",
    )

#: Environment variable that overrides the UI port, and the port used when it
#: is unset. The 8765 graphrag UI is a separate service; keeping the two
#: defaults here makes the collision impossible to introduce by editing source.
UI_PORT_ENV = "PORT_QUERY_UI"
DEFAULT_UI_PORT = 9000


def default_ui_port() -> int:
    """The port to bind, from ``PORT_QUERY_UI`` or the built-in default.

    An explicit ``--port`` always wins. Read through ``_setting`` rather than
    ``os.environ`` so a ``PORT_QUERY_UI`` in ``.env`` is honoured: the file is
    what ``.env.example`` tells a reader to copy, and a variable set there that
    is silently ignored is the same failure as no configuration at all.

    A value that is not a usable port is an error rather than a silent fall
    back. ``PORT_QUERY_UI=90OO`` would otherwise look applied while the server
    quietly listened somewhere else, and an out-of-range integer such as
    ``70000`` fails much later, inside ``bind``, as a bare ``OverflowError``.
    """
    raw = env_settings.setting(UI_PORT_ENV)
    if not raw:
        return DEFAULT_UI_PORT
    try:
        port = int(raw)
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise ValueError(
            f"{UI_PORT_ENV}={raw!r} is not a usable port; expected an integer "
            f"between 1 and 65535"
        ) from None
    return port

#: How long a drain may wait before it stops waiting and closes anyway.
#: Read through ``_setting`` like every other runtime knob, so ``.env`` works.
#:
#: Sized against the two deadlines in play. A graph query here is sub-second,
#: but ``RAG_TIMEOUT`` above is 900s and an SSE answer holds its thread for all
#: of it, so the drain cannot promise to carry every answer to the end -- it
#: promises to carry the ones that finish inside this budget. Thirty seconds
#: clears the queries and the file writes, and fits inside the ~30s a supervisor
#: waits before SIGKILL, so the common case never reaches the hard kill at all.
#: Raise it only alongside the supervisor's own timeout, or the process is
#: SIGKILLed mid-drain and the careful ordering below is worth nothing.
SHUTDOWN_TIMEOUT = env_settings.number("SHUTDOWN_TIMEOUT", 30.0)

#: HTTP resource ceilings, applied to every listener built by ``_listeners``.
#:
#: ``ThreadingHTTPServer`` makes no limit on connections and its handler sets no
#: socket timeout, so an idle keep-alive connection costs a thread forever.
#: Measured on this machine before these ceilings existed: 200 idle connections
#: held 219 threads indefinitely, and 100 stalled sockets held 100 more. These
#: four numbers bound that cost; see ``sandbox_engine/http_limits.py`` for the
#: measurements and for why the stream ceiling is separate from the rest.
#:
#: Read through ``_setting`` like every other runtime knob, so ``.env`` works.
#:
#: ``REQUEST_TIMEOUT`` must exceed the slowest legitimate non-streaming
#: response. It bounds the *socket*, per read and per write, not the total
#: request: a stream that writes continuously is not cut off by it. Raising it
#: weakens the slow-client and idle-connection protections; lowering it below
#: a real answer time will break normal requests.
REQUEST_TIMEOUT = env_settings.number("REQUEST_TIMEOUT", 30.0)

#: Simultaneous open connections per listener. At ~200 the measured thread cost
#: of an idle connection is 200 threads' worth of address space, so the default
#: is generous for a single-user UI and still finite.
MAX_CONNECTIONS = env_settings.number("MAX_CONNECTIONS", 256)

#: Simultaneous SSE streams. Deliberately below ``MAX_CONNECTIONS``: a stream
#: pins its thread for as long as the model takes, so if streams could take the
#: whole pool, ordinary API calls would queue behind them and the UI would look
#: hung. With this ceiling, a burst of streams costs at most this many threads
#: and the rest of the pool stays available for normal requests.
MAX_SSE_CONNECTIONS = env_settings.number("MAX_SSE_CONNECTIONS", 32)

#: Hard ceiling on one SSE response. Defaults to ``RAG_TIMEOUT`` because that is
#: the model call's own bound and nothing shorter can pre-empt it; lowering this
#: makes a stream emit a truncated-answer event sooner rather than extending it.
SSE_MAX_SECONDS = env_settings.number("SSE_MAX_SECONDS", float(int(llm_client.RAG_TIMEOUT)))

#: Listen backlog. The stdlib default is 5, which refuses a connection burst in
#: the kernel before the server can answer with a status.
LISTEN_BACKLOG = env_settings.number("LISTEN_BACKLOG", 128)


MAX_BODY = 128 * 1024


# ── Health and readiness ─────────────────────────────────────────────────────
# Two endpoints because they answer two different questions, and a load
# balancer acts on them differently.
#
# Liveness (/healthz) asks "is this process running". It may not check a
# dependency: a probe that fails when a dependency fails gets the orchestrator
# to kill the one process that is still healthy while the real fault sits
# somewhere it cannot restart.
#
# Readiness (/readyz) asks "can this process serve a question right now", which
# is only answerable by reading the graph.
#
# Neither reaches the network on purpose. Resolving the RAG backend probes
# Ollama, /api/company reaches Yahoo, and cold-start reaches SEC -- so a probe
# that touched any of them would turn a balancer's poll into an outbound request
# storm and report a third party's outage as FinGraph being unhealthy.
#
# Neither response carries the database path, a credential, or an exception
# message: both are served without authentication, and both are exactly the
# responses that end up in shared monitoring dashboards.

_STARTED_MONOTONIC = time.monotonic()


def _service_identity(service: str) -> dict[str, Any]:
    return {
        "service": service,
        "pid": os.getpid(),
        "uptime_seconds": round(time.monotonic() - _STARTED_MONOTONIC, 3),
    }


def liveness_payload(service: str) -> dict[str, Any]:
    """Body for /healthz. Reads no dependency and opens no socket.

    ``ready`` is deliberately absent rather than true: a probe that reports
    readiness it never checked is worse than one that reports none, because a
    balancer cannot tell which one to trust.
    """
    payload = _service_identity(service)
    payload["status"] = "alive"
    payload["checks"] = {"process": {"status": "ok"}}
    payload["note"] = (
        "process liveness only; it does not imply the graph is readable. "
        "Use /readyz to decide whether to route traffic here."
    )
    return payload


#: What a reader is told when the graph cannot be read. The detail can carry a
#: file path, so it goes to the log only.
GRAPH_FAILURE_MESSAGE = "The knowledge graph could not be read. Try again."


def _is_graph_failure(exc: BaseException) -> bool:
    """True for a graph error, including one the router has wrapped."""
    return any(isinstance(e, graph_store.GraphError) for e in (exc, exc.__cause__))


def readiness_payload(kg: Any, service: str) -> dict[str, Any]:
    """Body for /readyz, plus the boolean the caller turns into a status code.

    Every check is local and already in memory or in the open graph handle, so
    building this costs one bounded query and no I/O beyond it.
    """
    checks: dict[str, Any] = {}
    failed: list[str] = []

    def record(name: str, ok: bool, **extra: Any) -> None:
        checks[name] = {"status": "ok" if ok else "failed", **extra}
        if not ok:
            failed.append(name)

    probe = getattr(kg, "probe_read", None)
    freshness = getattr(kg, "probe_freshness", None)
    schema = getattr(kg, "schema", None)
    lifecycle = getattr(kg, "lifecycle", None)

    # A draining server still has a readable graph, so every check below passes
    # while the process is on its way out. Saying "ready" then would leave it in
    # the balancer until the socket closes. Draining is reported as its own
    # reason, and /readyz is exempt from the drain's request gate precisely so
    # this can be seen.
    draining = bool(lifecycle is not None and lifecycle.draining)

    if not callable(probe):
        record("graph_initialized", False, detail="graph handle is missing or unusable")
        record("schema_detected", False, detail="not attempted")
        record("database_readable", False, detail="not attempted")
        record("database_current", False, detail="not attempted")
    else:
        record("graph_initialized", True)
        # detect_schema() landing on neither shape means every count in the app
        # silently reports zero. Readiness has to call that what it is.
        record("schema_detected", schema in ("blueprint", "engine"), value=str(schema))
        try:
            readable, detail, latency_ms = probe()
        except Exception as exc:
            # Readiness reports on the server, so it is the one handler that
            # must never answer with a traceback: an orchestrator reads the
            # status line, and a 500 here says nothing about whether to route.
            log.warning("readiness probe raised: %s", type(exc).__name__)
            readable, detail, latency_ms = False, type(exc).__name__, None
        record("database_readable", readable, detail=detail, latency_ms=latency_ms)

        complete_probe = getattr(kg, "probe_schema", None)
        if callable(complete_probe) and readable:
            complete, complete_detail = complete_probe()
            record("schema_complete", complete, detail=complete_detail)

        # Reported separately from the read: the read is what the handle can do,
        # this is whether it is the right handle. A rebuild under a live server
        # passes the read and fails here, which is the whole point.
        if callable(freshness):
            try:
                current, current_detail = freshness()
            except Exception as exc:
                log.warning("freshness probe raised: %s", type(exc).__name__)
                current, current_detail = False, type(exc).__name__
            record("database_current", current, detail=current_detail)
        else:
            record("database_current", False, detail="handle cannot be checked")


    payload = _service_identity(service)
    payload["status"] = "not_ready" if failed else "ready"
    payload["ready"] = not failed
    payload["checks"] = checks
    if draining:
        # Last, so it is visible next to a status that still says otherwise:
        # the checks are all genuinely passing, the process is genuinely on its
        # way out, and reporting only "ready" would hide the second fact.
        payload["ready"] = False
        payload["status"] = "draining"
        payload["failed_checks"] = list(failed) + ["draining"]
        payload["checks"]["draining"] = {
            "status": "failed",
            "detail": lifecycle.report()["shutdown_reason"] or "shutdown in progress",
            "inflight_requests": lifecycle.inflight,
        }
    elif failed:
        payload["failed_checks"] = failed
    return payload


# ── HTTP Server Request Handler ───────────────────────────────────────────────

class _SseDeadlineExceeded(Exception):
    """One SSE response outlived ``SSE_MAX_SECONDS``.

    Carries the event that was being sent when the limit was hit, so the
    terminal ``done`` frame can say where the stream stopped instead of just
    that it did.
    """

    def __init__(self, event: str) -> None:
        super().__init__(f"stream exceeded its deadline during {event!r}")
        self.event = event


class _Handler(BaseHTTPRequestHandler):
    server_version = "blueprint-graphrag-ui"
    protocol_version = "HTTP/1.1"

    #: Socket timeout for reading a request and writing a response.
    #:
    #: The stdlib default is ``None``, which with HTTP/1.1 keep-alive means a
    #: thread blocks forever in ``readline()`` after answering a connection that
    #: then goes idle. Measured: 200 idle connections held 219 threads
    #: indefinitely, and 100 stalled sockets held 100 more. Setting this makes
    #: ``StreamRequestHandler.setup`` call ``settimeout`` and
    #: ``handle_one_request`` close the connection on expiry, so an idle or
    #: half-sent connection costs a thread for at most this long.
    #:
    #: It bounds the socket per read and per write, not the request as a whole:
    #: a stream that keeps writing is never cut off by it, which is why SSE
    #: lifetime is bounded separately by ``SSE_MAX_SECONDS``.
    #: Fallback socket timeout. The effective value is the listener's
    #: ``Limits.request_timeout``, applied in :meth:`setup`, because
    #: ``StreamRequestHandler`` reads the *handler's* ``timeout`` and so would
    #: otherwise ignore a per-listener setting entirely.
    timeout = REQUEST_TIMEOUT

    kg: graph_store.KnowledgeGraph

    def setup(self) -> None:
        limits = getattr(self.server, "limits", None)
        if limits is not None:
            self.timeout = limits.request_timeout
        super().setup()

    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug("%s — %s", self.address_string(), fmt % args)

    def _send(self, status: int, body: bytes, ct: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # Include request ID in response headers for client-side tracing
        request_id = getattr(self, "_request_id", None) or get_request_id()
        if request_id:
            self.send_header("X-Request-ID", request_id)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, payload: Any, status: int = 200) -> None:
        self._send(status, json.dumps(payload, default=str).encode(), "application/json; charset=utf-8")

    def _err(self, status: int, msg: str) -> None:
        self._json({"error": msg}, status)

    def _health(self, payload: dict[str, Any], status: int) -> None:
        """Send a health body through _send rather than _json.

        _NextHandler._json hardcodes 200 and takes no status argument, so a 503
        routed through it would either misreport readiness to the balancer or
        raise. Both classes' _send takes the status and sets Content-Length,
        which is also what keeps a 503 from hanging a keep-alive client.
        """
        self._send(status, json.dumps(payload, default=str).encode(),
                   "application/json; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        self._guarded(self._get)

    def do_POST(self) -> None:  # noqa: N802
        self._guarded(self._post)

    def _guarded(self, fn: Any) -> None:
        """Count the request in, run it, count it out.

        Two jobs, and both are about shutdown:

        * Refuse work that arrives after the drain began, at admission, before a
          handler body runs. Refusing late would mean refusing from inside a
          query that has already taken the graph lock.
        * Account for the request so the drain knows what it is waiting for.
          ``daemon_threads = True`` means ``socketserver`` tracks none of these
          threads, so nothing else can answer "is anything still running?".

        The ``finally`` is what makes the count trustworthy: a request that
        raises must decrement too, or the drain waits out its whole deadline on a
        number that will never reach zero.
        """
        # Generate and set request ID for this request
        request_id = generate_request_id()
        token = set_request_id(request_id)
        # Add request ID to response headers for client-side tracing
        self._request_id = request_id

        lifecycle = getattr(self.server, "lifecycle", None)
        admitted = False
        if lifecycle is not None:
            try:
                admitted = lifecycle.enter_request(self.path)
            except ShutdownStarted as exc:
                # 503 with Content-Length and Connection: close. The header
                # matters: without it a keep-alive client sits waiting on a body
                # that never comes and reports the drain as a network failure.
                self.close_connection = True
                self._send(
                    503,
                    json.dumps({"error": str(exc), "draining": True}).encode(),
                    "application/json; charset=utf-8",
                )
                clear_request_id(token)
                return
        try:
            self._run_guarded(fn)
        finally:
            if lifecycle is not None and admitted:
                lifecycle.exit_request()
            clear_request_id(token)

    def _run_guarded(self, fn: Any) -> None:
        """Run a handler body, turning an unexpected raise into a 500.

        socketserver handles an exception escaping do_POST by printing a
        traceback to stderr and closing the socket *without writing a
        response*. The browser reports that as ``Failed to fetch`` -- with no
        status, no body, and no clue which of the two very different causes it
        was: the server is gone, or the server just failed. The traceback is
        the only real diagnosis, and it is on the terminal that is running the
        server, which is not where the reader is looking.

        So the answer goes in the response, where the failure is being
        reported, and the same message goes to the log.
        """
        try:
            fn()
        except (BrokenPipeError, ConnectionResetError):
            # The client hung up. Nothing to report and nothing to fix.
            raise
        except Exception as exc:
            request_id = getattr(self, "_request_id", None) or get_request_id()
            log.exception(
                "unhandled error serving %s %s",
                self.command, self.path,
                extra={"request_id": request_id} if request_id else {}
            )
            try:
                if _is_graph_failure(exc):
                    self._err(503, GRAPH_FAILURE_MESSAGE)
                else:
                    self._err(500, f"{type(exc).__name__}: {exc}")
            except Exception:
                # The socket is already gone; the log line above is all we get.
                pass

    def _get(self) -> None:
        parsed = urlparse(self.path)
        p, qs = parsed.path, parse_qs(parsed.query)
        # Ahead of every other route, and touching none of their state, so a
        # balancer can still reach a verdict while the graph is unusable.
        if p == "/healthz":
            payload = liveness_payload(self.server_version)
            # Liveness stays 200 while draining: the process is healthy, it is
            # finishing up on purpose. A supervisor that saw it go unhealthy
            # here would escalate to SIGKILL and destroy the very in-flight
            # requests the grace period exists to protect.
            lifecycle = getattr(self.server, "lifecycle", None)
            if lifecycle is not None:
                payload.update(lifecycle.report())
            # Occupancy, so an operator can see a server that is refusing
            # connections because it is full rather than because it is broken.
            connections = getattr(self.server, "connections", None)
            if connections is not None:
                payload["limits"] = connections.report()
            return self._health(payload, 200)
        if p == "/readyz":
            readiness = readiness_payload(self.kg, self.server_version)
            return self._health(readiness, 200 if readiness["ready"] else 503)
        if p in ("/", "/index.html"):
            # This server is the JSON/SSE API only; the browser UI is ui.fingraph.
            return self._send(200, b"FinGraph API. Use the UI: python -m ui.fingraph\n",
                              "text/plain; charset=utf-8")
        if p == "/api/stats":
            return self._json(self.kg.stats())
        if p == "/api/entities":
            q = (qs.get("q") or [""])[0].strip()
            limit = _int_param(qs, "limit", 200, maximum=1000)
            return self._json({"entities": self.kg.all_entities(query=q, limit=limit)})
        if p == "/api/graph":
            raw_seed = (qs.get("seed") or [""])[0].strip()
            seeds = [s.strip() for s in raw_seed.split(",") if s.strip()] if raw_seed else []
            hops = _int_param(qs, "hops", 2, minimum=1, maximum=3)
            limit = _int_param(qs, "limit", 250, maximum=500)
            return self._json(self.kg.neighborhood(seeds, hops=hops, limit=limit))
        if p == "/api/related":
            return self._json({"links": related.links((qs.get("ticker") or [""])[0])})
        if p == "/api/rag":
            return self._json(llm_client.get_backends().resolve())
        if p == "/api/reports":
            # List all canned reports
            return self._json({
                "reports": [
                    {"id": r["id"], "title": r["title"], "description": r["description"]}
                    for r in graph_store.CANNED_REPORTS
                ]
            })
        if p.startswith("/api/reports/"):
            report_id = p[len("/api/reports/"):]
            return self._json(graph_store.run_report(self.kg, report_id))
        return self._err(404, f"no route: {p}")

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def _post(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/ask":
            return self._api_ask()
        if parsed.path == "/api/rag":
            return self._api_rag()
        return self._err(404, f"no route: {parsed.path}")

    def _api_rag(self) -> None:
        """Accept a key or a backend choice, then report what is now in effect.

        The key is held in process memory and never echoed back: a response
        that repeated it would put the credential in the browser's devtools
        history and in any proxy log between here and the tab.
        """
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._err(400, "invalid Content-Length")
        if length <= 0:
            return self._err(400, "empty body")
        if length > MAX_BODY:
            return self._err(413, "body too large")
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception as exc:
            return self._err(400, f"invalid JSON: {exc}")
        if not isinstance(payload, dict):
            return self._err(400, "expected a JSON object")

        if "backend" in payload:
            requested = str(payload.get("backend") or "auto").strip().lower()
            if requested not in ("auto", "nvidia", "ollama"):
                return self._err(400, f"unknown backend: {requested}")
            llm_client.get_backends().set_backend(requested)

        if "key" in payload:
            key = str(payload.get("key") or "").strip()
            if key and not key.lower().startswith("nvapi-"):
                return self._err(400, "that does not look like an NVIDIA API key "
                                       "(expected it to start with nvapi-)")
            llm_client.get_backends().set_session_key(key)

        return self._json(llm_client.get_backends().resolve())

    def _send_followups(self, result: dict[str, Any]) -> None:
        """Suggested next questions, as their own event after ``done``."""
        followups = answering.followups_for(self.kg, result)
        if followups:
            self._send_sse("followups", {"followups": followups})

    def _send_words(self, text: str) -> None:
        """Stream *text* as word tokens, the way every route's answer arrives."""
        words = text.split(" ")
        for i, w in enumerate(words):
            self._send_sse("token", {"token": w + (" " if i < len(words) - 1 else "")})

    def _send_sse(self, event: str, data: dict[str, Any]) -> None:
        deadline = getattr(self, "_sse_deadline", None)
        if deadline is not None and time.monotonic() > deadline:
            # The stream outlived SSE_MAX_SECONDS. Raised rather than silently
            # dropped so the client gets one terminal ``done`` with a reason
            # instead of a stream that stops mid-sentence with no explanation.
            raise _SseDeadlineExceeded(event)
        payload = f"event: {event}\ndata: {json.dumps(data)}\n\n"
        self.wfile.write(payload.encode("utf-8"))
        self.wfile.flush()

    def _handle_sse_ask(
        self,
        question: str,
        fiscal_year: int | None = None,
        fiscal_quarter: str | None = None,
        form_type: str | None = None,
        scope_ticker: str | None = None,
    ) -> None:
        """Admit one stream against the stream ceiling, then run it.

        Streams get their own, lower ceiling than the connection pool. A stream
        pins a thread for as long as the model takes -- ``RAG_TIMEOUT``, 900s by
        default -- so with only a connection ceiling a burst of streams would
        take every thread in the pool and ordinary API calls would queue behind
        them. With a separate ceiling, a burst costs at most
        ``MAX_SSE_CONNECTIONS`` threads and the rest of the pool stays available.
        """
        counter = getattr(self.server, "connections", None)
        if counter is not None and not counter.try_acquire_sse():
            # Refused before any 200, and as ordinary JSON rather than an empty
            # event stream, so the client sees a status and a retry hint instead
            # of a 200 it will wait on forever for events that never come.
            #
            # ``_send`` rather than ``_err``: the reason ``_guarded`` writes its
            # draining 503 the same way. ``_NextHandler._err`` omits
            # Content-Length, and without it a keep-alive client cannot tell
            # where the body ends and waits for bytes that never come.
            self.close_connection = True
            self._send(
                503,
                json.dumps({
                    "error": (
                        f"too many concurrent streams "
                        f"(limit {counter.limits.max_sse_connections}); retry shortly"
                    ),
                    "limit": "max_sse_connections",
                }).encode(),
                "application/json; charset=utf-8",
            )
            return
        try:
            # Bounds the stream's output, not the model call: ask_rag has no
            # timeout parameter, so a model call already in flight still runs to
            # RAG_TIMEOUT. This is what makes an operator-lowered SSE_MAX_SECONDS
            # truncate the stream, and it is why the starvation protection above
            # counts streams rather than trusting this deadline.
            self._sse_deadline = time.monotonic() + SSE_MAX_SECONDS
            self._sse_started = time.monotonic()
            request_id = getattr(self, "_request_id", None) or get_request_id()
            self._run_sse(
                question,
                fiscal_year=fiscal_year,
                fiscal_quarter=fiscal_quarter,
                form_type=form_type,
                request_id=request_id,
                scope_ticker=scope_ticker,
            )
        except _SseDeadlineExceeded as exc:
            # The stream was already open, so this is still an SSE frame: the
            # client's reader is mid-stream and an HTML body would be noise.
            try:
                self._send_sse_unbounded("done", {
                    "status": "truncated",
                    "error": f"stream exceeded SSE_MAX_SECONDS ({SSE_MAX_SECONDS:.0f}s)",
                    "last_event": exc.event,
                    "ticker": None,
                    "stage_latencies_ms": {},
                    "graph_metrics": graph_metrics(
                        max_hop_depth=0, node_count=0, edge_count=0
                    ),
                    "latency_ms": round((time.monotonic() - self._sse_started) * 1000, 2),
                })
            except OSError:
                # The client hung up on receiving the truncation; nothing to add.
                pass
        finally:
            if counter is not None:
                counter.release_sse()
            self._sse_deadline = None

    def _send_sse_unbounded(self, event: str, data: dict[str, Any]) -> None:
        """Send one terminal SSE frame, ignoring the deadline.

        Only for the frame that *reports* the deadline being hit; every other
        frame goes through :meth:`_send_sse` so the limit cannot be bypassed by
        an exception handler.
        """
        self._sse_deadline = None
        self._send_sse(event, data)

    def _run_sse(
        self,
        question: str,
        fiscal_year: int | None = None,
        fiscal_quarter: str | None = None,
        form_type: str | None = None,
        request_id: str | None = None,
        scope_ticker: str | None = None,
    ) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("Access-Control-Allow-Origin", "*")
        # Include request ID in SSE response headers
        if request_id:
            self.send_header("X-Request-ID", request_id)
        self.end_headers()
        self.close_connection = True

        start_time = time.monotonic()
        # What ask_rag has reported so far: its route, then its stage timings.
        routed: dict[str, Any] = {}
        plan: list[str] = []
        durations: dict[str, float] = {}

        def elapsed() -> float:
            return round((time.monotonic() - start_time) * 1000.0, 2)

        def direct_message() -> str:
            return ("Querying the graph once per company" if routed.get("intent") == "corpus_scope"
                    else "Answering directly — no graph search needed")

        def unresolved() -> bool:
            """Routing could not settle on a company, so nothing is run."""
            return routed.get("route") == "AMBIGUOUS" and not routed.get("multi_company")

        announced: set[str] = set()

        def announce(stage: str) -> None:
            # ``stage`` accumulates, so a re-entry must not replay it.
            if stage in announced or stage not in plan:
                return
            announced.add(stage)
            self._send_sse("status", {
                "step": stage,
                "message": answering.STAGE_MESSAGES.get(stage, stage),
                "elapsed_ms": elapsed(),
            })

        def announce_exit(stage: str, duration_ms: float) -> None:
            durations[f"{stage}_ms"] = round(duration_ms, 2)
            if stage not in plan:
                return
            self._send_sse("status", {
                "step": stage,
                "message": answering.STAGE_MESSAGES.get(stage, stage),
                "elapsed_ms": elapsed(),
                "stage_duration_ms": round(duration_ms, 2),
                "stage_complete": True,
            })

        def on_route(info: dict[str, Any]) -> None:
            # Routing is over before its route is known, so its own stage
            # events are sent from here, after the plan.
            routed.update(info)
            if unresolved():
                self._send_sse("status", {"step": "ambiguous", "message": "Ambiguous entity",
                                          "request_id": request_id})
                return
            if info["route"] == GENERAL_ROUTE:
                self._send_sse("status", {
                    "step": "start", "stages": info["stages"], "route": GENERAL_ROUTE,
                    "message": direct_message(),
                })
                self._send_sse("status", {
                    "step": "routing", "message": answering.STAGE_MESSAGES["routing"],
                    "stage_complete": True,
                    "stage_duration_ms": durations.get("routing_ms", 0.0),
                })
                return
            plan.extend(info["stages"])
            self._send_sse("status", {
                "step": "start",
                "ticker": info["ticker"],
                "stages": list(plan),
                "message": answering.STAGE_MESSAGES[plan[0]],
            })
            announce("routing")
            announce_exit("routing", durations.get("routing_ms", 0.0))

        def on_detail(stage: str, info: dict[str, Any]) -> None:
            self._send_sse("detail", {"step": stage, **info})
            if stage == "routing" and routed.get("route") == GENERAL_ROUTE:
                self._send_sse("status", {"step": "synthesis", "message": direct_message()})

        try:
            self._send_sse("status", {"step": "routing", "message": "Analyzing entity...",
                                      "request_id": request_id})
            # ask_rag owns the whole sequence, routing included; this handler
            # only chooses how its stages and its result are delivered. Each
            # stage is forwarded as it happens, so a long model call does not
            # read as a hang.
            result = answering.ask_rag(
                self.kg,
                question,
                on_stage=announce,
                on_stage_exit=announce_exit,
                fiscal_year=fiscal_year,
                fiscal_quarter=fiscal_quarter,
                form_type=form_type,
                request_id=request_id,
                on_detail=on_detail,
                scope_ticker=scope_ticker,
                on_route=on_route,
            )
            ans = str(result.get("answer") or "")
            # The model's thinking, before its answer, so a client can show
            # the reasoning and then the reply in the order they were made.
            # The same text still rides on `done`; this only sends it first.
            reasoning = str(result.get("reasoning") or "").strip()
            if reasoning:
                self._send_sse("reasoning", {
                    "text": reasoning,
                    "model": result.get("rag_model") or "",
                })
            # Ahead of the words, so a page that lays the change out as a table
            # does not first print the sentences and then swap them.
            if result.get("comparison"):
                self._send_sse("comparison", result["comparison"])
            if unresolved():
                self._send_sse("token", {"token": result["message"]})
            else:
                self._send_words(ans)
            # ask_rag's stage timings are forwarded; only ``total`` is replaced
            # with the duration the client actually experienced.
            stages = dict(result.get("stage_latencies_ms") or {})
            stages["total"] = elapsed()
            # The whole result, so a stream carries the same verdict, sources
            # and status as the JSON response. ``complete`` only fills in for
            # a result that states no status of its own.
            done = {
                **result,
                "status": result.get("status") or "complete",
                "route": result.get("route") or routed.get("route"),
                "ticker": result["ticker"] if "ticker" in result else routed.get("ticker"),
                "stage_latencies_ms": stages,
                "graph_metrics": result.get("graph_metrics") or graph_metrics(
                    max_hop_depth=0, node_count=0, edge_count=0
                ),
                "latency_ms": elapsed(),
                "request_id": request_id,
                # A plain string even when ask_rag reported a failure.
                "answer": ans,
            }
            self._send_sse("done", done)
            # After ``done``: the verdict, sources and graph never wait on it.
            self._send_followups(done)
        except _SseDeadlineExceeded:
            # Not a failure of the question: the stream hit its lifetime limit.
            # The broad handler below would report this as an error frame and
            # lose the distinction, so it is re-raised for _handle_sse_ask to
            # turn into a terminal ``done`` with status "truncated".
            raise
        except Exception as exc:
            log.exception("streamed answer failed")
            message = GRAPH_FAILURE_MESSAGE if _is_graph_failure(exc) else str(exc)
            self._send_sse("error", {"error": message, "step": "failed"})
            self._send_sse("done", {
                "status": "error",
                "error": message,
                "ticker": None,
                # Timings for the stages that did run before the failure. A
                # stage that never started is 0.0, not missing, so a client can
                # tell "never ran" from "took no measurable time".
                "stage_latencies_ms": {**StageTimer(request_id=request_id).as_wire(), **durations},
                "graph_metrics": graph_metrics(
                    max_hop_depth=0, node_count=0, edge_count=0
                ),
                "latency_ms": elapsed(),
            })

    def _api_ask(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._err(400, "invalid Content-Length")
        if length <= 0:
            return self._err(400, "empty body")
        if length > MAX_BODY:
            return self._err(413, "body too large")

        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception as exc:
            return self._err(400, f"invalid JSON: {exc}")

        question = str(payload.get("question") or "").strip()
        if not question:
            return self._err(400, "question is required")

        # Extract temporal filters from payload
        fiscal_year = payload.get("fiscal_year")
        if fiscal_year is not None:
            try:
                fiscal_year = int(fiscal_year)
            except (ValueError, TypeError):
                fiscal_year = None
        
        fiscal_quarter = payload.get("fiscal_quarter")
        if fiscal_quarter is not None:
            fiscal_quarter = str(fiscal_quarter).strip().upper()
            if fiscal_quarter not in ("FY", "Q1", "Q2", "Q3", "Q4", "H1", "H2"):
                fiscal_quarter = None
        
        form_type = payload.get("form_type")
        if form_type is not None:
            form_type = str(form_type).strip().upper()
            if not form_type:
                form_type = None
        # The issuer a session has selected: the question is about it even when
        # it names no company ("What is its operating margin?").
        scope_ticker = normalise_scope(payload.get("scope_ticker"))

        accept_header = self.headers.get("Accept", "")
        qs = parse_qs(urlparse(self.path).query)
        is_stream = (
            "text/event-stream" in accept_header
            or qs.get("stream", ["false"])[0].lower() in ("true", "1")
            or bool(payload.get("stream"))
        )

        if not is_stream:
            request_id = getattr(self, "_request_id", None) or get_request_id()
            result = answering.ask_rag(
                self.kg, question, 
                fiscal_year=fiscal_year, 
                fiscal_quarter=fiscal_quarter, 
                form_type=form_type,
                request_id=request_id,
                scope_ticker=scope_ticker,
            )
            result["followups"] = answering.followups_for(self.kg, result)
            return self._json(result)

        self._handle_sse_ask(question, fiscal_year=fiscal_year, fiscal_quarter=fiscal_quarter, form_type=form_type,
                             scope_ticker=scope_ticker)


def _int_param(qs: dict, name: str, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    raw = (qs.get(name) or [""])[0].strip()
    try:
        v = int(raw) if raw else default
    except ValueError:
        return default
    if minimum is not None: v = max(minimum, v)
    if maximum is not None: v = min(maximum, v)
    return v


# ── Server Runner ─────────────────────────────────────────────────────────────

def parse_ports(spec: str | int | Sequence[int]) -> list[int]:
    """Turn ``--port 9000,8765`` or ``9000`` into a list of ports.

    A string is split on commas, so the flag reads the way the user would say
    it. Anything that is not an integer is a typo worth refusing before a
    socket is bound, not after.
    """
    if isinstance(spec, int):
        return [spec]
    if isinstance(spec, str):
        parts = [p.strip() for p in spec.split(",") if p.strip()]
    else:
        parts = [int(p) for p in spec]
    ports = []
    for part in parts:
        try:
            ports.append(int(part))
        except (TypeError, ValueError):
            raise ValueError(f"not a port number: {part!r}") from None
    if not ports:
        raise ValueError("at least one port is required")
    return ports


def _port_is_free(host: str, port: int) -> bool:
    """Whether *port* can be bound, asked without SO_REUSEADDR.

    ``HTTPServer.allow_reuse_address`` is on, and on Windows SO_REUSEADDR does
    not mean "ignore TIME_WAIT" as it does on Linux -- it lets a second socket
    bind a port that is already *listening*, with no error. So a port that is
    already serving something else binds cleanly here and the two fight over
    the connections. Probing first turns that into a clear refusal.
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def http_limits() -> Limits:
    """Build the listener ceilings for this process.

    The four transport ceilings come from :meth:`Limits.from_env`, which owns
    the variable names and the fallbacks, so the other HTTP entry points in the
    repository answer to the same names. ``SSE_MAX_SECONDS`` is then overridden
    because its default is package-specific: it tracks ``RAG_TIMEOUT``, the
    model call's own bound, rather than a fixed number.

    The module-level constants above are evaluated at import, not per call, so
    changing the environment after startup does not move a live ceiling. That
    matches every other setting in this module and is deliberate: a running
    server's limits should not change underneath it. Set the variables before
    launching the process.
    """
    return replace(
        Limits.from_env(lambda name: env_settings.setting(name, "")),
        sse_max_seconds=SSE_MAX_SECONDS,
    )


def _listeners(
    host: str,
    ports: Sequence[int],
    handler: type,
    limits: Limits | None = None,
) -> list[BoundedThreadingHTTPServer]:
    """Bind one listener per port, all serving the same *handler*.

    Split out of :func:`serve` so the part that can actually fail is reachable
    from a test: a second port that fails to bind, or a shutdown that only
    closes one of them, is invisible in a function that blocks forever and
    keeps its servers to itself.

    Each listener gets its own :class:`ConnectionCounter`, because the ceilings
    are per port. One shared counter would let a burst on the second port refuse
    connections on the first.
    """
    taken = [p for p in ports if not _port_is_free(host, p)]
    if taken:
        raise OSError(
            f"port already in use: {', '.join(str(p) for p in taken)}. "
            f"Stop whatever is serving it, or name different ports with --port."
        )
    ceilings = limits if limits is not None else http_limits()
    servers = []
    try:
        for number in ports:
            server = BoundedThreadingHTTPServer((host, number), handler, limits=ceilings)
            servers.append(server)
    except Exception:
        # One port already taken must not leave the earlier ones listening.
        for server in servers:
            server.server_close()
        raise
    return servers


def serve(host: str = "127.0.0.1", port: int | Sequence[int] = 9000,
          open_browser: bool = True, read_only: bool = True,
          db_path: Path | graph_store.hydra_graph.HydraTarget | None = None) -> None:
    _configure_logging()
    ports = parse_ports(port)
    kg = graph_store.open_graph(db_path, read_only=read_only)
    if kg is None:
        log.error("No graph at %s. Build one: python -m sandbox_engine --reset", db_path)
        raise SystemExit(1)

    # Build the backend registry here, where the cost is visible at start-up,
    # rather than on the first question where it looks like a hang. This reads
    # the credential files and probes for a local Ollama.
    llm_client.get_backends()

    db_path = kg.path
    handler = type("_BoundHandler", (_Handler,), {"kg": kg})
    servers = _listeners(host, ports, handler)

    primary = f"http://{host}:{ports[0]}/"
    print(f"\n{'='*70}")
    print("  GraphRAG Viewer & Question Answering Engine")
    print(f"{'='*70}")
    for number in ports:
        suffix = "" if number == ports[0] else "   (same server, same graph)"
        print(f"  Web UI       : http://{host}:{number}/{suffix}")
    print(f"  Database     : {db_path}")
    try:
        stats = kg.stats()
    except graph_store.GraphError as exc:
        print(f"  Graph        : UNAVAILABLE. {exc}")
    else:
        print(f"  Schema       : {stats['schema']}")
        print(f"  Graph Stats  : {stats['nodes']} entities, {stats['edges']} relationships")
        where = {"nvidia": "NVIDIA NIM", "ollama": "local Ollama"}.get(stats["rag_backend"], "unavailable")
        print(f"  RAG Model    : {stats['rag_model'] or 'none'} via {where}")
        print(f"  Why          : {stats['rag_reason']}")
        if stats["rag_backend"] == "none":
            print(f"  Answers      : DISABLED. Paste a key in the browser, or run "
                  f"`ollama serve` and `ollama pull {llm_client.OLLAMA_MODEL}`, then re-ask.")
        print(f"  RAG Timeout  : {llm_client.RAG_TIMEOUT:.0f}s")
    ceilings = http_limits()
    print(f"  Req Timeout  : {ceilings.request_timeout:.0f}s")
    print(f"  Max Conns    : {ceilings.max_connections} "
          f"(streams: {ceilings.max_sse_connections}, backlog: {ceilings.listen_backlog})")
    print("  Press Ctrl-C to stop")
    print(f"{'='*70}\n")

    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(primary)).start()

    print(f"  Shutdown     : {SHUTDOWN_TIMEOUT:.0f}s grace period on SIGINT/SIGTERM")
    print("  Press Ctrl-C to stop")
    print(f"{'='*70}\n")

    coordinator = ShutdownCoordinator(service="query-ui", timeout=SHUTDOWN_TIMEOUT)
    install_signal_handlers(coordinator)
    # Deliberately not restored afterwards. serve() blocks for the process's
    # whole life and only returns on the way out, so restoring SIG_DFL would
    # hand the last few instructions before exit back to the kernel's default
    # disposition -- and a supervisor that retries its SIGTERM would then kill a
    # process that had already closed its graph and released its ports, turning
    # a clean shutdown into a signal death. The handler stays installed and
    # swallows anything that arrives after the drain has finished.
    try:
        summary = serve_until_signalled(
            servers, coordinator, graph=kg, background=coldstart_flow.background_queue
        )
    finally:
        # Belt and braces: serve_until_signalled closes the graph, but if it
        # raised partway the handle would otherwise be left open.
        _safe_close(kg)
    if summary.get("forced"):
        print(
            f"Stopped. {summary.get('dropped_requests', 0)} request(s) were still "
            f"running when the {SHUTDOWN_TIMEOUT:.0f}s grace period expired."
        )
    else:
        print("Stopped.")


def _safe_close(kg: Any) -> None:
    """Close a graph handle if it is still open, never raising.

    A second close raising during
    teardown would replace a real error with a confusing one.
    """
    try:
        kg.close()
    except Exception as exc:
        log.warning("closing the graph failed: %s: %s", type(exc).__name__, exc)


def _main() -> None:
    _configure_logging()
    p = argparse.ArgumentParser(
        prog="python -m sandbox_engine.query_ui",
        description="GraphRAG Question Answering UI for the filing graph",
    )
    p.add_argument("--port", default="9000",
                   help="one port, or several separated by commas -- all served "
                        "from the same process over one graph handle, e.g. "
                        "--port 9000,8765")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--db", type=Path, default=None,
                   help="a graph file to serve instead of HydraDB")
    p.add_argument("--read-write", action="store_true",
                   help="accepted for compatibility; a server only reads")
    args = p.parse_args()
    try:
        ports = parse_ports(args.port)
        serve(args.host, ports, open_browser=not args.no_browser,
              read_only=not args.read_write, db_path=args.db)
    except OSError as exc:
        log.error("%s", exc)
        raise SystemExit(1)
    except ValueError as exc:
        log.error("%s", exc)
        raise SystemExit(2)


if __name__ == "__main__":
    _main()
