// GENERATED from ui/src/studio/api.ts - edit the .ts, then run `npm run build` in ui/.
async function get(path, opts = {}) {
  return unwrap(path, { method: "GET", credentials: "include", ...opts });
}
async function post(path, body) {
  return unwrap(path, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {})
  });
}
async function unwrap(path, init) {
  let response;
  try {
    response = await fetch(path, { cache: "no-store", credentials: "include", ...init });
  } catch (cause) {
    if (cause?.name === "AbortError") throw cause;
    throw new Error(await describeTransportFailure(path));
  }
  let body = null;
  try {
    body = await response.json();
  } catch {
  }
  if (!response.ok) throw new Error(body?.error || `HTTP ${response.status}`);
  return body;
}
async function describeTransportFailure(path) {
  const where = location.origin;
  let alive = false;
  try {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 3e3);
    const probe = await fetch("/api/stats", { signal: ctl.signal, cache: "no-store", credentials: "include" });
    clearTimeout(timer);
    alive = probe.ok;
  } catch {
    alive = false;
  }
  if (!alive) {
    return `Cannot reach the server at ${where}: ${path} got no response. It is not running, or it stopped partway. If you started it in a terminal, check that terminal for a traceback and restart it with python -m sandbox_engine.ui_next`;
  }
  return `${where} is running, but the connection dropped during ${path} without a response, which means the request failed inside the server. The traceback was printed to the terminal running it.`;
}
const fetchStats = () => get("/api/stats");
const fetchCompanies = () => get("/api/companies");
const fetchRagState = () => get("/api/rag");
const fetchRelated = (ticker) => get(`/api/related?ticker=${encodeURIComponent(ticker)}`);
const fetchReports = (ticker) => get(`/api/reports${ticker ? `?ticker=${encodeURIComponent(ticker)}` : ""}`);
const fetchReport = (id, ticker) => get(`/api/reports/${encodeURIComponent(id)}${ticker ? `?ticker=${encodeURIComponent(ticker)}` : ""}`);
const fetchFinancialSummary = (ticker) => get(`/api/financial-summary?ticker=${encodeURIComponent(ticker)}`);
const fetchRoute = (question, opts = {}) => get(`/api/route?q=${encodeURIComponent(question)}`, opts);
function fetchEntities(query = "", limit = 500) {
  const params = new URLSearchParams({ limit: String(limit) });
  if (query) params.set("q", query);
  return get(`/api/entities?${params}`);
}
function fetchGraph({ seed = "", hops = 2, limit = 250 } = {}) {
  const params = new URLSearchParams({ hops: String(hops), limit: String(limit) });
  if (seed) params.set("seed", seed);
  return get(`/api/graph?${params}`);
}
function toRagState(s) {
  if (!s || "rag_backend" in s) return s;
  return {
    rag_backend: s.backend,
    rag_model: s.model,
    rag_reason: s.reason,
    rag_needs_input: s.backend === "none",
    rag_key_source: s.key_source,
    rag_stored_key_rejected: s.stored_key_rejected,
    rag_ollama_reachable: s.ollama_reachable,
    rag_ollama_models: s.ollama_models,
    rag_forced: s.forced
  };
}
const saveRagState = (body) => post("/api/rag", body).then(toRagState);
const askJson = (question) => post("/api/ask", { question });
async function askStream(question, onEvent, opts = {}) {
  const response = await fetch("/api/ask?stream=true", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ question, stream: true }),
    signal: opts.signal
  });
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const body = await response.json();
      if (body?.error) detail = body.error;
    } catch {
    }
    throw new Error(detail);
  }
  if (!response.body) throw new Error("this browser cannot read a streaming response");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (; ; ) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let split;
    while ((split = buffer.indexOf("\n\n")) !== -1) {
      const frame = buffer.slice(0, split);
      buffer = buffer.slice(split + 2);
      const parsed = parseFrame(frame);
      if (parsed) onEvent(parsed);
    }
  }
  const tail = parseFrame(buffer);
  if (tail) onEvent(tail);
}
function parseFrame(frame) {
  let type = "message";
  const dataLines = [];
  for (const line of frame.split("\n")) {
    if (line.startsWith("event:")) type = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).replace(/^ /, ""));
  }
  if (!dataLines.length) return null;
  try {
    return { type, data: JSON.parse(dataLines.join("\n")) };
  } catch {
    return null;
  }
}
export {
  askJson,
  askStream,
  fetchCompanies,
  fetchEntities,
  fetchFinancialSummary,
  fetchGraph,
  fetchRagState,
  fetchRelated,
  fetchReport,
  fetchReports,
  fetchRoute,
  fetchStats,
  get,
  post,
  saveRagState,
  toRagState
};
