/* Application wiring: the only module that knows the page.
 *
 * Everything below is glue between five collaborators that each own one thing —
 * `api.js` talks to the server, `graph.js` draws the canvas, `answer.js`
 * renders an answer, `reports.js` owns the drawer, `store.js` holds the state —
 * and this file decides what happens when the reader does something.
 */

import {
  askStream, fetchCompanies, fetchEntities, fetchGraph,
  fetchRoute, fetchStats, saveRagState,
  toRagState,
} from "./api.js";
import { ChatView } from "./chat.js";
import { pickSampleQuestions } from "./samples.js";
import { reaskDelay } from "./reask.js";
import { ChatHistory } from "./history.js";
import { rememberKey } from "./keygate.js";
import { GraphView } from "./graph.js";
import { ProofPanel } from "./proof.js";
import { ReportsPanel } from "./reports.js";
import { RunDetailsPanel } from "./runDetails.js";
import { ThinkingView } from "./thinking.js";

import { set, setCollection, state, subscribe } from "./store.js";
import {
  $, announce, clear, debounce, el, fmtNumber, loadPref, prettyType,
  savePref, toast, typeColor, stampLogos, comboKeys } from "./util.js";

/* ── Thinking panel: live pipeline steps above each answer ────────────────── */
/* Imported from ./thinking.js; it keeps the old ExecutionCard interface. */

const processOk = true;
const processNote = "";
const currentTrace = null;
const currentRoute = "KNOWN";
const currentTicker = null;

/* The server sends its own plan before any work starts, and the strip uses
 * that. These are the fallbacks for the window between asking and the plan
 * landing, and for a probe that never came back: a known entity is already in
 * the graph, so it skips the cold start's fetch, extract and stitch. */
const PROCESS_PLANS = {
  KNOWN: ["routing", "traversal", "synthesis"],
  COLD_START: ["routing", "fetching", "extraction", "stitching", "traversal", "synthesis"],
};

const processPlan = (route) => PROCESS_PLANS[route] || PROCESS_PLANS.KNOWN;

/* How long the route probe may take before it is given up on. It resolves in
 * about ten milliseconds -- one local graph query, no model call -- so this is
 * generous by two orders of magnitude. It exists because the probe runs while
 * the page is already flagged as busy: an unbounded probe would leave the flag
 * set with no request behind it, and the next question would be refused as
 * "already running" when nothing was. */
const ROUTE_PROBE_MS = 1000;

const WIDE = "(min-width: 1180px)";
const PANELS = ["history", "qa", "graph-panel"];
const PANEL_NAMES = { history: "chat history", qa: "chat", "graph-panel": "graph" };

class App {
  abort: any;
  answer: any;
  currentRoute: any;
  currentTicker: any;
  currentTrace: any;
  entityTerm: any;
  executionCard: any;
  failedQuestion: any;
  finished: any;
  graph: any;
  proof: any;
  graphStatus: any;
  heldFollowups: any;
  history: any;
  palette: any;
  phaseMessage: any;
  processNote: any;
  processOk: any;
  reaskAttempt: any;
  reaskTimer: any;
  reports: any;
  reveal: any;
  runDetails: any;
  timer: any;
  timerStarted: any;
  constructor() {
    this.graph = new GraphView($("graph-canvas"), {
      onSelect: (node) => {
        set({ selected: node?.id || null });
        this.#renderEntities();
      },
      tooltip: $("graph-tooltip"),
      tooltipHost: $("graph-panel"),
      inspector: $("graph-inspector"),
      sidePanel: $("graph-side-panel"),
      onStatus: (status) => this.#renderGraphStatus(status),
      onExpand: (id) => fetchGraph({ seed: id, hops: 1, limit: Number(state.graphLimit) }),
    });
    // On a phone the graph is its own view, so the panel switches to it and back.
    const narrow = () => window.matchMedia("(max-width: 859px)").matches;
    this.proof = new ProofPanel($("graph-panel"), {
      onOpen: () => { if (narrow()) this.setView("graph"); },
      onClose: () => { if (narrow()) this.setView("ask"); },
    });
    this.answer = new ChatView($("chat-scroll"), {
      onProof: this.proof,
      onCite: (id) => this.focusCitation(id),
      onPick: (question) => {
        // Never overwrite a draft for a question that would be refused anyway.
        if (state.busy) { toast("wait for the current answer, then ask again", "bad"); return; }
        $("qa-input").value = question;
        this.ask();
      },
    });
    this.history = new ChatHistory($("history-list"), {
      onOpen: (chat) => this.#openChat(chat),
      onDelete: () => this.#resetChat(),
      // Opening a chat stops a running question, so leave one alone.
      onRestore: (chat) => { if (!state.busy) this.history.open(chat.id); },
      onNewChat: () => this.#resetChat(),
      onReveal: () => this.#setHistoryCollapsed(false),
    });
    this.history.attachChatBar($("chat-bar"));
    this.reports = new ReportsPanel();
    this.runDetails = new RunDetailsPanel();
    this.executionCard = null; // the current turn's thinking panel (created per ask)
    this.abort = null;
    this.timer = null;
    this.entityTerm = "";
  }

  /* ── boot ────────────────────────────────────────────────────────────── */

  async start() {
    stampLogos();
    this.#restorePreferences();
    this.#wireChrome();
    this.#wirePanelOrder();
    this.#wireSplitters();
    this.#wireStore();
    this.answer.empty();
    this.#renderSamples(this.sampleQuestions([]));

    set({ graphLoading: true }); // until the first fetch settles, "empty" would be a lie
    this.#renderGraphState();

    // Three independent reads, run together. The graph is the slow one, so it
    // is not awaited behind the two that are instant: the page fills in as each
    // answer arrives instead of appearing all at once when the slowest lands.
    const [stats, companies] = await Promise.allSettled([fetchStats(), fetchCompanies()]);
    if (stats.status === "fulfilled") this.#applyStats(stats.value);
    else this.#statsFailed(stats.reason);
    if (companies.status === "fulfilled") {
      set({ companies: companies.value.companies || [] });
      this.#renderIssuers();
      this.#renderSamples(this.sampleQuestions(companies.value.companies || []));
    }

    /* The search box is collapsed on load, so there is nothing to fill. The
     * canvas is the thing a reader looks at first and it is fetched on its own
     * rather than behind a list nobody has asked for yet. */
    await this.showWholeGraph();

    /* ?q=... re-runs a question on load, so a link to a question is a link to
     * the answer. The question is stored in the URL rather than the answer:
     * an answer is only as good as the graph it was graded against, and that
     * changes when the next filing lands. Re-running says what the evidence
     * supports today rather than what it supported when the link was made. */
    const shared = new URLSearchParams(location.search).get("q");
    if (shared) {
      $("qa-input").value = shared;
      await this.ask();
    }
  }

  /* ── header, stats, model chip ───────────────────────────────────────── */

  /** The header leads with three counts. Two come from /api/stats; the issuer
   *  count is a count of distinct tickers, which only /api/companies knows. The
   *  two requests finish independently, so both call this rather than the
   *  second one depending on the order they land in. */
  #renderIssuers() {
    const count = state.companies?.length || state.stats?.companies || 0;
    const el = $("stat-issuers");
    if (el) el.textContent = count ? fmtNumber(count) : "n/a";
  }

  #applyStats(stats) {
    set({ stats, rag: stats });
    this.#renderIssuers();
    const nodes = $("stat-nodes");
    if (nodes) nodes.textContent = fmtNumber(stats.nodes ?? 0);
    const edges = $("stat-edges");
    if (edges) edges.textContent = fmtNumber(stats.edges ?? 0);
    const chip = $("schema-chip");
    if (stats.schema) {
      chip.hidden = false;
      chip.textContent = stats.schema;
      chip.title = `Graph schema: ${stats.schema}`;
    }
    this.#renderLegend();
    this.applyRagState(stats);
  }

  #statsFailed(error) {
    const nodes = $("stat-nodes");
    if (nodes) nodes.textContent = "n/a";
    const edges = $("stat-edges");
    if (edges) edges.textContent = "n/a";
    toast(`could not read the graph stats: ${error.message}`, "bad");
  }

  /* Hiding a type is a legend action: the legend is already a list of the types
   * in the graph with their counts, so clicking one toggles it. There used to be
   * a second row of facet pills in the explorer doing the same job, and the two
   * could disagree with each other. */
  toggleType(key) {
    const hidden = new Set(state.hiddenTypes);
    if (hidden.has(key)) hidden.delete(key);
    else hidden.add(key);
    setCollection("hiddenTypes", hidden);
    this.graph.setHiddenTypes(hidden);
    this.#syncTypeControls();
  }

  #syncTypeControls() {
    for (const row of $("legend").querySelectorAll(".legend-row")) {
      row.setAttribute("aria-pressed", state.hiddenTypes.has(row.dataset.type) ? "false" : "true");
    }
  }

  applyRagState(state_) {
    const backend = state_?.rag_backend || "";
    const model = state_?.rag_model || "";
    const where = { nvidia: "NVIDIA NIM", ollama: "local Ollama" }[backend];
    const label = where ? `${model} · ${where}` : "no model available";

    const chip = $("model-chip-inline");
    chip.textContent = where ? `${shortModel(model)} · ${where}` : "no model · filings only";
    chip.className = where ? "" : "is-bad";
    chip.title = state_?.rag_reason || "";

    set({ rag: state_ });

    /* The key panel appears only when there is a decision to make: nothing to
     * phrase answers with, or a key that was refused. A reader with a working
     * key never sees it. */
    const blocked = backend === "none" || state_?.rag_stored_key_rejected;
    /* Asking stays on without a model. Exact figures (the fact resolver), any
     * listed company's own description (quoted from its filing), concepts and
     * the company list need no model; a question that does need one says so.
     * Disabling the button here used to turn the whole studio off the moment
     * a stored key was refused. */
    $("ask-btn").disabled = false;
    $("qa-input").placeholder = blocked
      ? "No model key: figures, company profiles and concepts still work"
      : "Ask about filings…";
    $("keypanel").hidden = !blocked;
    if (!blocked) return;

    const bits = [];
    if (state_.rag_reason) bits.push(state_.rag_reason);
    if (state_.rag_stored_key_rejected) bits.push("Paste a different key below, or start the local model.");
    else bits.push("Get a key at https://build.nvidia.com and paste it below.");
    if (!state_.rag_ollama_reachable) bits.push("Or run `ollama serve` then `ollama pull llama3.2` and press “use local model”.");
    else bits.push((state_.rag_ollama_models || []).length
      ? `The local server is up with ${state_.rag_ollama_models.join(", ")}.`
      : "The local server is up but has no models pulled yet.");

    $("key-note").textContent = bits.join(" ");
    $("use-local").hidden = !state_.rag_ollama_reachable;
    $("key-forget").hidden = state_.rag_key_source !== "browser";
  }

  async #postRag(body) {
    try {
      this.applyRagState(await saveRagState(body));
      return true;
    } catch (error) {
      $("key-note").textContent = error.message;
      return false;
    }
  }

  /* ── entity search ────────────────────────────────────────────────────────
   *
   * The search is a box floating over the graph, so this is the only place an
   * entity is ever named, and choosing one answers the question the box was
   * asking: that entity's neighbourhood, centred in the canvas. The matches are
   * a transient dropdown, not a panel, so nothing stays over the graph once the
   * reader has what they came for. */

  async loadEntities() {
    const term = this.entityTerm || "";
    try {
      /* An empty term would fetch the whole entity table to fill a dropdown
       * nobody is reading, so the box asks for matches rather than for
       * everything. */
      const data = await fetchEntities(term, 60);
      set({ entities: data.entities || [] });
      this.#renderEntities();
    } catch (error) {
      toast(`entity search failed: ${error.message}`, "bad");
    }
  }

  openSearch() {
    this.proof.close({ restore: false });
    this.graph?.openSidePanel?.();
    const results = $("entity-results");
    if (results) results.hidden = false;
    $("entity-search")?.setAttribute("aria-expanded", "true");
    $("side-panel-search")?.classList.add("is-expanded");
    this.#renderEntities();
  }

  closeSearch({ keepTerm = true } = {}) {
    const results = $("entity-results");
    if (results) results.hidden = true;
    $("entity-search")?.setAttribute("aria-expanded", "false");
    $("side-panel-search")?.classList.remove("is-expanded");
    if (!keepTerm) this.#clearFilter();
  }

  #renderEntities() {
    const host = clear($("entity-list"));
    $("entity-search")?.removeAttribute("aria-activedescendant");
    const term = (this.entityTerm || "").toLowerCase();
    /* The server already filtered on `term`; this is a second, local pass so
     * the highlighting and the count reflect what is actually on screen, and so
     * a stale response cannot leave a row that does not match the box. */
    const rows = state.entities.filter((entity) => {
      if (!term) return true;
      return [entity.name, entity.entity_type, entity.description]
        .some((value) => String(value ?? "").toLowerCase().includes(term));
    });

    $("entity-count").textContent = term
      ? `${fmtNumber(rows.length)} ${rows.length === 1 ? "match" : "matches"}`
      : `Type to search ${fmtNumber(state.stats?.nodes ?? 0)} entities`;

    if (!rows.length) {
      host.append(el("li", {}, el("div", { class: "empty", text: term
        ? "No matching entities. Try a different term"
        : `Type to search ${fmtNumber(state.stats?.nodes ?? 0)} entities (companies, filings, segments, metrics, events)` })));
      return;
    }

    const fragment = document.createDocumentFragment();
    for (const entity of rows) {
      const type = entity.entity_type || "";
      const isSelected = state.selected === entity.id;
      const labelHint = entity.label_hint ? ` · ${entity.label_hint}` : "";
      const item = el("li", { role: "presentation" }, el("button", {
        id: `entity-option-${entity.id}`,
        class: "entity",
        type: "button",
        role: "option",
        tabindex: -1,
        "aria-selected": isSelected ? "true" : "false",
        "aria-current": isSelected ? "true" : "false",
        title: entity.description || entity.name,
        onclick: () => this.#chooseEntity(entity.id),
      }, [
        el("span", { class: "entity__dot", style: `background:${typeColor(type)}` }),
        el("span", { class: "entity__name", html: highlightTerm(entity.name, term) }),
        el("span", { class: "entity__type", text: prettyType(type) + labelHint }),
      ]));
      fragment.append(item);
    }
    host.append(fragment);
  }

  /* ── graph ───────────────────────────────────────────────────────────── */

  async showWholeGraph() {
    set({ graphLoading: true });
    try {
      const payload = await fetchGraph({ hops: state.hops, limit: Number(state.graphLimit) });
      set({ graph: payload, selected: null });
      this.graph.setData(payload, { fresh: true });
      this.#showCitationBadge();
    } catch (error) {
      toast(`graph query failed: ${error.message}`, "bad");
    } finally {
      set({ graphLoading: false });
    }
  }

  async focusEntity(id) {
    this.proof.close({ restore: false });
    set({ selected: id });
    this.#renderEntities();
    if (window.matchMedia("(max-width: 859px)").matches) this.setView("graph");
    try {
      const payload = await fetchGraph({ seed: id, hops: state.hops, limit: Number(state.graphLimit) });
      set({ graph: payload });
      this.graph.setData(payload, { fresh: true });
      this.#showCitationBadge();
    } catch (error) {
      toast(`graph query failed: ${error.message}`, "bad");
    }
  }

  /** An entity was picked from the search box. The dropdown has done its job,
   *  so it goes away and the graph centres on it without refetching if already present. */
  #chooseEntity(id) {
    this.closeSearch();
    if (!this.graph.focus(id)) {
      this.focusEntity(id);
    } else {
      set({ selected: id });
      this.#renderEntities();
    }
  }

  /** Follow a citation. The node is usually already on screen, so this centres
   *  on it rather than refetching — and says so if it is not. */
  focusCitation(id) {
    this.proof.close({ restore: false });
    if (this.graph.focus(id)) {
      set({ selected: id });
      this.#renderEntities();
      // Below the two-column breakpoint the graph is its own view, so focusing a
      // citation has to move the reader there or it happens off-screen.
      if (window.matchMedia("(max-width: 859px)").matches) this.setView("graph");
      return;
    }
    toast("that entity is not in the current view, loading its neighbourhood", "");
    this.focusEntity(id);
  }

  #renderGraphState() {
    this.graph.emitStatus();
  }

  /* The chip under the canvas, the loading / empty overlay and the toolbar's
   * "Connected" toggle all read one status object from the graph view, so the
   * three can never disagree about what is on screen. */
  #renderGraphStatus(status) {
    this.graphStatus = status;
    const parts = [
      status.filtered
        ? `${fmtNumber(status.nodes)} of ${fmtNumber(status.totalNodes)} nodes`
        : `${fmtNumber(status.nodes)} nodes`,
      `${fmtNumber(status.links)} relationships`,
    ];
    if (status.totalNodes) parts.push(status.company);
    if (status.period) parts.push(status.period);
    const chip = $("graph-count");
    chip.textContent = parts.join(" · ");
    chip.title = status.selectedName ? `Selected: ${status.selectedName}` : "";
    $("g-connected")?.setAttribute("aria-pressed", status.connectedOnly ? "true" : "false");
    this.#renderGraphOverlay();
  }

  #renderGraphOverlay() {
    const host = $("graph-state");
    if (!host) return;
    const status = this.graphStatus;
    const loading = state.graphLoading || !status;
    const total = status?.totalNodes ?? 0;
    const empty = !loading && (total === 0 || status.nodes === 0);
    host.hidden = !(loading || empty);
    host.classList.toggle("is-loading", loading);
    if (loading) {
      host.innerHTML = `<div class="graph-state__spinner" aria-hidden="true"></div><p class="graph-state__title">Loading graph…</p>`;
    } else if (empty) {
      host.innerHTML = total === 0
        ? `<p class="graph-state__title">No graph data yet</p><p class="graph-state__hint">Ask a question about a company, or search for one, and the filings and figures behind it appear here.</p>`
        : `<p class="graph-state__title">Nothing matches these filters</p><p class="graph-state__hint">Every node is hidden by the current filters.</p><button class="btn btn--ghost btn--sm" id="graph-state-reset" type="button">Reset filters</button>`;
      $("graph-state-reset")?.addEventListener("click", () => this.graph.reset());
    }
  }

  #wireStore() {
    subscribe((_, keys) => {
      if (keys.includes("graph")) this.#renderGraphState();
      if (keys.includes("graphLoading")) this.#renderGraphOverlay();
    });
  }

  #renderLegend() {
    const host = clear($("legend"));
    const types = state.stats?.entity_types || [];
    for (const [type] of types) {
      const key = String(type).toLowerCase();
      host.append(el("button", {
        class: "legend-row",
        type: "button",
        style: `color:${typeColor(type)}`,
        dataset: { type: key },
        "aria-pressed": state.hiddenTypes.has(key) ? "false" : "true",
        title: `Show or hide ${prettyType(type)}`,
        onclick: () => this.toggleType(key),
      }, [
        el("span", { class: "legend-row__dot" }),
        el("span", { text: prettyType(type) }),
        el("span", { class: "legend-row__n", text: fmtNumber(state.stats.table_counts?.[type] ?? "") }),
      ]));
    }
    host.append(el("div", { class: "legend-sep", text: "Relationships" }));
    for (const [cls, label] of [["solid", "Company → filing (submitted)"], ["dotted", "Filing → figure (reports)"]]) {
      host.append(el("div", { class: "legend-edge" }, [
        el("span", { class: `legend-edge__line is-${cls}` }),
        el("span", { text: label }),
      ]));
    }
    host.append(el("div", { class: "legend-note", text: "Larger dots have more connections. After a question, the moving glow shows the route to the answer." }));
  }

  /* ── asking ──────────────────────────────────────────────────────────── */

/**
   * Two transports, chosen from the route rather than guessed at.
   *
   * `COLD_START` fetches a filing from EDGAR and synthesises it through a
   * generator, so the server really does emit tokens as it goes and SSE is worth
   * reading. `KNOWN` is one blocking call to a model that returns the whole
   * answer at once — the old page's SSE handler "streams" it by splitting the
   * finished string into words, which looks like progress and costs a second
   * full request to recover the grading the stream never carried. So the known
   * route goes down the plain JSON path: one request, complete payload.
   */
  async ask(options: any = {}) {
    /* `reask` is set only by #scheduleReask: the same question, asked again by
     * the page after EDGAR missed its budget and the filing was warmed. */
    const again = options?.reask || null;
    const question = again ? again.question : $("qa-input").value.trim();
    if (!question) {
      toast("type a question first", "bad");
      $("qa-input").focus();
      return;
    }
    if (state.busy) {
      if (!again) toast("a question is already running", "bad");
      return;
    }
    this.proof.close({ restore: false });
    clearTimeout(this.reaskTimer);
    this.reaskAttempt = again ? again.attempt : 0;
    if (!again) {
      $("qa-input").value = "";
      this.#autosize();
    }

    let route = "KNOWN";
    let ticker = null;

    /* The try starts here, one line after `busy` is set, and that placement is
     * the whole fix. The setup between those two lines used to sit outside the
     * try, so a throw or a hang in any of it -- a missing element, a route
     * probe that never came back -- left `busy` true for good. The page then
     * refused every later question with "a question is already running" while
     * nothing was on the wire: the Ask button disabled, the label stuck on
     * "Asking.", the elapsed timer still climbing, the spinner still turning.
     * The one `finally` below is now the only way out, and it runs on every
     * ending -- answered, refused, errored, cancelled, or blown up in setup. */
    this.failedQuestion = null;
    this.finished = false;
    this.heldFollowups = null;
    set({ busy: true, question, streaming: "" });
    announce("Searching the filings");
    try {
      savePref("lastQuestion", question);
      this.#setAskLabel(true);
      this.#startTimer();

      /* Bounded, because this probe is what the flag waits on. It is one local
       * graph query, measured at ~10 ms, so a second of silence is a fault
       * rather than slowness -- and an unbounded one leaves the page claiming a
       * question is running with no request behind it. */
      const probeCtl = new AbortController();
      const probeTimer = setTimeout(() => probeCtl.abort(), ROUTE_PROBE_MS);
      try {
        const probe = await fetchRoute(question, { signal: probeCtl.signal });
        route = probe.route || "KNOWN";
        ticker = probe.ticker;
      } catch {
        // A failed or slow probe is not a failed question: fall through to the
        // route that always works rather than refusing to answer.
      } finally {
        clearTimeout(probeTimer);
      }

      // Store route and ticker for SSE handler
      this.currentRoute = route;
      this.currentTicker = ticker;

      this.answer.pending(question);

      /* The working line lives in the chat, under the answer it is writing. */
      this.executionCard = new ThinkingView(this.answer.workingSlot());
      this.executionCard.show(question, route, ticker, () => {
        // Card auto-hides, answer UI is already rendered
      });
      
      /* Both routes stream now. The known path used to post to /api/ask and wait
       * on a silent socket, which is the wait people described as a hang -- the
       * retrieval is quick and then the model says nothing for a minute. Its
       * stream carries the same stages as the cold start's, so one timeline in
       * the client serves both and neither route is the one that goes blank. */
      await this.#askStreaming(question);
    } catch (error) {
      // Handle authentication error - redirect to auth page
      if (error.message && error.message.includes("401")) {
        const returnUrl = encodeURIComponent(location.pathname + location.search);
        location.assign(`/auth?return=${returnUrl}`);
        return;
      }
      if (error.name === "AbortError") {
        if (this.reveal) this.reveal.cancelled = true;
        this.answer.error("cancelled");
        this.executionCard?.handleError();
        this.executionCard?.hide();
      } else {
        this.answer.error(`Query failed: ${error.message}`);
        this.#recordFailure(`Query failed: ${error.message}`);
        toast(`query failed: ${error.message}`, "bad");
        announce("Query failed");
        this.executionCard?.handleError();
        this.executionCard?.hide();
      }
    } finally {
      // Cleared here as well as by the request finishing, so a superseded or
      // abandoned controller cannot abort whatever runs next.
      this.abort = null;
      this.#stopTimer();
      set({ busy: false });
      this.processOk = true;
      this.processNote = "";
      this.#setAskLabel(false);
      $("ask-btn").disabled = false;
    }

    /* Said only when a filing really did answer: after a retry or a "no filing"
     * GAP nothing was fetched just now, and claiming so contradicts the answer. */
    const answered = !["retry", "not_found"].includes(state.answer?.status);
    if (route === "COLD_START" && ticker && answered) {
      toast(`nothing stored for ${ticker}: answered from a filing fetched just now, and a full ingest is queued in the background`, "");
    }
  }

  async #askStreaming(question) {
    this.abort = new AbortController();
    const reveal = this.#newReveal();
    await askStream(question, (event) => this.#onStreamEvent(event), { signal: this.abort.signal });
    reveal.ended = true;
    // The stream can end before the answer has finished appearing on screen;
    // the request is not over until it has (and the final render has run).
    await reveal.settled;
    this.abort = null;
  }

  /* ── paced answer stream ─────────────────────────────────────────────────
   * Tokens are buffered and put on screen a few words per frame, starting only
   * once the thinking panel has played and folded -- so the reply appears after
   * the reasoning, the way chat assistants show it. A burst of tokens is
   * released faster, so a long answer never takes long to appear. */

  #newReveal() {
    if (this.reveal) this.reveal.cancelled = true;
    this.reveal = { buffer: "", started: false, ended: false, cancelled: false,
      idle: Promise.resolve(), settled: Promise.resolve() };
    return this.reveal;
  }

  #queueToken(token) {
    const r = this.reveal || this.#newReveal();
    r.buffer += token;
    if (r.started) return;
    r.started = true;
    const gate = this.executionCard?.handleTokenEvent?.() || Promise.resolve();
    // A comparison is shown as its table once the answer is complete.
    r.idle = r.tabled ? Promise.resolve(gate) : Promise.resolve(gate).then(() => this.#pump(r));
  }

  #pump(r) {
    return new Promise<void>((resolve) => {
      const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      let next = 0;
      const frame = (now = 0) => {
        if (r.cancelled || r !== this.reveal) return resolve();
        if (r.buffer && now < next) { /* the next word is not due yet */ }
        else if (r.buffer) {
          next = now + 35;
          const words = r.buffer.split(/(?<=\s)/);
          const take = still ? words.length : Math.max(1, Math.ceil(words.length / 60));
          const chunk = words.slice(0, take).join("");
          r.buffer = r.buffer.slice(chunk.length);
          set({ streaming: state.streaming + chunk });
          this.answer.appendStream(state.streaming);
        } else if (r.ended) {
          return resolve();
        }
        requestAnimationFrame(frame);
      };
      requestAnimationFrame(frame);
    });
  }

  #onStreamEvent(event) {
    const { type, data } = event;

    if (type === "status") {
      if (data.step === "start") {
        // The plan arrives before any work does, so the execution card
        // already has the right shape from show(). Nothing to do here.
        return;
      }
      if (data.step === "ambiguous") {
        // processOk handled elsewhere
        return;
      }
      
      if (data.message) this.#setTimerLabel(data.message);
      
      // Forward to Execution Card for live step tracking
      this.executionCard?.handleStatusEvent(data);
      return;
    }
    if (type === "followups") {
      // Sent after `done`, so the answer never waits on them. They may arrive
      // before the paced reveal has rendered that answer; then they are held.
      this.#applyFollowups(data.followups || []);
      return;
    }
    if (type === "detail") {
      // What a stage found (what routing matched, what the graph returned,
      // which model is writing): lines under that step in the transcript.
      this.executionCard?.handleDetail?.(data);
      return;
    }
    if (type === "reasoning") {
      // The model's thinking, sent before its answer: it types into the panel.
      this.executionCard?.handleReasoning?.(data.text, data.model);
      return;
    }
    if (type === "comparison") {
      (this.reveal || this.#newReveal()).tabled = true;
      return;
    }

    if (type === "token") {
      this.#queueToken(data.token ?? "");
      return;
    }
    if (type === "error") {
      if (this.reveal) this.reveal.cancelled = true;
      this.answer.error(data.error || "the server reported an error");
      this.#recordFailure(data.error || "the server reported an error");
      this.executionCard?.handleError();
      this.executionCard?.hide();
      return;
    }
    if (type !== "done") return;

    // Render the final answer only after the paced stream has caught up.
    const r = this.reveal || this.#newReveal();
    r.ended = true;
    r.settled = r.idle.then(() => {
      if (r.cancelled) return;
      this.#onDone(data);
    });
  }

  #onDone(data) {
    if (data.status === "error") {
      this.answer.error(data.error || "the server reported an error");
      this.#recordFailure(data.error || "the server reported an error");
      this.executionCard?.handleError();
      this.executionCard?.hide();
      return;
    }
    if (data.degraded) {
      // processNote handled elsewhere
    }
    /* The COLD_START stream carries the synthesis, the provenance ledger and the
     * graph, but no grading — that path has nothing to grade, because the
     * synthesis never went through the grader. */
    
    this.#scheduleReask(data);
    this.#finish({
      ...data,
      // Read from the store, not from a local: this handler is called by the SSE
      // reader, not by `ask()`, so nothing named `question` is in scope here and
      // naming it threw a ReferenceError on every completed run -- the answer
      // was already rendered by then, so the page showed the text and then
      // reported "Query failed: question is not defined". `ask()` puts it in
      // the store before the first byte is written, so it is always set by the
      // time a `done` frame can arrive.
      question: state.question,
      text: data.answer || state.streaming,
      answer: data.answer || state.streaming,
      route: data.route || "COLD_START",
    });
  }

  /* A cold start whose filing missed the Tier-1 budget is answered "retry" while
   * the server warms its cache. Ask again by ourselves, a bounded number of
   * times, but never over the reader: not while a question is running, not once
   * they have typed something, and not once the chat has moved on. */
  #scheduleReask(result: any) {
    clearTimeout(this.reaskTimer);
    const attempt = this.reaskAttempt || 0;
    const delay = reaskDelay(result, attempt);
    if (delay === null) return;
    const question = state.question;
    const who = result.ticker ? `${result.ticker}'s filing is` : "The filing is";
    toast(`${who} being fetched. Asking again automatically in a few seconds.`, "");
    announce(`${who} being fetched. Asking again automatically.`);
    this.reaskTimer = setTimeout(() => {
      if (state.busy || $("qa-input").value.trim() || state.question !== question) return;
      this.ask({ reask: { question, attempt: attempt + 1 } });
    }, delay);
  }

  #applyFollowups(list) {
    if (!this.finished) { this.heldFollowups = list; return; }
    const result = state.answer;
    if (!result || !list.length) return;
    result.followups = list;
    this.answer.showFollowups(result);
    this.history.persist();
  }

  #finish(result) {
    set({ answer: result, streaming: "" });
    this.answer.render(result);
    this.history.record(result.question, result);
    this.finished = true;
    if (this.heldFollowups) {
      const held = this.heldFollowups;
      this.heldFollowups = null;
      this.#applyFollowups(held);
    }

    if (result.rag) this.applyRagState(result.rag);
    if (result.rag_backend) set({ rag: { ...(state.rag || {}), rag_backend: result.rag_backend } });

    const cited = (result.used_tags || []).map((tag) => result.tag_map?.[tag]).filter(Boolean);
    setCollection("cited", new Set(cited));
    this.graph.highlightAnswer(result);
    this.#showCitationBadge();

    // Build execution trace from result (for the RunDetailsPanel drawer)
    const trace = this.#buildExecutionTrace(result);
    this.currentTrace = trace;

    // Complete the Execution Card with backend metrics from done event
    this.executionCard?.handleDoneEvent(result);

    // Auto-hide the execution card when backend completes
    this.executionCard?.hide();

    announce(["answer", result.verdict?.toLowerCase() || result.route?.toLowerCase() || "returned",
      ...Object.entries(result.provenance_mix || {}).map(([key, value]) => `${key} ${value}`),
      ...(result.violations || [])].filter(Boolean).join(". "));
  }

  #buildExecutionTrace(result) {
    if (!result) return null;
    
    const now = Date.now();
    const startedAt = now - (result.latency_ms || 0);
    
    // Map server stages to our step keys
    const stageMap = {
      routing: 'routing',
      fetching: 'fetching',
      extracting: 'extraction',
      stitching: 'stitching',
      traversing: 'traversal',
      traversal: 'traversal',
      synthesis: 'synthesis'
    };
    
    const steps = [];
    const stageLatencies = result.stage_latencies_ms || {};
    
    // Determine route stages
    const isColdStart = result.route === 'COLD_START';
    // A direct answer never touches the graph, so it has no traversal step.
    const routeStages = isColdStart
      ? ['routing', 'fetching', 'extraction', 'stitching', 'traversal', 'synthesis']
      : result.route === 'GENERAL'
        ? ['routing', 'synthesis']
        : ['routing', 'traversal', 'synthesis'];
    
    for (const stage of routeStages) {
      const latency = stageLatencies[stage] || 0;
      const stepKey = stageMap[stage] || stage;
      const status = latency > 0 ? 'completed' : 'pending';
      
      steps.push({
        id: stepKey,
        name: this.#getStepLabel(stepKey),
        status,
        startedAt: latency > 0 ? startedAt : null,
        completedAt: latency > 0 ? startedAt + latency : null,
        durationMs: latency > 0 ? latency : null,
        message: this.#getStepMessage(stepKey),
        details: this.#getStepDetails(stepKey, result),
        children: this.#getStepChildren(stepKey, result)
      });
    }
    
    // Mark the last step as completed if we have an answer
    if (result.answer && steps.length > 0) {
      const lastStep = steps[steps.length - 1];
      if (lastStep.status === 'pending') {
        lastStep.status = 'completed';
        lastStep.startedAt = startedAt + (result.latency_ms || 0) - 100;
        lastStep.completedAt = now;
        lastStep.durationMs = 100;
      }
    }
    
    return {
      runId: `run-${startedAt}-${Math.random().toString(36).slice(2, 9)}`,
      question: result.question || state.question || '',
      ticker: result.ticker,
      company: result.ticker,
      status: result.status === 'error' ? 'failed' : 'success',
      startedAt,
      completedAt: now,
      durationMs: result.latency_ms,
      steps,
      answer: result.answer,
      provenance: result.provenance,
      stageLatencies,
      graphMetrics: result.graph_metrics,
      error: result.error
    };
  }

  #getStepLabel(stepKey) {
    const labels = {
      routing: 'Entity Resolution',
      fetching: 'Filing Acquisition',
      extraction: 'Fact Extraction',
      stitching: 'Graph Stitching',
      traversal: 'Graph Retrieval',
      synthesis: 'Answer Synthesis'
    };
    return labels[stepKey] || stepKey;
  }

  #getStepMessage(stepKey) {
    const messages = {
      routing: 'Matching the question to a known entity in the graph',
      fetching: 'Fetching the latest SEC filing from EDGAR',
      extraction: 'Extracting financial facts and relationships from the filing',
      stitching: 'Stitching extracted facts onto the knowledge graph',
      traversal: 'Traversing the graph to retrieve relevant context',
      synthesis: 'Composing the final answer from retrieved evidence'
    };
    return messages[stepKey] || '';
  }

  #getStepDetails(stepKey, result) {
    const details = {};
    const stageLatencies = result.stage_latencies_ms || {};
    const latency = stageLatencies[stepKey];
    if (latency) {
      details['Latency'] = `${latency}ms`;
    }
    return details;
  }

  #getStepChildren(stepKey, result) {
    const children = [];
    const stageLatencies = result.stage_latencies_ms || {};
    
    switch (stepKey) {
      case 'routing':
        if (result.ticker) {
          children.push({
            id: 'routing-company',
            name: 'Company Resolved',
            status: 'completed',
            startedAt: null,
            completedAt: null,
            durationMs: 0,
            message: `Identified ${result.ticker}`,
            details: { Ticker: result.ticker }
          });
        }
        break;
        
      case 'traversal':
        if (result.graph_metrics) {
          children.push({
            id: 'traversal-graph',
            name: '2-Hop Graph Traversal',
            status: 'completed',
            startedAt: null,
            completedAt: null,
            durationMs: stageLatencies?.traversal || 0,
            message: `Retrieved ${result.graph_metrics.nodesRetrieved} nodes, ${result.graph_metrics.edgesTraversed} edges`,
            details: { 
              'Max Hop Depth': result.graph_metrics.maxHopDepth,
              'Nodes Retrieved': result.graph_metrics.nodesRetrieved,
              'Edges Traversed': result.graph_metrics.edgesTraversed
            }
          });
        }
        break;
        
      case 'synthesis':
        if (result.provenance) {
          children.push({
            id: 'synthesis-context',
            name: 'Context Assembly',
            status: 'completed',
            startedAt: null,
            completedAt: null,
            durationMs: 0,
            message: `Assembled context from ${result.provenance.length} evidence sources`,
            details: { 
              'Evidence Sources': result.provenance.length,
              'Graph Facts': result.graph_metrics?.nodesRetrieved || 'n/a'
            }
          });
        }
        if (result.stage_latencies_ms?.synthesis) {
          children.push({
            id: 'synthesis-llm',
            name: 'LLM Answer Generation',
            status: 'completed',
            startedAt: null,
            completedAt: null,
            durationMs: result.stage_latencies_ms.synthesis,
            message: 'Generated answer with citations',
            details: { 
              'Model': 'Nemotron-3-Ultra',
              'Latency': `${result.stage_latencies_ms.synthesis}ms`,
              'Citations': result.provenance?.length || 0
            }
          });
        }
        break;
    }
    
    return children.length > 0 ? children : undefined;
  }

  /* A caption for the glow. It names how much of the graph the answer leaned
   * on, because the question a reader has while staring at a graph with five
   * nodes lit out of ninety is "is that all it used?" — and the graph is
   * answering it with light alone. The counts come from the graph view's own
   * state, so the badge cannot drift from what is actually lit. */
  #showCitationBadge() {
    const badge = $("graph-cited");
    if (!badge) return;
    const { nodes, edges } = this.graph.citationSpread;
    badge.hidden = nodes === 0;
    /* The way out of a citation focus belongs next to the thing it undoes, and
     * it is the only reason the dropdown needs a footer control at all. */
    $("clear-focus").hidden = nodes === 0;
    if (!nodes) return;
    badge.textContent = `${nodes} cited · ${edges} link${edges === 1 ? "" : "s"}`;
  }

  #startTimer() {
    this.timerStarted = Date.now();
    this.phaseMessage = "Composing";
    clearInterval(this.timer);
    this.timer = setInterval(() => this.#tickTimer(), 1000);
    this.#tickTimer();
  }

  #tickTimer() {}

  /** A status line from the server replaces the generic label, so the reader
   *  sees which stage is slow instead of guessing. The elapsed count survives:
   *  a stage change is not a restart. */
  #setTimerLabel(message) {
    const base = message || "Composing";
    this.phaseMessage = String(base).replace(/…$/, "");
    this.#tickTimer();
  }

  #stopTimer() {
    clearInterval(this.timer);
  }

  #setAskLabel(busy) {
    const btn = $("ask-btn");
    btn.classList.toggle("is-busy", busy);
    btn.title = busy ? "Stop" : "Send (Enter)";
    btn.setAttribute("aria-label", busy ? "Stop" : "Send");
  }

  /** Grow the question box with its text, up to a cap, like a chat composer. */
  #autosize() {
    const box = $("qa-input");
    box.style.height = "auto";
    box.style.height = `${Math.min(box.scrollHeight, 180)}px`;
  }


  /* ── sample questions, built from the issuers actually in the graph ──── */

  sampleQuestions(companies) {
    return pickSampleQuestions(companies);
  }

  #renderSamples(questions) {
    this.answer.setSuggestions(questions);
  }

  /* ── chrome wiring ───────────────────────────────────────────────────── */

  #restorePreferences() {
    const qaWidth = loadPref("qaWidth", null);
    if (qaWidth) $("workspace").style.setProperty("--w-qa", `${qaWidth}px`);
    // Below the three-column width the chat list is a drawer, closed on load;
    // on a wide screen it comes back the way the reader left it.
    if (this.#historyIsDrawer() || loadPref("historyCollapsed", false)) this.#setHistoryCollapsed(true);
    // Composer height is now fixed; the answer area scrolls instead.
    // No need to restore --h-composer preference.

    $("hops").value = String(state.hops);
    $("g-labels")?.setAttribute("aria-pressed", state.showLabels ? "true" : "false");
    $("g-legend-toggle")?.setAttribute("aria-pressed", state.legendOpen ? "true" : "false");
    if ($("legend")) $("legend").hidden = !state.legendOpen;
    $("qa-input").value = "";
    /* "explore" was a view made of the entity panel beside the graph. That panel
     * is gone, so a stored preference naming it would restore a view that has no
     * panels to show and land the reader on an empty workspace. */
    this.setView(state.view === "ask" ? "ask" : "graph");
    this.graph.setLabels(state.showLabels);
  }

  #wireChrome() {
    /* One search box, over the graph it searches. It is the only place an entity
     * is named now, so there is no second input to keep in step with it. */
    const input = $("entity-search");
    const loadingEl = $("entity-search-loading");

    const search = debounce(async (term) => {
      this.entityTerm = term;
      loadingEl.hidden = false;
      await this.loadEntities();
      loadingEl.hidden = true;
    }, 180);

    input.addEventListener("focus", () => this.openSearch());
    input.addEventListener("input", () => {
      this.openSearch();
      search(input.value.trim().toLowerCase());
    });

    /* Arrow keys walk the matches from inside the box, so the dropdown is
     * reachable without a pointer. Enter takes the highlighted one, or the first
     * when nothing is highlighted, which is what a reader who typed three letters
     * and pressed Return meant. Escape puts the box away and gives the graph
     * back. */
    input.addEventListener("keydown", (event) => {
      comboKeys(event, input, [...$("entity-list").querySelectorAll(".entity")]);
      if (event.key === "Escape") {
        event.preventDefault();
        this.closeSearch();
        input.blur();
      }
    });

    /* A click anywhere else closes the dropdown. Without this the matches stay
     * over the graph after the reader has moved on to reading it. */
    document.addEventListener("pointerdown", (event) => {
      const results = $("entity-results");
      if (!results || results.hidden) return;
      const searchBox = $("side-panel-search") || $("graph-side-panel");
      if (searchBox && !searchBox.contains(event.target)) this.closeSearch();
    });

    $("show-all").addEventListener("click", () => {
      this.closeSearch();
      this.showWholeGraph();
    });
    $("clear-focus").addEventListener("click", () => {
      setCollection("cited", new Set());
      this.graph.clearAnswerHighlight();
      this.#showCitationBadge();
    });
    $("graph-limit").addEventListener("change", (event) => {
      const value = Number(event.target.value);
      set({ graphLimit: value });
      savePref("graphLimit", value);
      this.showWholeGraph();
    });
    $("hops").addEventListener("change", (event) => {
      const value = Number(event.target.value);
      set({ hops: value });
      savePref("hops", value);
      this.graph.setMaxHops(value);
      if (state.selected) this.focusEntity(state.selected);
      else this.showWholeGraph();
    });

    /* graph controls */
    $("g-relayout")?.addEventListener("click", () => this.graph.relayout());
    $("g-fit")?.addEventListener("click", () => this.graph.fit());
    $("g-reset")?.addEventListener("click", () => this.graph.reset());
    $("g-connected")?.addEventListener("click", () => this.graph.setConnectedOnly(!this.graphStatus?.connectedOnly));
    $("g-search")?.addEventListener("click", () => this.graph.openSidePanel() || this.graph.showSearchBox());
    $("g-zoom-in")?.addEventListener("click", () => this.graph.zoomBy(1.25));
    $("g-zoom-out")?.addEventListener("click", () => this.graph.zoomBy(1 / 1.25));
    $("g-labels")?.addEventListener("click", (event) => {
      const on = event.currentTarget.getAttribute("aria-pressed") !== "true";
      event.currentTarget.setAttribute("aria-pressed", on ? "true" : "false");
      set({ showLabels: on });
      savePref("labels", on);
      this.graph.setLabels(on);
    });
    $("g-filter-btn")?.addEventListener("click", () => {
      this.graph.toggleSidePanel();
    });
    $("g-legend-toggle")?.addEventListener("click", (event) => {
      const on = event.currentTarget.getAttribute("aria-pressed") !== "true";
      event.currentTarget.setAttribute("aria-pressed", on ? "true" : "false");
      if ($("legend")) $("legend").hidden = !on;
      set({ legendOpen: on });
      savePref("legend", on);
    });
    $("graph-canvas").addEventListener("click", (event) => {
      if (event.target === $("graph-canvas")) {
        setCollection("cited", new Set());
        this.graph.setCited([]);
        this.#showCitationBadge();
      }
    });

    /* asking */
    /* The send button doubles as stop while an answer is running. */
    $("composer").addEventListener("submit", (event) => {
      event.preventDefault();
      if (state.busy) {
        this.abort?.abort();
        return;
      }
      this.ask();
    });
    /* Enter sends, Shift+Enter is a new line -- the chat convention. */
    $("qa-input").addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        if (!state.busy) this.ask();
      }
    });
    $("qa-input").addEventListener("input", () => this.#autosize());
    $("new-chat").addEventListener("click", () => {
      this.history.startNew();
      this.#resetChat();
      // A new chat gets a fresh draw, not the same four questions again.
      this.#renderSamples(this.sampleQuestions(state.companies || []));
      $("qa-input").focus();
    });
    /* Three buttons drive the sidebar: its own close button, the logo rail it
     * shrinks to, and (drawer widths only) the topbar button. */
    document.querySelectorAll("[data-history-toggle]").forEach((btn) => btn.addEventListener("click", () => {
      const collapsed = !$("app").classList.contains("is-history-collapsed");
      this.#setHistoryCollapsed(collapsed);
      if (this.#historyIsDrawer()) return;
      savePref("historyCollapsed", collapsed);
      // The pressed button is hidden now; focus its counterpart.
      $(collapsed ? "history-expand" : "history-toggle").focus();
    }));
    /* A tap on the dimmed backdrop (the workspace itself, behind the open
     * drawer) or Escape closes the drawer. */
    $("workspace").addEventListener("pointerdown", (event) => {
      if (event.target === $("workspace") && this.#historyIsDrawer()) this.#setHistoryCollapsed(true);
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && this.#historyIsDrawer() && !$("app").classList.contains("is-history-collapsed")) {
        this.#setHistoryCollapsed(true);
      }
    });
    /* Crossing the breakpoint: a drawer left open must not cover the chat, and
     * widening again restores the column the reader chose. */
    let wasDrawer = this.#historyIsDrawer();
    window.addEventListener("resize", () => {
      const drawer = this.#historyIsDrawer();
      if (drawer === wasDrawer) return;
      wasDrawer = drawer;
      this.#setHistoryCollapsed(drawer ? true : loadPref("historyCollapsed", false));
    });

    /* model key panel */
    $("key-save").addEventListener("click", () => {
      const key = $("key-input").value.trim();
      if (!key) {
        $("key-note").textContent = "Paste a key first.";
        return;
      }
      this.#postRag({ key, backend: "nvidia" }).then((ok) => { if (ok) rememberKey(key); });
    });
    /* the entry key gate (keygate.js) reports a newly saved key */
    window.addEventListener("fingraph:rag", (event: any) => this.applyRagState(toRagState(event.detail)));
    $("key-input").addEventListener("keydown", (event) => {
      if (event.key === "Enter") $("key-save").click();
    });
    $("key-forget").addEventListener("click", () => {
      rememberKey("");
      this.#postRag({ key: "", backend: "auto" });
    });
    $("use-local").addEventListener("click", () => this.#postRag({ backend: "ollama" }));

    /* tabs */
    for (const tab of document.querySelectorAll(".tab[data-tab]") as any) {
      tab.addEventListener("click", () => this.showTab(tab.dataset.tab));
      tab.addEventListener("keydown", (event: any) => {
        const tabs: any = [...document.querySelectorAll(".tab[data-tab]")];
        const at = tabs.indexOf(tab);
        let next = null;
        if (event.key === "ArrowRight" || event.key === "ArrowDown") next = (at + 1) % tabs.length;
        else if (event.key === "ArrowLeft" || event.key === "ArrowUp") next = (at - 1 + tabs.length) % tabs.length;
        else if (event.key === "Home") next = 0;
        else if (event.key === "End") next = tabs.length - 1;
        if (next === null) return;
        event.preventDefault();
        tabs[next].focus();
        this.showTab(tabs[next].dataset.tab);
      });
    }

    /* mobile view switch */
    for (const button of $("mobile-nav").querySelectorAll("button")) {
      button.addEventListener("click", () => this.setView(button.dataset.view));
    }

    $("palette-btn")?.addEventListener("click", () => this.palette.open());

    /* Global shortcut: "/" focuses the entity search (when not typing in an input) */
    document.addEventListener("keydown", (event: any) => {
      if (event.key === "/" && event.target.tagName !== "INPUT" && event.target.tagName !== "TEXTAREA" && !event.metaKey && !event.ctrlKey) {
        event.preventDefault();
        this.setView("graph");
        this.graph.showSearchBox();
        this.openSearch();
      }
    });
  }

  #clearFilter() {
    $("entity-search").value = "";
    this.entityTerm = "";
    $("entity-search-loading").hidden = true;
    this.loadEntities();
  }

  toggleTheme() {
    const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    document.documentElement.dataset.theme = next;
    savePref("theme", next);
    $("theme-icon").innerHTML = next === "light"
      ? `<circle cx="12" cy="12" r="4.2"/><path d="M12 2.5v2.2M12 19.3v2.2M4.2 4.2l1.6 1.6M18.2 18.2l1.6 1.6M2.5 12h2.2M19.3 12h2.2M4.2 19.8l1.6-1.6M18.2 5.8l1.6-1.6"/>`
      : `<path d="M20 13.5A8 8 0 0 1 10.5 4a8.2 8.2 0 1 0 9.5 9.5Z" stroke-linejoin="round"/>`;
  }

  /** Open sources / provenance / trace on the latest answer ("answer" just
   *  scrolls the chat into view). Kept for the command palette. */
  showTab(name) {
    set({ tab: name });
    if (window.matchMedia("(max-width: 859px)").matches) this.setView("ask");
    if (name !== "answer") this.answer.openDetail(name);
  }

  setView(view) {
    set({ view });
    savePref("view", view);
    $("app").dataset.view = view;
    for (const button of $("mobile-nav").querySelectorAll("button")) {
      button.setAttribute("aria-pressed", button.dataset.view === view ? "true" : "false");
    }
    // A graph laid out while its tab was hidden had no size to fit to; fit it
    // once it is on screen, or the nodes sit off the edge of a phone.
    if (view === "graph") requestAnimationFrame(() => requestAnimationFrame(() => this.graph.fit()));
  }

  /* ── chat history ────────────────────────────────────────────────────── */

  /** Clear the thread and the graph's answer highlight. */
  #resetChat() {
    if (state.busy) this.abort?.abort();
    if (this.reveal) this.reveal.cancelled = true;
    this.answer.empty();
    setCollection("cited", new Set());
    this.graph.clearAnswerHighlight();
    this.#showCitationBadge();
  }

  /** Keep a question whose answer failed, once per question, so the chat list
   *  still shows it. */
  #recordFailure(message) {
    if (!state.question || this.failedQuestion === state.question) return;
    this.failedQuestion = state.question;
    this.history.record(state.question, { error: message });
  }

  /** Replay a saved chat through the same renderer, then light up the graph
   *  for its latest answer. */
  #openChat(chat) {
    this.#resetChat();
    let last = null;
    for (const { question, result } of chat.turns) {
      this.answer.pending(question);
      if (result?.error) {
        this.answer.error(result.error);
        continue;
      }
      this.answer.render({ ...result, question });
      last = result;
    }
    if (last) {
      set({ answer: last });
      const cited = (last.used_tags || []).map((tag) => last.tag_map?.[tag]).filter(Boolean);
      setCollection("cited", new Set(cited));
      this.graph.highlightAnswer(last);
      this.#showCitationBadge();
    }
    if (this.#historyIsDrawer()) this.#setHistoryCollapsed(true);
    if (window.matchMedia("(max-width: 859px)").matches) this.setView("ask");
  }

  /** Below 1180px the chat list is a slide-over drawer, not a column. */
  #historyIsDrawer() {
    return window.matchMedia("(max-width: 1179px)").matches;
  }

  #setHistoryCollapsed(collapsed) {
    // Closing the drawer must not strand focus inside the hidden panel.
    if (collapsed && this.#historyIsDrawer() && $("history").contains(document.activeElement)) $("history-toggle-top").focus();
    $("app").classList.toggle("is-history-collapsed", collapsed);
    document.querySelectorAll("[data-history-toggle]").forEach((btn) => btn.setAttribute("aria-expanded", collapsed ? "false" : "true"));
    requestAnimationFrame(() => this.graph.fit());
  }

  /* ── panel order (three-column widths only) ──────────────────────────── */

  #panelOrder: string[] = [...PANELS];

  /** 1 when the graph is to the right of the chat, -1 when it is to the left.
   *  Below three columns the order is fixed, chat first. */
  #chatSide() {
    if (!window.matchMedia(WIDE).matches) return 1;
    return this.#panelOrder.indexOf("qa") < this.#panelOrder.indexOf("graph-panel") ? 1 : -1;
  }

  /** Place the panels and the resize handle in grid columns. Cleared below
   *  three columns, where the stylesheet owns the layout. */
  #applyPanelOrder() {
    const workspace = $("workspace");
    const splitter = $("split-right");
    const wide = window.matchMedia(WIDE).matches;
    const order = this.#panelOrder;
    const width = { history: "var(--col-history)", qa: "var(--w-qa)", "graph-panel": "minmax(0, 1fr)" };
    workspace.style.gridTemplateColumns = wide ? order.map((id) => width[id]).join(" var(--deck-gap) ") : "";
    for (const [index, id] of order.entries()) {
      $(id).style.gridColumn = wide ? String(index * 2 + 1) : "";
      $(id).style.gridRow = wide ? "1" : "";
    }
    // The handle sits in the gap beside the chat, on the graph's side.
    const chat = order.indexOf("qa");
    splitter.style.gridColumn = wide ? String(chat * 2 + 1 + this.#chatSide()) : "";
    splitter.style.gridRow = wide ? "1" : "";
  }

  #movePanel(id: string, to: number) {
    const order = this.#panelOrder.filter((other) => other !== id);
    order.splice(Math.max(0, Math.min(order.length, to)), 0, id);
    if (order.join() === this.#panelOrder.join()) return;
    this.#panelOrder = order;
    savePref("panelOrder", order);
    this.#applyPanelOrder();
    this.setPanelWidth("right", $("qa").getBoundingClientRect().width, true, false);
    this.graph.fit();
    announce(`${PANEL_NAMES[id]} panel is now number ${order.indexOf(id) + 1} of ${order.length}`);
  }

  /** A grip at the top of each panel: drag it, or use the arrow keys. */
  #wirePanelOrder() {
    const saved = loadPref("panelOrder", null);
    if (Array.isArray(saved) && saved.length === PANELS.length && PANELS.every((id) => saved.includes(id))) {
      this.#panelOrder = saved;
    }
    for (const id of PANELS) {
      const panel = $(id);
      const grip = el("button", {
        class: "panel-grip", type: "button",
        title: "Drag to move this panel",
        "aria-label": `Move the ${PANEL_NAMES[id]} panel with the left and right arrow keys`,
      }) as HTMLButtonElement;
      panel.append(grip);

      let startX: number | null = null;
      let target = 0;
      const others = () => this.#panelOrder.filter((other) => other !== id);
      const finish = (drop: boolean) => {
        if (startX === null) return;
        startX = null;
        panel.classList.remove("is-moving");
        panel.style.transform = "";
        for (const other of PANELS) $(other).classList.remove("is-drop-target");
        if (drop) this.#movePanel(id, target);
      };
      grip.addEventListener("pointerdown", (event) => {
        if (event.button !== 0) return;
        event.preventDefault();
        grip.setPointerCapture(event.pointerId);
        startX = event.clientX;
        target = this.#panelOrder.indexOf(id);
        panel.classList.add("is-moving");
      });
      grip.addEventListener("pointermove", (event) => {
        if (startX === null) return;
        panel.style.transform = `translateX(${event.clientX - startX}px)`;
        // The new place is after every other panel whose middle the pointer has passed.
        target = others().filter((other) => {
          const rect = $(other).getBoundingClientRect();
          return event.clientX > rect.left + rect.width / 2;
        }).length;
        const from = this.#panelOrder.indexOf(id);
        for (const other of PANELS) {
          $(other).classList.toggle("is-drop-target", target !== from && other === this.#panelOrder[target]);
        }
      });
      grip.addEventListener("pointerup", () => finish(true));
      grip.addEventListener("pointercancel", () => finish(false));
      grip.addEventListener("keydown", (event) => {
        if (event.key === "Escape") return finish(false);
        const step = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : 0;
        if (!step) return;
        event.preventDefault();
        event.stopPropagation();
        this.#movePanel(id, this.#panelOrder.indexOf(id) + step);
        grip.focus();
      });
    }
    window.matchMedia(WIDE).addEventListener("change", () => this.#applyPanelOrder());
    this.#applyPanelOrder();
  }

  /* ── splitters ───────────────────────────────────────────────────────── */

  /** Nudge the answer panel's width, in pixels. The splitter is a 1px target on
   *  a wide screen, so the command palette offers the same resize to anyone who
   *  would rather not go looking for the handle. */
  resizePanel(delta) {
    this.setPanelWidth("right", $("qa").getBoundingClientRect().width + delta);
    this.graph.fit();
  }

  /** The width the graph must keep, or 0 when it has the window to itself.
   *
   *  Below 860px the panels are stacked tabs, so the canvas has the row. Above
   *  that it shares the row with the answer panel, and a narrower floor is enough
   *  to keep a node and its label legible. */
  #graphFloor() {
    const width = window.innerWidth;
    if (width < 860) return 0;
    if (width < 1180) return 320;
    return 360;
  }

  /** The answer panel's current width, or 0 when it is out of flow. A stacked tab
   *  is not in the row, so it takes no width from the canvas. */
  #liveWidth() {
    if ($("split-right").offsetParent === null) return 0;
    return $("qa").getBoundingClientRect().width;
  }

  /** The width the live splitter occupies in the grid row. It is a 1px column
   *  and it comes out of the same row as the graph, so leaving it out of the
   *  budget is what put the canvas a couple of pixels under its floor. */
  #splitGutter() {
    // Wide: the backdrop's padding (10px each side) and two 10px gaps.
    if (window.matchMedia(WIDE).matches) return 40;
    return $("split-right").offsetParent === null ? 0 : 1;
  }

  /** Resolve the answer panel's width against the shared budget, or null when it
   *  is out of flow.
   *
   *  The canvas keeps a floor and the panel takes what is left, capped so it
   *  cannot swallow the page. `fair` decides how a narrowing window is applied: a
   *  panel being dragged is not scaled, because a layout that changes the width
   *  you are dragging is a layout you cannot drag, while a window narrowing has
   *  no owner and simply gives the canvas its floor back. */
  #fitPanel(wanted, fair = false) {
    if ($("split-right").offsetParent === null) return null;

    const history = $("history");
    const historyWidth = history && history.offsetParent !== null && getComputedStyle(history).position !== "absolute"
      ? history.getBoundingClientRect().width : 0;
    const budget = Math.max(0, window.innerWidth - historyWidth - this.#graphFloor() - this.#splitGutter());
    const cap = 960;
    const prefMin = 320;
    let mine = Math.max(0, Math.min(cap, Math.round(wanted)));

    if (fair) {
      if (mine > budget) mine = budget;
    } else {
      // A preferred minimum that does not fit is not a minimum. The canvas floor
      // is the one size this layout does not go below.
      mine = Math.max(Math.min(prefMin, budget), Math.min(cap, budget, mine));
    }

    return mine;
  }

  /** The one place the panel width is set: clamped to the shared budget, written
   *  to the grid variable, remembered, and reflected in the splitter's ARIA
   *  values so a screen reader announces the new size. */
  setPanelWidth(_which, width, fair = false, remember = true) {
    const clamped = this.#fitPanel(width, fair);
    if (clamped === null) return null;
    // Set on the grid, not the root: a root variable restyles the whole page.
    $("workspace").style.setProperty("--w-qa", `${clamped}px`);
    if (remember) savePref("qaWidth", clamped);
    const element = $("split-right");
    element.setAttribute("aria-valuemin", String(Math.min(320, clamped)));
    element.setAttribute("aria-valuemax", String(clamped));
    element.setAttribute("aria-valuenow", String(clamped));
    element.setAttribute("aria-valuetext", `${clamped} pixels`);
    return clamped;
  }

  #wireSplitters() {
    /* The same number the stylesheet starts from, so a double-click, a Home key
     * and a cleared preference all land in the same place. */
    const DEFAULT = 600;
    const apply = (width) => this.setPanelWidth("right", width);

    const element = $("split-right");
    const pane = () => $("qa");
    // Announce the width the pane actually has, which is the restored
    // preference on a reload rather than the stylesheet default.
    this.setPanelWidth("right", pane().getBoundingClientRect().width);

    let startX = 0;
    let startWidth = 0;
    element.addEventListener("pointerdown", (event) => {
      const rect = pane().getBoundingClientRect();
      // The grid owns the width, so the drag has to start from what is on
      // screen rather than from the stylesheet default.
      if (rect.width < 10) return;
      event.preventDefault();
      element.setPointerCapture(event.pointerId);
      element.classList.add("is-dragging");
      startX = event.clientX;
      startWidth = rect.width;
    });

    // One layout per frame, however often the pointer reports. The width is
    // saved once, when the drag ends.
    let dragged = null;
    let frame = 0;
    element.addEventListener("pointermove", (event) => {
      if (!element.hasPointerCapture(event.pointerId)) return;
      // Dragging the handle away from the chat widens it, on whichever side it is.
      dragged = startWidth + (event.clientX - startX) * this.#chatSide();
      frame ||= requestAnimationFrame(() => {
        frame = 0;
        this.setPanelWidth("right", dragged, false, false);
      });
    });

    const end = (event) => {
      cancelAnimationFrame(frame);
      frame = 0;
      if (dragged !== null) apply(dragged);
      dragged = null;
      element.classList.remove("is-dragging");
      try { element.releasePointerCapture(event.pointerId); } catch { /* already released */ }
      this.graph.fit();
    };
    element.addEventListener("pointerup", end);
    element.addEventListener("pointercancel", end);

    /* Keyboard, because a 1px target is a mouse-only affordance and because
     * arrow keys are how anyone resizes a pane in an IDE. Home puts it back
     * to the default width. */
    element.addEventListener("keydown", (event) => {
      const step = event.shiftKey ? 64 : 16;
      const current = pane().getBoundingClientRect().width;
      let next = null;
      if (event.key === "ArrowRight") next = current + step * this.#chatSide();
      else if (event.key === "ArrowLeft") next = current - step * this.#chatSide();
      else if (event.key === "Home" || event.key === "Enter" || event.key === " ") next = DEFAULT;
      if (next === null) return;
      event.preventDefault();
      apply(next);
      this.graph.fit();
    });

    element.addEventListener("dblclick", () => {
      apply(DEFAULT);
      this.graph.fit();
    });


    /* Re-derive the width when the window narrows. The graph's own
     * ResizeObserver re-fits the zoom, but nothing was re-running the clamp: a
     * layout arranged on a 2560px monitor kept its 520 when the window was
     * dragged down to 1400 and the canvas was left with whatever was left over.
     * Only the shrinking direction is applied -- widening the window back
     * restores the width the user chose instead of preserving the squeeze they
     * had to make to fit.
     *
     * The panel is measured before and after so a resize that changed no width
     * does not trigger a re-fit, which would fight the user's own zoom. */
    let pending = 0;
    window.addEventListener("resize", () => {
      if (pending) cancelAnimationFrame(pending);
      pending = requestAnimationFrame(() => {
        pending = 0;
        const before = this.#liveWidth();
        this.setPanelWidth("right", this.#liveWidth(), true);
        if (this.#liveWidth() !== before) this.graph.fit();
      });
    });
  }


  /* The horizontal divider between the question box and the answer.
   *
   * Kept apart from the two panel splitters because everything about it differs:
   * the axis is vertical, and it does not resize a panel the window can spare —
   * it trades height *within* one. That trade is the whole point of it. A long
   * answer is the common case on this page, and a reader who has to scroll the
   * graph and the answer both to check a figure has been handed a layout
   * problem the divider exists to solve.
   */
}

/* ── command palette ─────────────────────────────────────────────────────── */

const ICON_COMMAND = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M5 6h14M5 12h14M5 18h9"/></svg>`;

class Palette {
  app: any;
  at: any;
  input: any;
  items: any;
  lastFocus: any;
  list: any;
  root: any;
  scrim: any;
  constructor(app) {
    this.app = app;
    this.root = $("palette");
    this.scrim = $("palette-scrim");
    this.input = $("palette-input");
    this.list = $("palette-list");
    this.items = [];
    this.at = 0;

    this.input.addEventListener("input", () => this.#render(this.input.value));
    this.input.addEventListener("keydown", (event) => this.#onKey(event));
    this.scrim.addEventListener("click", () => this.close());
  }

  get isOpen() {
    return this.root.classList.contains("is-open");
  }

  open(prefill = "") {
    this.lastFocus = document.activeElement;
    this.root.hidden = false;
    this.scrim.hidden = false;
    this.root.classList.add("is-open");
    this.scrim.classList.add("is-open");
    this.input.value = prefill;
    this.#render(prefill);
    this.input.focus();
  }

  close() {
    this.root.classList.remove("is-open");
    this.scrim.classList.remove("is-open");
    this.root.hidden = true;
    this.scrim.hidden = true;
    this.lastFocus?.focus?.();
  }

  toggle() {
    if (this.isOpen) this.close();
    else this.open();
  }

  #render(query) {
    const app = this.app;
    const commands = [
      { label: "Show the whole graph", group: "graph", run: () => app.showWholeGraph() },
      { label: "Fit the graph to the view", group: "graph", keys: "F", run: () => app.graph.fit() },
      { label: "Re-run the graph layout", group: "graph", keys: "R", run: () => app.graph.relayout() },
      { label: app.graph.showLabels ? "Hide node labels" : "Show node labels", group: "graph", keys: "L", run: () => { const on = !state.showLabels; set({ showLabels: on }); savePref("labels", on); app.graph.setLabels(on); } },
      { label: state.legendOpen ? "Hide the legend" : "Show the legend", group: "graph", run: () => $("g-legend-toggle").click() },
      { label: "Open the financial summary", group: "view", keys: "", run: () => app.reports.open() },
      { label: "Widen the answer panel", group: "view", keys: "⇧←", run: () => app.resizePanel(80) },
      { label: "Narrow the answer panel", group: "view", keys: "⇧→", run: () => app.resizePanel(-80) },
      { label: "Reset the answer panel width", group: "view", keys: "", run: () => { app.setPanelWidth("right", 520); app.graph.fit(); } },
      { label: "Search the graph for an entity", group: "graph", keys: "/", run: () => { app.setView("graph"); app.graph.showSearchBox(); } },
      { label: "Copy the last answer", group: "answer", run: () => navigator.clipboard?.writeText(app.answer.latestText()).then(() => toast("copied", "ok"), () => toast("the browser blocked clipboard access", "bad")) },
      { label: "Show the answer", group: "answer", keys: "1", run: () => app.showTab("answer") },
      { label: "Show the cited sources", group: "answer", keys: "2", run: () => app.showTab("sources") },
      { label: "Show the retrieval trace", group: "answer", keys: "3", run: () => app.showTab("trace") },
      { label: "Show the provenance ledger", group: "answer", keys: "4", run: () => app.showTab("provenance") },
      { label: "Focus the question box", group: "ask", keys: "⌘↵", run: () => $("qa-input").focus() },
    ];

    /* One command per issuer and per sample question: the palette is the
     * shortest path from "I have a ticker" to "I am looking at that issuer". */
    for (const company of state.companies || []) {
      commands.push({
        label: `Focus ${company.ticker}: ${company.name}`,
        group: "issuer",
        run: () => app.focusEntity(company.ticker),
      });
    }

    const term = query.trim().toLowerCase();
    this.items = term
      ? commands.filter((command) => `${command.label} ${command.group}`.toLowerCase().includes(term))
      : commands.slice(0, 12);
    this.at = 0;
    this.#paint();
  }

  #paint() {
    const host = clear(this.list);
    if (!this.items.length) {
      host.append(el("li", { class: "palette__item", text: "No matching command" }));
      return;
    }
    this.items.forEach((item, index) => {
      host.append(el("li", {}, el("button", {
        class: "palette__item",
        type: "button",
        role: "option",
        "aria-selected": index === this.at ? "true" : "false",
        onclick: () => {
          this.close();
          item.run();
        },
      }, [
        el("span", { html: ICON_COMMAND }),
        el("span", { text: item.label }),
        item.keys ? el("kbd", { class: "kbd", text: item.keys }) : el("span", { class: "palette__group", text: item.group }),
      ])));
    });
  }

  #onKey(event) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const delta = event.key === "ArrowDown" ? 1 : -1;
      this.at = (this.at + delta + this.items.length) % this.items.length;
      this.#paint();
      this.list.children[this.at]?.querySelector("button")?.scrollIntoView({ block: "nearest" });
    } else if (event.key === "Enter") {
      event.preventDefault();
      const item = this.items[this.at];
      if (item) {
        this.close();
        item.run();
      }
    }
  }
}

/* ── helpers ─────────────────────────────────────────────────────────────── */

function shortModel(model) {
  return String(model || "").split("/").pop();
}

function shortCompany(name) {
  return String(name || "").replace(/\b(CORPORATION|INC|INCORPORATED|CORP|LTD|LLC|PLC)\b\.?/gi, "").trim() || name;
}

function highlightTerm(text, term) {
  const safe = document.createElement("span");
  safe.textContent = text ?? "";
  if (!term) return safe.innerHTML;
  const escaped = term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return safe.innerHTML.replace(new RegExp(escaped, "gi"), (hit) => `<mark class="hit">${hit}</mark>`);
}

const app = new App();
app.start().catch((error) => {
  console.error(error);
  toast(`the UI failed to start: ${error.message}`, "bad");
});

export { app };
