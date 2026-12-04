/**
 * ExecutionCard — the "thinking" pill shown while a question runs.
 *
 * A small floating status bar, not a modal: the graph and the answer stay
 * usable underneath it. Two lines:
 *
 *   ✻ Amortizing…                              4.2s  ×
 *   ● ● ○  Retrieval · Traversing the graph…
 *
 * The top line is flavour: a spinning glyph and a word drawn from a pool that
 * matches the stage the server is actually in, so the joke changes when the
 * work does. The bottom line is the truth: the stage name and message come
 * from the server's SSE `status` events, and a pip only fills when the server
 * says that stage started. Nothing here advances on a timer except the clock.
 *
 * Public API (used by studio, answer and provenance pages) is unchanged:
 * show, handleStatusEvent, handleTokenEvent, handleDoneEvent, handleError,
 * hide, setOnComplete.
 */

import { el, clear } from "./util.js";

/** Format duration from milliseconds to a short human string. */
export function formatDuration(ms) {
  if (ms === null || ms === undefined || isNaN(ms)) return "n/a";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(2)}s`;
}

const STEP_LABELS = {
  routing: "Routing",
  fetching: "Fetching filing",
  extraction: "Extracting",
  stitching: "Stitching",
  traversal: "Retrieval",
  synthesis: "Writing",
};

const ROUTE_STAGES = {
  KNOWN: ["routing", "traversal", "synthesis"],
  COLD_START: ["routing", "fetching", "extraction", "stitching", "traversal", "synthesis"],
};

const STEP_ORDER = ["routing", "fetching", "extraction", "stitching", "traversal", "synthesis"];

const STEP_MAP = {
  routing: "routing",
  fetching: "fetching",
  extracting: "extraction",
  extraction: "extraction",
  stitching: "stitching",
  traversing: "traversal",
  traversal: "traversal",
  synthesis: "synthesis",
  fallback: "synthesis",
};

/* Words for the top line. Stage pools come first so the word fits what is
 * happening; the general pool keeps a long stage from looping too soon. */
const WORDS = {
  routing: ["Sniffing tickers", "Name-dropping", "Asking for directions", "Looking up CIKs", "Squinting at the question"],
  fetching: ["Bothering EDGAR", "Knocking on the SEC's door", "Fetching paperwork", "Waiting politely", "Downloading the 10-K"],
  extraction: ["Reading the fine print", "Squinting at footnotes", "Highlighting things", "Parsing tables", "Skimming MD&A"],
  stitching: ["Knitting the graph", "Connecting dots", "Applying glue", "Drawing edges"],
  traversal: ["Hopping nodes", "Following the money", "Pulling threads", "Spelunking", "Walking the graph", "Counting neighbours"],
  synthesis: ["Crunching numbers", "Double-checking math", "Citing sources", "Choosing words", "Not making things up", "Rounding responsibly"],
  general: [
    "Reconciling", "Amortizing", "Accruing", "Auditing", "Depreciating", "Annualizing",
    "Compounding", "Capitalizing", "Hedging", "Footnoting", "Marking to market",
    "Balancing sheets", "Consulting the 10-K", "Tallying", "Cross-footing", "Ledgering",
  ],
};

const GLYPHS = ["·", "✢", "✳", "✶", "✻", "✽", "✻", "✶", "✳", "✢"];
const GLYPH_MS = 110;
const WORD_MS = 2400;

const reducedMotion = () => globalThis.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

export class ExecutionCard {
  backendMetrics: any;
  card: any;
  closeBtn: any;
  currentQuestion: any;
  currentRoute: any;
  currentTicker: any;
  glyphEl: any;
  glyphIndex: any;
  glyphInterval: any;
  hideTimer: any;
  host: any;
  isComplete: any;
  isVisible: any;
  lastWord: any;
  onCompleteCallback: any;
  pipsEl: any;
  stageEl: any;
  stageKey: any;
  startTime: any;
  steps: any;
  tickerEl: any;
  timeEl: any;
  timerInterval: any;
  wordEl: any;
  wordInterval: any;
  /** @param {HTMLElement|null} host  Render inside this element (the chat
   *  message being answered) instead of floating over the page. */
  constructor(host = null) {
    this.host = host;
    this.card = null;
    this.steps = [];
    this.startTime = 0;
    this.isVisible = false;
    this.isComplete = false;
    this.currentRoute = "KNOWN";
    this.currentTicker = null;
    this.currentQuestion = "";
    this.backendMetrics = null;
    this.onCompleteCallback = null;

    this.timerInterval = null;
    this.glyphInterval = null;
    this.wordInterval = null;
    this.hideTimer = null;
    this.glyphIndex = 0;
    this.lastWord = "";
    this.stageKey = "routing";

    this.#createElements();
  }

  #createElements() {
    this.glyphEl = el("span", { class: "thinking__glyph", "aria-hidden": "true" }, "✻");
    this.wordEl = el("span", { class: "thinking__word" }, "Thinking…");
    this.timeEl = el("span", { class: "thinking__time" }, "0.0s");
    this.closeBtn = this.host ? null : el("button", {
      type: "button",
      class: "thinking__close",
      title: "Hide (the question keeps running)",
      "aria-label": "Hide progress",
    }, "×");
    this.pipsEl = el("span", { class: "thinking__pips", "aria-hidden": "true" });
    this.stageEl = el("span", { class: "thinking__stage" }, "");
    this.tickerEl = el("span", { class: "thinking__ticker", hidden: true }, "");

    this.card = el("div", {
      class: this.host ? "thinking thinking--inline" : "thinking",
      role: "status",
      "aria-live": "polite",
      hidden: true,
    }, [
      el("div", { class: "thinking__top" }, [
        this.glyphEl,
        this.wordEl,
        el("span", { class: "thinking__spacer" }),
        this.timeEl,
        this.closeBtn,
      ]),
      el("div", { class: "thinking__bottom" }, [
        this.pipsEl,
        this.tickerEl,
        this.stageEl,
      ]),
    ]);

    (this.host || document.body).append(this.card);
    if (this.host) return;

    this.closeBtn.addEventListener("click", () => this.hide());
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && this.isVisible) this.hide();
    });
  }

  /**
   * Show the pill for a new run.
   * @param {string} question
   * @param {string} route 'KNOWN' or 'COLD_START' (from the route probe)
   * @param {string|null} ticker
   * @param {Function|null} onComplete called once the pill has faded out
   */
  show(question, route, ticker, onComplete = null) {
    clearTimeout(this.hideTimer);
    this.currentQuestion = question;
    this.currentRoute = route;
    this.currentTicker = ticker;
    this.onCompleteCallback = onComplete;
    this.backendMetrics = null;
    this.startTime = Date.now();
    this.isComplete = false;
    this.stageKey = "routing";

    const stages = ROUTE_STAGES[route] || ROUTE_STAGES.KNOWN;
    this.steps = stages.map((id) => ({
      id,
      label: STEP_LABELS[id] || id,
      message: "",
      status: "pending",
      startedAt: null,
      backendDurationMs: null,
    }));

    this.card.classList.remove("is-done", "is-failed");
    this.#setTicker(ticker);
    this.#renderPips();
    this.#renderStage();
    this.#nextWord(true);

    this.card.hidden = false;
    requestAnimationFrame(() => this.card.classList.add("visible"));
    this.isVisible = true;
    this.#startLoops();
  }

  /** SSE `status` event: {step, message, stage_duration_ms, stage_complete, ticker?} */
  handleStatusEvent(data) {
    if (!this.isVisible || this.isComplete || !data) return;
    const { step, message, stage_duration_ms, stage_complete, ticker } = data;

    if (step === "start") {
      if (ticker && !this.currentTicker) this.#setTicker(ticker);
      return;
    }

    const stepId = STEP_MAP[step];
    if (!stepId) return;

    let current = this.steps.find((s) => s.id === stepId);
    if (!current) {
      // The server crossed a stage the probe did not predict (a KNOWN route
      // that fell back to a fetch): add it rather than drop the truth.
      current = { id: stepId, label: STEP_LABELS[stepId] || stepId, message: "", status: "pending", startedAt: null, backendDurationMs: null };
      this.steps.push(current);
      this.steps.sort((a, b) => STEP_ORDER.indexOf(a.id) - STEP_ORDER.indexOf(b.id));
    }

    if (stage_complete) {
      current.status = "completed";
      if (stage_duration_ms !== undefined) current.backendDurationMs = stage_duration_ms;
      this.#renderPips();
      this.#renderStage();
      return;
    }

    const idx = STEP_ORDER.indexOf(stepId);
    for (const s of this.steps) {
      if (STEP_ORDER.indexOf(s.id) < idx && s.status !== "completed") s.status = "completed";
    }
    current.status = "running";
    current.startedAt = Date.now();
    if (message) current.message = message;

    const changed = this.stageKey !== stepId;
    this.stageKey = stepId;
    this.#renderPips();
    this.#renderStage();
    if (changed) this.#nextWord(true);
  }

  /** First streamed token: the model is writing. */
  handleTokenEvent() {
    if (!this.isVisible || this.isComplete) return;
    const synth = this.steps.find((s) => s.id === "synthesis");
    if (synth && synth.status === "pending") {
      for (const s of this.steps) if (s !== synth && s.status !== "completed") s.status = "completed";
      synth.status = "running";
      synth.startedAt = Date.now();
      this.stageKey = "synthesis";
      this.#renderPips();
      this.#renderStage();
      this.#nextWord(true);
    }
  }

  /** SSE `done` event with final metrics. */
  handleDoneEvent(data) {
    this.backendMetrics = data || null;
    this.isComplete = true;
    for (const s of this.steps) s.status = "completed";
    if (data?.stage_latencies_ms) {
      for (const [key, ms] of Object.entries(data.stage_latencies_ms)) {
        const step = this.steps.find((s) => s.id === STEP_MAP[key]);
        if (step) step.backendDurationMs = ms;
      }
    }
    this.#stopLoops();
    this.#tick();
    this.glyphEl.textContent = "✓";
    this.wordEl.textContent = "Done";
    this.card.classList.add("is-done");
    this.#renderPips();
    const total = data?.latency_ms ?? data?.total_ms;
    this.stageEl.textContent = total ? `Answered in ${formatDuration(total)}` : "Answered";
  }

  handleError() {
    if (!this.isVisible) return;
    this.isComplete = true;
    this.#stopLoops();
    for (const s of this.steps) if (s.status === "running") s.status = "failed";
    this.glyphEl.textContent = "✕";
    this.wordEl.textContent = "That didn't work";
    this.card.classList.add("is-failed");
    this.#renderPips();
  }

  hide() {
    if (!this.isVisible) return;
    this.card.classList.remove("visible");
    clearTimeout(this.hideTimer);
    this.hideTimer = setTimeout(() => {
      this.card.hidden = true;
      if (this.host) this.card.remove();
      this.isVisible = false;
      this.#stopLoops();
      const cb = this.onCompleteCallback;
      this.onCompleteCallback = null;
      cb?.();
    }, 260);
  }

  setOnComplete(callback) {
    this.onCompleteCallback = callback;
  }

  /* ── rendering ─────────────────────────────────────────────────────────── */

  #setTicker(ticker) {
    this.currentTicker = ticker || null;
    this.tickerEl.textContent = ticker || "";
    this.tickerEl.hidden = !ticker;
  }

  #renderPips() {
    clear(this.pipsEl);
    for (const s of this.steps) {
      this.pipsEl.append(el("span", { class: `thinking__pip is-${s.status}`, title: s.label }));
    }
  }

  #renderStage() {
    const running = this.steps.find((s) => s.status === "running");
    const step = running || [...this.steps].reverse().find((s) => s.status === "completed");
    if (!step) {
      this.stageEl.textContent = "Starting…";
      return;
    }
    const msg = step.message ? ` · ${step.message}` : "";
    this.stageEl.textContent = `${step.label}${msg}`;
  }

  #nextWord(immediate = false) {
    const pool = [...(WORDS[this.stageKey] || []), ...WORDS.general];
    // Stage words twice as likely as the general ones.
    const weighted = [...(WORDS[this.stageKey] || []), ...pool];
    let word = this.lastWord;
    for (let i = 0; i < 6 && word === this.lastWord; i++) {
      word = weighted[Math.floor(Math.random() * weighted.length)];
    }
    this.lastWord = word;
    const text = `${word}…`;

    if (immediate || reducedMotion()) {
      this.wordEl.textContent = text;
      return;
    }
    this.wordEl.classList.add("is-swapping");
    setTimeout(() => {
      this.wordEl.textContent = text;
      this.wordEl.classList.remove("is-swapping");
    }, 160);
  }

  #tick() {
    const s = (Date.now() - this.startTime) / 1000;
    this.timeEl.textContent = s < 60 ? `${s.toFixed(1)}s` : `${Math.floor(s / 60)}m ${Math.floor(s % 60)}s`;
  }

  #startLoops() {
    this.#stopLoops();
    this.#tick();
    this.timerInterval = setInterval(() => this.#tick(), 100);
    this.wordInterval = setInterval(() => this.#nextWord(), WORD_MS);
    if (!reducedMotion()) {
      this.glyphInterval = setInterval(() => {
        this.glyphIndex = (this.glyphIndex + 1) % GLYPHS.length;
        this.glyphEl.textContent = GLYPHS[this.glyphIndex];
      }, GLYPH_MS);
    }
  }

  #stopLoops() {
    clearInterval(this.timerInterval);
    clearInterval(this.wordInterval);
    clearInterval(this.glyphInterval);
    this.timerInterval = this.wordInterval = this.glyphInterval = null;
  }
}
