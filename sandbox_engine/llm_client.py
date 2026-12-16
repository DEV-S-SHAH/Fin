"""The optional model: backend selection, keys, calls and streaming.

Graph-only mode (the default, ADR-0004) never calls out from here.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, NamedTuple
from .retrieval import (  # noqa: F401  (re-exported: callers and tests import these from here)
    Retrieval, Retriever, _bound_metric_periods, _is_overview_question, _names_issuer,
    _owned_risk_ids, _period_label, _prune_filings, _segment_name_matches,
    _wants_section_index, merge_edges, merge_nodes, retriever_for,
)
from .ssrf import SSRFConfig, validate_url
from .observability import (
    get_request_id,
    record_ollama_probe,
)
from . import deadline
from . import env_settings

log = logging.getLogger("graphrag_ui")

# SSRF config that allows localhost for Ollama probe (expected to fail in prod)
OLLAMA_SSRF_CONFIG = SSRFConfig(
    allowed_hosts=frozenset({"127.0.0.1", "localhost", "::1"}),
    allow_localhost=True,
    follow_redirects=False,
    max_redirects=5,
)


# NVIDIA OpenAI client configuration
NVIDIA_BASE_URL = env_settings.setting("NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1").rstrip("/")
NVIDIA_MODEL = env_settings.setting("NVIDIA_MODEL", "nvidia/nemotron-3-ultra-550b-a55b")

# Ollama serves an OpenAI-compatible API on localhost, so the same client and
# the same request body work against it -- only the base URL, the model name and
# the timeout change. ``ollama`` is the conventional placeholder key; the local
# server ignores it but the client refuses to construct without one.
OLLAMA_BASE_URL = env_settings.setting(
    "RAG_OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1"
).rstrip("/")
OLLAMA_MODEL = env_settings.setting("RAG_OLLAMA_MODEL", "llama3.2")

#: An explicit pin still wins, so a reader with a working key can force the
#: local model (no network, no cost) by setting ``RAG_BACKEND=ollama``. Anything
#: else -- including the absent case -- resolves on credentials and reachability.
RAG_BACKEND = env_settings.setting("RAG_BACKEND", "auto").lower()

#: Generous, because a local 3B model on CPU is slower than a hosted one, and
#: the first request also pays the model load. The UI's fetch has no deadline
#: of its own, so this is the only thing standing between a slow answer and a
#: dropped connection -- "Failed to fetch" in the browser, with the request
#: still running.
RAG_TIMEOUT = env_settings.number("RAG_TIMEOUT", 900.0)

#: How many times a model call may be retried before the failure is reported.
#: Two, because the hosted endpoint's own failure mode under load is 503
#: "Service temporarily overloaded" -- a condition that clears on its own in
#: seconds, and that used to surface as a dead answer because the client was
#: built with no retries at all. The SDK only retries what is safe to repeat
#: (connection errors, 408, 409, 429, 5xx), so a malformed request or a
#: rejected key still fails on the first attempt.
RAG_RETRIES = env_settings.number("RAG_RETRIES", 2)

#: Ollama defaults to a 4k context, which the retrieved subgraph plus the
#: instructions can overrun; a truncated prompt loses the tail of the evidence
#: and the model answers from half a graph.
RAG_NUM_CTX = env_settings.number("RAG_NUM_CTX", 16384)

#: Nemotron's reasoning trace on the main answer call. Off by default: with it
#: on, the model wrote a long trace over the whole evidence block before the
#: first word of the answer, and the route waits for all of it. The answer is
#: graded by rule either way, so the trace adds latency, not integrity. Set
#: RAG_THINKING=1 to see the trace in the worksheet again.
RAG_THINKING = env_settings.setting("RAG_THINKING", "0").lower() in {"1", "true", "yes", "on"}

#: Output budget for the main answer when thinking is off. The answer format is
#: a direct sentence plus a few cited bullets, a few hundred tokens; 16k was
#: sized for a reasoning trace and let a rambling answer run on for a minute.
RAG_MAX_TOKENS = env_settings.number("RAG_MAX_TOKENS", 1536)

#: Each evidence line the model reads is cut to this many characters (tag,
#: provenance and Source always kept). Risk-factor prose chunks run to 2k
#: characters each and were most of the prompt for a one-figure question. The
#: grader still checks against the full evidence. 0 keeps every line whole.
RAG_EVIDENCE_LINE_CHARS = env_settings.number("RAG_EVIDENCE_LINE_CHARS", 600)

#: Probing a server that is not running is a refused connection, not a hang, so
#: the deadline only bounds a wedged one. Thirty seconds is short enough that
#: starting ``ollama serve`` after the UI is already up is noticed without a
#: restart, and long enough that the probe is not repeated on every question.
_OLLAMA_PROBE_TTL = 30.0
_OLLAMA_PROBE_TIMEOUT = 2.0
# Connect and read timeouts for Ollama probe (urllib uses single socket timeout)
_OLLAMA_PROBE_CONNECT_TIMEOUT = 2.0
_OLLAMA_PROBE_READ_TIMEOUT = 2.0


class RagBackends:
    """Resolves which model phrases answers, re-evaluated on every request.

    The backend used to be one module constant read at import, which made the
    wrong choice permanent: a reader with a working key in ``.env`` still got
    the local backend unless they also knew to set ``RAG_BACKEND=nvidia``, and
    the only remedy was editing a file and restarting. Resolution is a function
    of observable state -- which credentials exist, whether the local server
    answers -- so it belongs here rather than in a name someone has to remember.

    A key entered in the browser lives here and nowhere else. It is not written
    to ``.env``, not logged, and not included in any response body; it dies with
    the process.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._session_key = ""
        self._forced = RAG_BACKEND if RAG_BACKEND in ("nvidia", "ollama") else ""
        self._stored_key_rejected = ""
        self._probe: tuple[float, bool, list[str]] = (0.0, False, [])

    def set_session_key(self, key: str) -> None:
        with self._lock:
            self._session_key = key.strip()
            self._stored_key_rejected = ""

    def clear_session_key(self) -> None:
        with self._lock:
            self._session_key = ""

    def set_backend(self, name: str) -> None:
        """Pin a backend, or pass ``"auto"`` to hand the choice back."""
        with self._lock:
            self._forced = name.strip().lower() if name.strip().lower() in ("nvidia", "ollama") else ""

    def reject_key(self) -> str:
        """Record that the active key was refused upstream, and return its source.

        A 401 or 403 means the credential exists and was not accepted. Left
        alone, auto-resolution would pick the same key again for the next
        question, so the reader would be offered the identical failure once per
        attempt. The stored key is marked rather than the session key cleared so
        that a key typed into the browser survives a rotation of the stored one.
        """
        with self._lock:
            if self._session_key:
                self._session_key = ""
                return "the key entered in this browser"
            self._stored_key_rejected = "1"
            return "the key in .env or the environment"

    def ollama_models(self, refresh: bool = False) -> tuple[bool, list[str]]:
        """Whether the local server answers, and which models it has pulled."""
        with self._lock:
            checked, reachable, models = self._probe
            if not refresh and (time.monotonic() - checked) < _OLLAMA_PROBE_TTL:
                return reachable, models
        reachable, models = self._probe_ollama()
        with self._lock:
            self._probe = (time.monotonic(), reachable, models)
        return reachable, models

    def _probe_ollama(self) -> tuple[bool, list[str]]:
        url = f"{OLLAMA_BASE_URL}/models"
        # urllib uses a single socket timeout; use the more restrictive of connect/read
        probe_timeout = min(_OLLAMA_PROBE_CONNECT_TIMEOUT, _OLLAMA_PROBE_READ_TIMEOUT)
        request_id = get_request_id()
        
        # Validate URL against SSRF protection (allow localhost for Ollama probe)
        valid, error = validate_url(url, OLLAMA_SSRF_CONFIG)
        if not valid:
            record_ollama_probe(success=False)
            log.debug(
                "ollama_probe_ssrf_blocked",
                extra={
                    "request_id": request_id,
                    "error": error,
                    "url": url,
                },
            )
            return False, []
        
        try:
            with urllib.request.urlopen(url, timeout=probe_timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError, TimeoutError) as exc:
            record_ollama_probe(success=False)
            log.debug(
                "ollama_probe_failed",
                extra={
                    "request_id": request_id,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                },
            )
            return False, []
        names = []
        for entry in payload.get("data") or []:
            name = (entry or {}).get("id")
            if name:
                names.append(str(name))
        record_ollama_probe(success=True)
        log.debug(
            "ollama_probe_success",
            extra={
                "request_id": request_id,
                "models": names,
            },
        )
        return True, sorted(names)

    def resolve(self) -> dict[str, Any]:
        """The backend to use now, and why. Never raises."""
        stored = _load_api_key()
        with self._lock:
            session_key = self._session_key
            forced = self._forced
            stored_rejected = bool(self._stored_key_rejected)

        reachable, models = self.ollama_models()
        base_key = {
            "key_present": False,
            "key_source": "",
            "stored_key_rejected": stored_rejected,
            "ollama_reachable": reachable,
            "ollama_models": models,
            "forced": forced,
        }

        if forced == "ollama":
            return {**base_key, "backend": "ollama", "base_url": OLLAMA_BASE_URL,
                    "model": OLLAMA_MODEL, "reason": "RAG_BACKEND=ollama pins the local model."}
        if forced == "nvidia":
            if session_key or (stored and not stored_rejected):
                return self._nvidia(session_key or stored, base_key)
            return {**base_key, "backend": "none", "base_url": NVIDIA_BASE_URL,
                    "model": NVIDIA_MODEL,
                    "reason": "RAG_BACKEND=nvidia is set but no API key was found."}

        if session_key:
            return self._nvidia(session_key, base_key)
        if stored and not stored_rejected:
            return self._nvidia(stored, base_key)
        if reachable:
            reason = ("No NVIDIA key found, and the local model server is running, "
                      f"so answers use {OLLAMA_MODEL}.")
            if stored_rejected:
                reason = ("The stored NVIDIA key was refused upstream, so answers "
                          f"use the local model {OLLAMA_MODEL} instead.")
            return {**base_key, "backend": "ollama", "base_url": OLLAMA_BASE_URL,
                    "model": OLLAMA_MODEL, "reason": reason}
        return {**base_key, "backend": "none", "base_url": "", "model": "",
                "reason": ("No NVIDIA key was found and no local model server is "
                           "running, so there is nothing to phrase answers with.")}

    def _nvidia(self, key: str, base: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            source = "browser" if self._session_key else "file"
        reason = ("Using the hosted NVIDIA model." if source == "file"
                  else "Using the hosted NVIDIA model with the key from this browser.")
        return {**base, "backend": "nvidia", "base_url": NVIDIA_BASE_URL,
                "model": NVIDIA_MODEL, "key_present": True, "key_source": source,
                "reason": reason}

    def credentials(self, backend: str) -> tuple[str, str]:
        """``(api_key, base_url)`` for *backend*. Local runs on a placeholder."""
        if backend != "nvidia":
            return "ollama", OLLAMA_BASE_URL
        with self._lock:
            session_key = self._session_key
        return session_key or _load_api_key(), NVIDIA_BASE_URL


def get_backends() -> RagBackends:
    """The backend registry, built on first use and cached thereafter.

    ``RagBackends`` owns mutable process state -- a lock, the key typed into the
    browser, a forced-backend pin -- so there is exactly one of them and it has
    to be shared. What it must not do is exist before anything asks for it:
    constructing it reads credential files and probes for a local Ollama, and
    doing that merely because a module was imported makes ``import
    sandbox_engine.query_ui`` cost something and reach the filesystem.

    Every reference goes through here rather than naming the global. A module
    ``__getattr__`` fires for attribute access (``query_ui.BACKENDS``) but *not*
    for a bare global lookup inside a function, so a plain ``get_backends().resolve()``
    raises ``NameError`` in a fresh process -- it only appeared to work in the
    test suite because a test had already touched the module attribute first.
    Reading ``globals()`` here keeps one code path for both spellings and stays
    correct whether the name is absent, lazily built, or patched.
    """
    backends = globals().get("BACKENDS")
    if backends is None:
        backends = RagBackends()
        globals()["BACKENDS"] = backends
    return backends


def __getattr__(name: str) -> Any:
    """Expose the backend registry as a module attribute (PEP 562).

    Keeps ``query_ui.BACKENDS`` readable -- and patchable, which the test suite
    relies on -- without constructing it during import.
    """
    if name == "BACKENDS":
        return get_backends()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _load_api_key() -> str:
    """The key for the question box, in precedence order.

    1. the ``NVIDIA_API_KEY`` (or ``OPENAI_API_KEY``) environment variable;
    2. ``sandbox_engine/.env``;
    3. the repository root ``.env``.

    Both names and both files are accepted because the root ``.env`` is the one
    a reader is told to copy from ``.env.example``, and it carries
    ``OPENAI_API_KEY`` for the legacy ``graphrag`` package while this module
    historically looked only for ``NVIDIA_API_KEY`` in its own directory. A
    setup step that silently does nothing is worse than one spelled out.

    A parser rather than ``python-dotenv``, which is not an dependency here: the
    file is a flat ``KEY=value`` list and a regex is enough for it. The key used
    to be a literal in this source file, which put a live credential in a file
    people copy around; everything except the question box works without one.

    Called on demand, never at import. A module-level ``NVIDIA_API_KEY =
    _load_api_key()`` read a live credential into module state the moment
    anything imported this file, and nothing ever read it back --
    ``RagBackends`` already calls this per resolution, so a key typed into the
    browser or added to the environment took effect immediately while the
    cached copy went stale and only lingered.
    """
    for name in ("NVIDIA_API_KEY", "OPENAI_API_KEY"):
        found = env_settings.setting(name)
        if found:
            return found
    return ""


def explain_api_error(exc: Exception, state: dict[str, Any]) -> str:
    """Turn an upstream failure into something the reader can act on.

    A bare ``403 Authorization failed`` in the answer box looks like a bug in
    this app. It is not: the key authenticated, so the request was refused
    further up, and the two refusals mean different things. The local backend
    has its own common failure -- the server simply is not running -- which is
    worth naming, because "Failed to fetch" gives the reader nothing to act on.
    """
    status = getattr(exc, "status_code", None)
    if state["backend"] == "ollama":
        name = type(exc).__name__
        if name in ("APIConnectionError", "ConnectError", "ConnectionError"):
            return (
                f"Could not reach the local model server at {OLLAMA_BASE_URL}. "
                f"Start it with `ollama serve` and confirm "
                f"`ollama list` shows {OLLAMA_MODEL}. The graph explorer below "
                f"does not need it."
            )
        if name in ("APITimeoutError", "Timeout"):
            return (
                f"{OLLAMA_MODEL} did not answer within {RAG_TIMEOUT:.0f}s. A local "
                f"model on CPU can be slow; raise RAG_TIMEOUT if the question "
                f"is a large one."
            )
        return f"Error talking to the local model {OLLAMA_MODEL}: {exc}"
    name = type(exc).__name__
    if name in ("APITimeoutError", "Timeout"):
        return (
            f"{NVIDIA_MODEL} did not answer within {RAG_TIMEOUT:.0f}s, after "
            f"{RAG_RETRIES} retr{'y' if RAG_RETRIES == 1 else 'ies'}. Ask again, "
            f"raise RAG_TIMEOUT, or answer locally with RAG_BACKEND=ollama. The "
            f"graph explorer below does not need it."
        )
    if name in ("APIConnectionError", "ConnectError", "ConnectionError"):
        # The SDK's own text is a bare "Connection error." -- the transport
        # failure that explains it (DNS, TLS, proxy, a dropped socket) sits on
        # the exception chain, so surface it instead of hiding it.
        cause = exc.__cause__ or exc.__context__
        detail = f" ({type(cause).__name__}: {cause})" if cause else ""
        return (
            f"Could not reach NVIDIA at {NVIDIA_BASE_URL}{detail}, after "
            f"{RAG_RETRIES} retr{'y' if RAG_RETRIES == 1 else 'ies'}. Check the "
            f"network, VPN or proxy (HTTPS_PROXY) and try again, or answer "
            f"locally with RAG_BACKEND=ollama. The graph explorer below does "
            f"not need it."
        )
    if status in (401, 403):
        where = get_backends().reject_key()
        recovered = get_backends().resolve()
        if recovered["backend"] == "ollama":
            tail = (f" Answers are no longer routed to a refused key; the next "
                    f"question will use the local model {OLLAMA_MODEL} instead.")
        else:
            tail = (" No local model server is running, so enter a working key "
                    "above before asking again.")
        return (
            f"NVIDIA refused the request ({status}). The key from {where} "
            f"authenticates but has no inference entitlement for {NVIDIA_MODEL}, "
            f"so answering is unavailable. Check the key's permissions at "
            f"build.nvidia.com, or enter a different one above.{tail} The graph "
            f"explorer below does not need it."
        )
    if status in (410, 504):
        return (
            f"{NVIDIA_MODEL} is unavailable upstream ({status}). NVIDIA's "
            f"deployment is retired or timing out; pick another model, or run "
            f"the local backend with RAG_BACKEND=ollama."
        )
    if status == 429:
        return "Rate limited by NVIDIA (429). Wait a moment and try again."
    if status in (500, 502, 503, 529):
        # 503 is what a capacity-limited endpoint returns, and it is the one
        # worth naming in plain words: the raw body is a dict that tells a
        # reader nothing they can act on, and "Error communicating with" reads
        # like their question was malformed. It is their question's fault
        # neither -- the request was fine and the service was full. Saying so is
        # also what keeps this from being read as a verdict on the evidence.
        return (
            f"NVIDIA's endpoint is temporarily overloaded ({status}) and did not "
            f"answer. This is a capacity problem on their side, not a problem "
            f"with the question: nothing was graded or refused, because no answer "
            f"was ever produced. Asking again in a moment usually works, and "
            f"RAG_BACKEND=ollama answers locally in the meantime. The graph "
            f"explorer below does not need either."
        )
    return f"Error communicating with {NVIDIA_MODEL}: {exc}"


def synthesis_extra_body(backend: str, *, thinking: bool) -> "dict[str, Any] | None":
    """Backend-specific request options for the main answer call.

    Ollama's knobs ride in ``extra_body`` because the hosted API would reject
    them as unknown parameters. For NVIDIA, ``thinking`` toggles Nemotron's
    reasoning trace (returned as ``reasoning_content``); it is sent explicitly
    either way so the model's own default never decides the latency.
    """
    if backend == "ollama":
        return {"options": {"num_ctx": RAG_NUM_CTX, "temperature": 0.2}}
    if backend == "nvidia":
        return {"chat_template_kwargs": {"enable_thinking": thinking}}
    return None


def answer_max_tokens(*, thinking: bool) -> int:
    """Output budget for the main answer; a reasoning trace needs far more room."""
    return 16384 if thinking else RAG_MAX_TOKENS


class StreamedAnswer(NamedTuple):
    """The model's reply to the main answer call, read off a stream."""

    content: str
    reasoning: str
    finish_reason: str | None
    first_token_s: float | None
    total_s: float

    @property
    def truncated(self) -> bool:
        return self.finish_reason == "length"


def stream_answer(
    client: Any,
    request: dict[str, Any],
    on_progress: "Callable[[dict[str, Any]], None] | None" = None,
    *,
    clock: "Callable[[], float]" = time.perf_counter,
    every: float = 0.5,
) -> StreamedAnswer:
    """Run the answer call as a stream and collect it.

    Streaming does not make the model faster, but it lets the progress view
    say how far the model has got instead of sitting silent until the last
    byte, and it measures time to first word. Only counts are reported while
    it runs: the prose itself is shown once the grader has checked it.
    """
    started = clock()
    first: float | None = None
    last_report = float("-inf")
    content: list[str] = []
    reasoning: list[str] = []
    finish: str | None = None
    for chunk in client.chat.completions.create(**{**request, "stream": True}):
        # The client's timeout is per read, so a trickling reply needs this.
        if deadline.expired():
            raise TimeoutError("the question ran out of time before the answer was finished")
        choices = getattr(chunk, "choices", None) or []
        if not choices:
            continue
        choice = choices[0]
        delta = getattr(choice, "delta", None)
        piece = getattr(delta, "content", None) or ""
        thought = (getattr(delta, "reasoning_content", None)
                   or getattr(delta, "reasoning", None) or "")
        if thought:
            reasoning.append(thought)
        if piece:
            content.append(piece)
        now = clock()
        if (piece or thought) and first is None:
            first = now - started
        finish = getattr(choice, "finish_reason", None) or finish
        if on_progress is not None and (piece or thought) and now - last_report >= every:
            last_report = now
            # Recounted from the joined text, so a word split across two
            # chunks counts once; an answer is a few hundred words at most.
            words = len("".join(content).split())
            try:
                on_progress({"words": words, "thinking": bool(thought and not piece),
                             "elapsed_s": round(now - started, 1)})
            except Exception:
                log.debug("answer progress was not delivered", exc_info=True)
    return StreamedAnswer("".join(content), "".join(reasoning), finish, first,
                          clock() - started)


def call_limits(backend: str, timeout: float, retries: int) -> "tuple[float, int]":
    """Per-attempt ``(timeout, retries)`` that fit in the question's deadline.

    A local server that timed out would only time out again, so it is not
    retried and each attempt may use all the time there is.
    """
    if backend == "ollama":
        retries = 0
    left = deadline.remaining()
    if left == float("inf"):
        return timeout, retries
    return max(1.0, min(timeout, left / (retries + 1))), retries


def model_client(
    timeout: float | None = None, retries: int | None = None,
) -> "tuple[Any, str, dict[str, Any] | None] | None":
    """``(client, model, extra_body)`` for the configured model, or ``None``.

    The one place a short, non-reasoning model call is set up: cold-start
    answers, concept explanations and follow-up suggestions all use it.
    Graph-only mode returns ``None``, so each caller takes its no-model path.
    """
    if not model_allowed():
        return None
    state = get_backends().resolve()
    if state["backend"] == "none":
        return None
    try:
        from openai import OpenAI

        api_key, base_url = get_backends().credentials(state["backend"])
        per_try, tries = call_limits(
            state["backend"], RAG_TIMEOUT if timeout is None else min(RAG_TIMEOUT, timeout),
            RAG_RETRIES if retries is None else retries)
        client = OpenAI(base_url=base_url, api_key=api_key, timeout=per_try, max_retries=tries)
    except Exception as exc:
        log.warning("model client could not be built: %s", exc)
        return None
    extra = None
    if state["backend"] == "ollama":
        extra = {"options": {"num_ctx": RAG_NUM_CTX, "temperature": 0.2}}
    elif state["backend"] == "nvidia":
        # Short answers do not need a reasoning trace; skipping it is most of the latency.
        extra = {"chat_template_kwargs": {"enable_thinking": False}}
    return client, state["model"], extra


def complete(system: str, user: str, *, timeout: float, max_tokens: int,
              temperature: float = 0.2, retries: int | None = None) -> "tuple[str, str] | None":
    """One non-streaming chat completion: ``(text, model)``, or ``None`` without a model."""
    model = model_client(timeout, retries)
    if model is None:
        return None
    client, name, extra = model
    request: dict[str, Any] = {
        "model": name,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if extra:
        request["extra_body"] = extra
    completion = client.chat.completions.create(**request)
    return (completion.choices[0].message.content or "").strip(), name


#: One research-agent turn. Shorter than RAG_TIMEOUT: a run makes many turns.
AGENT_TIMEOUT = env_settings.number("FINGRAPH_AGENT_TIMEOUT", 120.0)
#: The quicker model specialists use; empty means the main model.
AGENT_MODEL = env_settings.setting("FINGRAPH_AGENT_MODEL", "")


def chat(messages: list, tools: list, *, role: str) -> "tuple[str, list[tuple[str, str, str]]]":
    """One research-agent turn: ``(text, [(call id, tool name, JSON arguments)])``.

    *role* is ``"main"`` or a specialist's name. Raises the client's own error
    when the call fails, so the caller can explain it.
    """
    built = model_client(AGENT_TIMEOUT)
    if built is None:
        raise RuntimeError("no model is configured")
    client, name, extra = built
    request: dict[str, Any] = {
        "model": name if role == "main" or not AGENT_MODEL else AGENT_MODEL,
        "messages": messages, "temperature": 0.2, "max_tokens": 1500, "stream": False,
    }
    if tools:
        request["tools"] = tools
    if extra:
        request["extra_body"] = extra
    started = time.perf_counter()
    message = client.chat.completions.create(**request).choices[0].message
    log.info("agent turn %s on %s took %.1fs (%d tool call(s))", role, request["model"],
             time.perf_counter() - started, len(message.tool_calls or []))
    return message.content or "", [
        (c.id, c.function.name, c.function.arguments) for c in message.tool_calls or []]


#: How questions are answered. ``resolver`` (default): no model at all -- the
#: fact resolver computes figures, and anything else is answered by quoting the
#: most relevant retrieved evidence (``extractive_answer``), so every answer
#: takes graph time (~0.1-0.5s) rather than a hosted model's (tens of seconds,
#: or never when the endpoint stalls). ``hybrid``: the resolver answers what it
#: can prove and the model writes the rest. ``llm``: the model answers
#: everything. ``agents``: like ``hybrid``, but a research team gathers the
#: evidence the model writes from (ADR-0013). See docs/adr/0004-graph-only-default.md.
_ANSWER_MODES = ("agents", "hybrid", "llm", "resolver")
_DEFAULT_ANSWER_MODE = "resolver"


def answer_mode() -> str:
    mode = (env_settings.setting("RAG_ANSWER_MODE", _DEFAULT_ANSWER_MODE) or _DEFAULT_ANSWER_MODE).strip().lower()
    return mode if mode in _ANSWER_MODES else _DEFAULT_ANSWER_MODE


def model_allowed() -> bool:
    """Whether any model call may be made: never in graph-only mode."""
    return answer_mode() != "resolver"
