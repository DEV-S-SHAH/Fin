/* The pipeline timeline above each answer.
 *
 * Each stage is a numbered step on a vertical rail -- its name, what it
 * worked on, how long it took -- and what it found is laid out under it:
 *
 *   ● Analyzed in 5.6s
 *   ① Route       "How does Apple's revenue break down…"        1ms
 *      [KNOWN] AAPL (Apple Inc)
 *   ② Retrieve    AAPL's filings in the knowledge graph        70ms
 *      Fact resolver: no exact reported figure answers this …
 *      40 entities │ 46 relationships │ 40 evidence lines
 *      ▸ 40 evidence lines · 36 stated, 4 derived
 *   ③ Synthesize  answer from the evidence
 *      Model  nvidia/nemotron… [nvidia]  17,999 characters of evidence
 *   ④ Verify      every figure against its citation
 *      SUPPORTED · 12 citations · stated 9, derived 3
 *
 * Nothing here is invented: steps are the server's stage events, the lines
 * under them are its `detail` events (what routing matched, what the graph returned, which
 * model wrote the answer, why a step failed), durations are its measurements,
 * and the reasoning is the model's own text. Pacing only decides how fast they
 * appear.
 *
 * Interface (driven by app.js): show / handleStatusEvent / handleDetail /
 * handleReasoning / handleTokenEvent (returns a promise: resolve = "the answer
 * may start") / handleDoneEvent / handleError / hide.
 * ThinkingView.fromResult rebuilds a finished transcript from a stored result.
 */

import { el, clear } from "./util.js";

const TITLES = {
  routing: "Understanding the question",
  fetching: "Fetching the latest filing from SEC EDGAR",
  extraction: "Extracting facts from the filing",
  stitching: "Adding the new facts to the graph",
  traversal: "Searching the knowledge graph",
  synthesis: "Writing the answer from the evidence",
  grading: "Checking every figure against its citation",
};

/** The same tasks, once the question has named its company. */
const TICKER_TITLES = {
  fetching: (t) => `Fetching ${t}'s latest filing from SEC EDGAR`,
  traversal: (t) => `Searching ${t}'s filings in the knowledge graph`,
};

/** A question answered directly never reaches the graph; its tasks say so. */
const GENERAL_TITLES = {
  routing: "Understanding the question",
  synthesis: "Answering directly, no graph search needed",
};

/** Mirrors the server's ROUTE_PLAN; the server's own `stages` list wins. */
const ROUTE_PLAN = {
  GENERAL: ["routing", "synthesis"],
  KNOWN: ["routing", "traversal", "synthesis"],
  COLD_START: ["routing", "fetching", "extraction", "stitching", "traversal", "synthesis"],
};

/** The tasks this run will work through, in order. */
export function planFor(route, stages?) {
  if (Array.isArray(stages) && stages.length) return stages.slice();
  return (ROUTE_PLAN[route] || ROUTE_PLAN.KNOWN).slice();
}

/** A task's title, naming the issuer once routing has resolved it. */
export function taskTitle(key, { ticker, route }: any = {}) {
  if (route === "GENERAL" && GENERAL_TITLES[key]) return GENERAL_TITLES[key];
  if (ticker && TICKER_TITLES[key]) return TICKER_TITLES[key](ticker);
  return TITLES[key] || key;
}

/** A stage as a tool call: `{name, args}`, e.g. Search("AAPL's filings…"). */
export function toolCall(key, { ticker, route, question }: any = {}) {
  switch (key) {
    case "routing": return { name: "Route", args: questionGist(question) || "the question" };
    case "fetching": return { name: "Fetch", args: ticker ? `SEC EDGAR · ${ticker}'s latest filing` : "SEC EDGAR" };
    case "extraction": return { name: "Extract", args: "facts quoted from the filing" };
    case "stitching": return { name: "Stitch", args: "new facts onto the graph" };
    case "traversal": return { name: "Search", args: ticker ? `${ticker}'s filings in the knowledge graph` : "the knowledge graph" };
    case "synthesis": return route === "GENERAL"
      ? { name: "Answer", args: "directly, no graph search needed" }
      : { name: "Write", args: "answer from the evidence" };
    case "grading": return route === "GENERAL"
      ? { name: "Grade", args: "how each sentence is sourced" }
      : { name: "Grade", args: "every figure against its citation" };
    default: return { name: key, args: "" };
  }
}

const GIST_MAX = 80;
/** The question as one quoted line, for the first task's detail. */
export function questionGist(question) {
  const flat = String(question ?? "").replace(/\s+/g, " ").trim();
  if (!flat) return "";
  const cut = flat.length > GIST_MAX - 2 ? `${flat.slice(0, GIST_MAX - 3).trimEnd()}…` : flat;
  return `“${cut}”`;
}

/** A stage's display name in the pipeline timeline. */
const STEP_LABELS = {
  routing: "Route",
  fetching: "SEC EDGAR",
  extraction: "Extract",
  stitching: "Stitch",
  traversal: "Retrieve",
  synthesis: "Synthesize",
  grading: "Verify",
};

const ROUTES = new Set(["KNOWN", "COLD_START", "AMBIGUOUS", "GENERAL"]);

/** Classify one non-evidence server `detail` line so it can be laid out, not
 *  just printed (evidence lines go through parseEvidenceLine). Presentation
 *  only: the text is the server's, split, never rewritten. */
export function parseLine(raw) {
  const text = String(raw ?? "").trim();
  let m = text.match(/^([A-Z_]+)\s+·\s+(.+)$/);
  if (m && ROUTES.has(m[1])) return { kind: "route", route: m[1], text: m[2] };
  const parts = text.split(" · ");
  const nums = parts.map((p) => p.match(/^([\d,.]+)\s+(.+)$/));
  if (parts.length > 1 && nums.every(Boolean)) {
    return { kind: "stats", stats: nums.map((n) => ({ value: n[1], label: n[2] })) };
  }
  m = text.match(/^Model:\s+(\S+)(?:\s+\(([^)]*)\))?(?:\s+·\s+(.+))?$/);
  if (m) return { kind: "model", model: m[1], provider: m[2] || "", note: m[3] || "" };
  if (/^Stopped at the length limit\b/.test(text)) return { kind: "truncated", text };
  m = text.match(/^…\s*(\+\d+ more .+)$/);
  if (m) return { kind: "more", text: m[1] };
  return { kind: "text", text };
}

const EVIDENCE_LINE = /^\[(E\d+)\]\s+([A-Z]+)\s+·\s+(.*)$/s;

/** A server evidence line, "[E5] STATED · Title — fact  ⟵ source", as parts;
 *  `null` for any other line. The server may clip a line, so the fact and
 *  the source are each optional. */
export function parseEvidenceLine(line) {
  const m = String(line ?? "").match(EVIDENCE_LINE);
  if (!m) return null;
  const [, tag, provenance, rest] = m;
  const arrow = rest.indexOf("⟵");
  const body = (arrow >= 0 ? rest.slice(0, arrow) : rest).trim();
  const source = arrow >= 0 ? rest.slice(arrow + 1).trim() : "";
  const dash = body.indexOf(" — ");
  return {
    tag,
    provenance,
    title: (dash >= 0 ? body.slice(0, dash) : body).trim(),
    fact: dash >= 0 ? body.slice(dash + 3).trim() : "",
    source,
  };
}

/** Whether the timeline folds once the answer is in. A clean run folds (the
 *  answer is what the reader came for); anything that needs a second look --
 *  a failure, a refusal, an answer cut at the length limit -- stays open. */
export function foldsOnDone(result: any = {}, { truncated = false } = {}) {
  if (result.status === "error" || result.status === "retry") return false;
  if (result.verdict === "REFUSED") return false;
  return !truncated;
}

/** "2/3" — tasks ticked off out of tasks planned. */
export function progressText(done, total) {
  return total > 0 ? `${done}/${total}` : "";
}

/** A step stays on screen at least this long before the next one appears. */
const STEP_MIN_MS = 350;
/** The reasoning types out in about this long, whatever its length. */
const TYPE_MIN_MS = 500;
const TYPE_MAX_MS = 2200;
/** Output lines kept under one step; the rest is summarised. */
const MAX_LINES = 8;

const reducedMotion = () => {
  try { return window.matchMedia("(prefers-reduced-motion: reduce)").matches; } catch { return false; }
};

const fmtMs = (ms) => {
  if (ms === null || ms === undefined || Number.isNaN(+ms)) return "";
  const n = +ms;
  return n < 1000 ? `${Math.max(1, Math.round(n))}ms` : `${(n / 1000).toFixed(1)}s`;
};

/** The server reports `routing_ms`; older payloads used the bare stage name. */
const latencyOf = (lat, key) => lat?.[`${key}_ms`] ?? lat?.[key];

export class ThinkingView {
  active: any;
  activeSince: any;
  body: any;
  cancelled: any;
  chain: any;
  flow: any;
  head: any;
  instant: any;
  label: any;
  list: any;
  now: any;
  pendingProgress: any;
  question: any;
  reasoningShown: any;
  replay: any;
  root: any;
  route: any;
  settled: any;
  slot: any;
  star: any;
  started: any;
  steps: any;
  thoughtMs: any;
  tick: any;
  ticker: any;
  time: any;
  truncated: any;
  /** @param {HTMLElement|null} slot  where the panel is mounted (one per turn) */
  constructor(slot, { instant = false } = {}) {
    this.slot = slot;
    this.instant = instant || reducedMotion();
    this.replay = instant;
    this.steps = new Map();
    this.active = null;
    this.activeSince = 0;
    this.started = 0;
    this.thoughtMs = null;
    this.settled = false;
    this.cancelled = false;
    this.tick = null;
    this.root = null;
    this.chain = Promise.resolve();
  }

  /** A finished, folded transcript rebuilt from a stored result (chat history). */
  static fromResult(slot, result) {
    const view = new ThinkingView(slot, { instant: true });
    view.show(result?.question || "", result?.route || "KNOWN", result?.ticker || null);
    for (const key of planFor(result?.route || "KNOWN")) view.handleStatusEvent({ step: key });
    if (result?.reasoning) view.handleReasoning(result.reasoning, result.rag_model);
    view.handleTokenEvent();
    view.handleDoneEvent(result || {});
    return view;
  }

  /* ── public interface ────────────────────────────────────────────────── */

  show(question = "", route = "KNOWN", ticker = null) {
    if (!this.slot) return;
    this.started = performance.now();
    this.ticker = ticker;
    this.route = route;
    this.question = question;

    this.star = el("span", { class: "pt-status", "aria-hidden": "true" });
    this.label = el("span", { class: "think__label", text: "Analyzing" });
    this.now = el("span", { class: "think__now" });
    this.time = el("span", { class: "think__time" });
    this.head = el("button", {
      type: "button",
      class: "think__head",
      "aria-expanded": "true",
      onclick: () => this.#toggle(),
    }, [
      this.star,
      this.label,
      this.time,
      this.now,
      el("span", { class: "think__chev", "aria-hidden": "true", html: ICON_CHEVRON }),
    ]);
    this.list = el("ol", { class: "pt-steps" });
    this.flow = el("details", { class: "pt-flow", hidden: true });
    this.body = el("div", { class: "think__body" }, [this.list, this.flow]);
    this.root = el("section", {
      class: "think pt is-running is-open",
      "aria-label": "How this answer was produced",
      "aria-live": "polite",
    }, [this.head, this.body]);
    clear(this.slot).append(this.root);

    if (!this.instant) {
      this.tick = setInterval(() => {
        if (!this.settled) this.time.textContent = `${((performance.now() - this.started) / 1000).toFixed(1)}s`;
      }, 100);
    }
    for (const key of planFor(route)) this.#step(key, "pending");
    this.#queue(() => this.#activate("routing"));
  }

  handleStatusEvent(data: any = {}) {
    if (!this.root) return;
    const step = data.step;
    if (step === "start") {
      if (Array.isArray(data.stages)) this.#setPlan(planFor(this.route, data.stages));
      if (data.route && data.route !== this.route) this.#reroute(data.route);
      if (data.ticker) this.#queue(() => this.#retitle(data.ticker));
      return;
    }
    if (!step) return;
    if (step === "ambiguous") {
      this.#queue(() => this.#lines("routing", ["Several companies match this question. Pick one below"]));
      return;
    }
    if (step === "fallback") {
      this.#queue(() => this.#lines("synthesis", [data.message || "Falling back to a simpler answer"], "warn"));
      return;
    }
    if (data.stage_complete) {
      // The server says this task ran: start it (if its start event never
      // came) so it is ticked off in turn, not left pending.
      this.#queue(async () => {
        await this.#activate(step);
        this.#finishStep(step, data.stage_duration_ms);
      });
    } else {
      this.#queue(() => this.#activate(step));
    }
  }

  /** What a stage found: lines under its tool call. */
  handleDetail(data: any = {}) {
    if (!this.root || !data.step) return;
    if (typeof data.progress === "string") {
      // Not queued behind the pacing: a live counter is only worth showing now.
      const step = this.steps.get(data.step);
      if (step && step.state === "active") this.#live(step, data.progress);
      // The step's start is still queued behind the pacing: keep the latest
      // count and show it the moment the step starts, rather than drop it.
      else if (!step || step.state === "pending") this.pendingProgress = { key: data.step, text: data.progress };
      return;
    }
    if (!Array.isArray(data.lines)) return;
    this.#queue(async () => {
      await this.#activate(data.step);
      this.#lines(data.step, data.lines);
    });
  }

  /** The model's reasoning, typed under the Write step before the answer starts. */
  handleReasoning(text, model = "") {
    if (!this.root || !text) return;
    this.#queue(async () => {
      await this.#activate("synthesis");
      this.reasoningShown = true;
      const step = this.#step("synthesis");
      const body = el("div", { class: "pt-reasoning__text" });
      const caret = el("span", { class: "think__caret", "aria-hidden": "true" });
      step.out.insertBefore(reasoningBlock(model, body), step.liveEl || null);
      this.now.textContent = "· reasoning";
      await this.#type(body, caret, String(text).trim());
    });
  }

  /** The answer is about to stream. Resolves once the transcript has caught
   *  up, so the reply appears after the steps that produced it. */
  handleTokenEvent() {
    if (!this.root) return Promise.resolve();
    return this.#queue(() => this.#activate("synthesis"));
  }

  handleDoneEvent(result: any = {}) {
    if (!this.root) return;
    this.#queue(async () => {
      const lat = result.stage_latencies_ms || {};
      const failed = result.status === "error";
      // SEC EDGAR missed the budget: the fetch stopped, and a background
      // warm-up means asking again will be answered from the cached filing.
      const retry = result.status === "retry";
      if (result.route && result.route !== this.route) this.#reroute(result.route);
      if (result.ticker) this.#retitle(result.ticker);

      // A replayed turn has no live detail events: rebuild the essentials
      // from the stored result instead, so history reads the same way.
      if (result.ticker && !this.#hasLines("routing")) {
        this.#lines("routing", [`${result.route || "KNOWN"} · ${result.ticker}`]);
      }
      if (result.context_entities !== undefined && !this.#hasLines("traversal") && this.steps.has("traversal")) {
        this.#lines("traversal", [`${result.context_entities} entities · ${result.context_edges ?? 0} relationships`]);
      }
      if (result.rag_model && !this.#hasLines("synthesis")) this.#lines("synthesis", [`Model: ${result.rag_model}`]);

      for (const [key, step] of this.steps) {
        if (failed && key === "synthesis") {
          this.#failStep(key);
          this.#lines(key, [result.error || result.text || "the model call failed"], "bad");
        } else if (retry && key === "fetching") {
          this.#failStep(key);
          if (!this.#hasLines(key)) this.#lines(key, [result.error || "SEC EDGAR did not answer in time"], "warn");
        } else if (step.state === "pending") this.#setState(step, "skipped");
        else this.#finishStep(key, latencyOf(lat, key));
      }

      if (result.verdict && !failed) {
        await this.#activate("grading");
        const cited = (result.used_tags || []).length;
        const mix = Object.entries(result.provenance_mix || {})
          .map(([k, v]) => `${k.toLowerCase()} ${v}`).join(", ");
        this.#lines("grading", [
          `${result.verdict}${result.route === "GENERAL" ? " · general knowledge, no filing cited" : ` · ${cited} citation${cited === 1 ? "" : "s"}`}${mix ? ` · ${mix}` : ""}`,
          ...(result.violations || []),
        ], result.verdict === "REFUSED" ? "bad" : result.verdict === "SUPPORTED" ? "ok" : "");
        this.#finishStep("grading");
      }

      if (result.reasoning && !this.reasoningShown && this.steps.has("synthesis")) {
        this.reasoningShown = true;
        this.#step("synthesis").out.append(reasoningBlock(
          result.rag_model,
          el("div", { class: "pt-reasoning__text", text: String(result.reasoning).trim() }),
        ));
      }
      if (result.flow) {
        clear(this.flow).append(
          el("summary", { text: "Retrieval path" }),
          el("pre", { class: "think__pre", text: result.flow }),
        );
        this.flow.hidden = false;
      }

      const total = latencyOf(lat, "total") ?? result.latency_ms ?? null;
      if (failed || retry) this.#settle("Stopped", total, { open: true });
      // Folded once a clean answer is in ("Analyzed in 6.2s" reopens it on a
      // click); a refusal or a cut-off answer stays open.
      else this.#settle("Thought", total, { open: !foldsOnDone(result, { truncated: this.truncated }) });
    });
  }

  handleError() {
    if (!this.root) return;
    // Not queued: a failure is shown at once, whatever was still pacing.
    this.cancelled = true;
    const ran = [...this.steps.keys()].filter((k) => this.steps.get(k).state !== "pending");
    const culprit = this.active || ran[ran.length - 1];
    if (culprit) this.#failStep(culprit);
    this.#settle("Stopped", null, { open: true, force: true });
  }

  /** Kept for the old card's interface; the transcript stays in the turn. */
  hide() {}

  /* ── internals ───────────────────────────────────────────────────────── */

  #queue(fn) {
    this.chain = this.chain.then(() => (this.cancelled ? undefined : fn())).catch((error) => {
      console.error("thinking panel", error);
    });
    return this.chain;
  }

  #sleep(ms) {
    return this.instant || ms <= 0 ? Promise.resolve() : new Promise((r) => setTimeout(r, ms));
  }

  #ctx() {
    return { ticker: this.ticker, route: this.route, question: this.question };
  }

  #step(key, state = "active") {
    let step = this.steps.get(key);
    if (step) return step;
    const call = toolCall(key, this.#ctx());
    const name = el("span", { class: "pt-name", text: STEP_LABELS[key] || call.name });
    const args = el("span", { class: "pt-args", text: call.args });
    const time = el("span", { class: "pt-dur" });
    const out = el("div", { class: "pt-out" });
    const li = el("li", { class: "pt-step", "data-state": state, title: taskTitle(key, this.#ctx()) }, [
      el("span", { class: "pt-marker", "aria-hidden": "true" }),
      el("div", { class: "pt-main" }, [
        el("div", { class: "pt-call" }, [el("span", { class: "pt-sig" }, [name, args]), time]),
        out,
      ]),
    ]);
    step = { key, li, name, args, time, out, state, lines: 0 };
    this.steps.set(key, step);
    this.list.append(li);
    return step;
  }

  /** List every planned task as pending, in plan order; started ones keep their place. */
  #setPlan(keys) {
    for (const key of keys) this.#step(key, "pending");
    const order = [...new Set([...keys, ...this.steps.keys()])];
    for (const key of order) this.list.append(this.steps.get(key).li);
  }

  /** The server decided a different route than the probe guessed. */
  #reroute(route) {
    this.route = route;
    for (const [key, step] of this.steps) {
      if (step.state === "pending" && !planFor(route).includes(key)) {
        step.li.remove();
        this.steps.delete(key);
      }
    }
    this.#setPlan(planFor(route));
    this.#retitle(this.ticker, true);
  }

  /** Name the issuer in each call's argument once it is known. */
  #retitle(ticker, force = false) {
    if (!force && (!ticker || ticker === this.ticker)) return;
    if (ticker) this.ticker = ticker;
    for (const [key, step] of this.steps) {
      const call = toolCall(key, this.#ctx());
      step.name.textContent = STEP_LABELS[key] || call.name;
      step.args.textContent = call.args;
      step.li.title = taskTitle(key, this.#ctx());
    }
  }

  #setState(step, state) {
    step.state = state;
    step.li.dataset.state = state;
  }

  /** Start a task (once), after the previous one has had its turn. */
  async #activate(key) {
    const existing = this.steps.get(key);
    if (existing && existing.state !== "active" && existing.state !== "pending") return;
    if (!existing || existing.state === "pending") {
      if (this.active && this.active !== key) {
        await this.#sleep(STEP_MIN_MS - (performance.now() - this.activeSince));
        this.#finishStep(this.active);
      }
      this.#setState(this.#step(key), "active");
      this.active = key;
      this.activeSince = performance.now();
      if (this.pendingProgress?.key === key) {
        this.#live(this.steps.get(key), this.pendingProgress.text);
        this.pendingProgress = null;
      }
    }
    if (!this.settled) this.now.textContent = `· ${taskTitle(key, this.#ctx())}`;
  }

  #finishStep(key, ms?) {
    const step = this.steps.get(key);
    if (!step || step.state === "pending") return;
    if (step.state !== "failed") this.#setState(step, "done");
    this.#live(step, null);
    if (ms !== undefined && ms !== null && +ms > 0) step.time.textContent = fmtMs(ms);
    if (this.active === key) this.active = null;
  }

  #failStep(key) {
    this.#setState(this.steps.get(key) || this.#step(key), "failed");
  }

  #hasLines(key) {
    return (this.steps.get(key)?.lines || 0) > 0;
  }

  /** Lay out a stage's findings under it, each line by what it is. */
  #lines(key, lines, tone = "") {
    const step = this.steps.get(key) || this.#step(key, "done");
    for (const text of lines) {
      if (!text) continue;
      const ev = parseEvidenceLine(text);
      if (ev) { this.#evidence(step, ev); continue; }
      if (parseLine(text).kind === "truncated") this.truncated = true;
      const more = String(text).match(/^… \+(\d+) more evidence lines?$/);
      if (more && step.evidence) { this.#evidence(step, null, +more[1]); continue; }
      if (step.lines >= MAX_LINES) {
        if (!step.more) {
          step.more = el("div", { class: "pt-line pt-line--more" });
          step.out.append(step.more);
        }
        step.extra = (step.extra || 0) + 1;
        step.more.textContent = `+${step.extra} more line${step.extra === 1 ? "" : "s"}`;
        continue;
      }
      step.out.insertBefore(
        renderLine(parseLine(text), tone),
        step.more || step.liveEl || null,
      );
      step.lines += 1;
    }
  }

  /** One live status line under a running step ("writing · 42 words · 3.1s");
   *  `null` removes it. */
  #live(step, text) {
    if (text === null || text === undefined) {
      step.liveEl?.remove();
      step.liveEl = null;
      return;
    }
    if (!step.liveEl) {
      step.liveEl = el("div", { class: "pt-line pt-line--live" });
      step.out.append(step.liveEl);
    }
    step.liveEl.textContent = text;
    if (!this.settled) this.now.textContent = `· ${text}`;
  }

  /** Evidence lines fold behind one summary row per step:
   *  "▸ 40 evidence lines · 36 stated, 4 derived". */
  #evidence(step, ev, hidden = 0) {
    if (!step.evidence) {
      const summary = el("summary", { class: "pt-ev__sum" });
      const list = el("ol", { class: "pt-ev__list" });
      step.evidence = { box: el("details", { class: "pt-ev" }, [summary, list]), summary, list, n: 0, hidden: 0, mix: {} };
      step.out.insertBefore(step.evidence.box, step.more || step.liveEl || null);
    }
    const box = step.evidence;
    if (ev) {
      box.n += 1;
      box.mix[ev.provenance] = (box.mix[ev.provenance] || 0) + 1;
      box.list.append(el("li", { class: "pt-ev__row", title: [ev.title, ev.fact, ev.source].filter(Boolean).join("\n") }, [
        el("span", { class: "pt-ev__tag", text: ev.tag }),
        el("span", { class: `pt-prov pt-prov--${ev.provenance.toLowerCase()}`, text: ev.provenance }),
        el("span", { class: "pt-ev__title", text: ev.title }),
        ev.fact ? el("span", { class: "pt-ev__fact", text: ev.fact }) : null,
        ev.source ? el("span", { class: "pt-ev__src", text: ev.source }) : null,
      ].filter(Boolean)));
    }
    box.hidden += hidden;
    const total = box.n + box.hidden;
    const mix = Object.entries(box.mix).map(([k, v]) => `${v} ${k.toLowerCase()}`).join(", ");
    box.summary.textContent = `${total} evidence line${total === 1 ? "" : "s"}${mix ? ` · ${mix}` : ""}${box.hidden ? ` · first ${box.n} shown` : ""}`;
  }

  /** Type `text` into `host` in roughly constant total time. */
  async #type(host, caret, text) {
    if (this.instant) {
      host.textContent = text;
      return;
    }
    const total = Math.max(TYPE_MIN_MS, Math.min(TYPE_MAX_MS, text.length * 6));
    const started = performance.now();
    const node = document.createTextNode("");
    host.append(node, caret);
    await new Promise<void>((resolve) => {
      const frame = () => {
        if (this.cancelled) { node.data = text; return resolve(); }
        const shown = Math.min(text.length, Math.ceil(text.length * ((performance.now() - started) / total)));
        node.data = text.slice(0, shown);
        host.scrollTop = host.scrollHeight;
        if (shown >= text.length) return resolve();
        requestAnimationFrame(frame);
      };
      requestAnimationFrame(frame);
    });
    caret.remove();
  }

  #settle(word, totalMs = null, { open = false, force = false } = {}) {
    if (this.settled && !force && word === "Thought") return;
    this.settled = true;
    clearInterval(this.tick);
    this.tick = null;
    if (this.active && word !== "Stopped") this.#finishStep(this.active);
    if (this.thoughtMs === null || word === "Stopped") {
      this.thoughtMs = totalMs ?? (this.replay ? null : performance.now() - this.started);
    }
    this.root.classList.remove("is-running");
    this.root.classList.toggle("is-stopped", word === "Stopped");
    this.label.textContent = this.#settledLabel(word);
    this.now.textContent = "";
    this.time.textContent = "";
    this.#toggle(open);
  }

  /** "Analyzed in 1.9s", or "Stopped after 0.4s" when the run failed. */
  #settledLabel(word) {
    const time = this.thoughtMs ? fmtMs(this.thoughtMs) : "";
    if (word === "Stopped") return time ? `Stopped after ${time}` : "Stopped";
    return time ? `Analyzed in ${time}` : "Analysis";
  }

  #toggle(force?) {
    const open = typeof force === "boolean" ? force : !this.root.classList.contains("is-open");
    this.root.classList.toggle("is-open", open);
    this.head.setAttribute("aria-expanded", open ? "true" : "false");
  }
}

/** One parsed (non-evidence) detail line as DOM. */
function renderLine(p, tone = "") {
  const toned = (base) => `${base}${tone ? ` pt-line--${tone}` : ""}`;
  switch (p.kind) {
    case "route":
      return el("div", { class: toned("pt-line pt-line--route") }, [
        el("span", { class: `pt-badge pt-badge--${p.route.toLowerCase()}`, text: p.route.replace("_", " ") }),
        el("span", { text: p.text }),
      ]);
    case "stats":
      return el("div", { class: "pt-stats" }, p.stats.map((st) => el("div", { class: "pt-stat" }, [
        el("span", { class: "pt-stat__value", text: st.value }),
        el("span", { class: "pt-stat__label", text: st.label }),
      ])));
    case "model":
      return el("div", { class: "pt-line pt-line--model" }, [
        el("span", { class: "pt-key", text: "Model" }),
        el("code", { class: "pt-model", text: p.model }),
        p.provider ? el("span", { class: "pt-chip", text: p.provider }) : null,
        p.note ? el("span", { class: "pt-note", text: p.note }) : null,
      ]);
    case "more":
      return el("div", { class: "pt-line pt-line--more", text: p.text });
    case "truncated":
      return el("div", { class: "pt-line pt-line--warn", text: p.text });
    default:
      return el("div", { class: toned("pt-line"), text: p.text });
  }
}

/** The model's own reasoning, under its own heading. */
function reasoningBlock(model, body) {
  return el("details", { class: "pt-reasoning", open: true }, [
    el("summary", { text: `Model reasoning${model ? ` · ${model}` : ""}` }),
    body,
  ]);
}

const ICON_CHEVRON = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>`;
