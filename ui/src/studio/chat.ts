/* The studio's chat thread.
 *
 * Each question is a turn: the question as a bubble on the right, then the
 * answer under it. While the answer is being worked on, the working line
 * (executionCard.js, inline mode) sits *below* the answer text, so streamed
 * words appear above it the way a terminal assistant prints.
 *
 * Grading is not simplified away. Every answer is rendered by AnswerView, the
 * same renderer the answer and provenance pages use: violations, the verdict
 * and gap notices stay in the reading path. Sources, provenance and trace move
 * from global tabs to small buttons under each answer, so an old answer keeps
 * its own evidence instead of being overwritten by the next one.
 */

import { AnswerView } from "./answer.js";
import { ThinkingView } from "./thinking.js";
import { el, clear, toast } from "./util.js";

/* The sources live under the answer itself (logo cards), so they are not a
 * detail panel any more. */
const DETAILS = [
  ["provenance", "Provenance", "Every sentence, and the rule that judged it"],
  ["trace", "Trace", "How the answer was retrieved: route, entities, citations"],
];

export class ChatView {
  current: any;
  handlers: any;
  scroller: any;
  stickToBottom: any;
  suggestions: any;
  thread: any;
  welcome: any;
  /**
   * @param {HTMLElement} scroller  the scrolling thread container
   * @param {{onCite: (id: string) => void, onPick: (q: string) => void}} handlers
   */
  constructor(scroller, handlers = {}) {
    this.scroller = scroller;
    this.handlers = handlers;
    this.thread = el("div", { class: "thread" });
    this.welcome = el("div", { class: "welcome" });
    this.scroller.append(this.welcome, this.thread);
    this.current = null;
    this.suggestions = [];
    this.stickToBottom = true;
    this.scroller.addEventListener("scroll", () => {
      const gap = this.scroller.scrollHeight - this.scroller.scrollTop - this.scroller.clientHeight;
      this.stickToBottom = gap < 80;
    });
  }

  /* ── empty state ─────────────────────────────────────────────────────── */

  setSuggestions(questions) {
    this.suggestions = questions.slice(0, 4);
    this.#renderWelcome();
  }

  empty() {
    clear(this.thread);
    this.current = null;
    this.#renderWelcome();
  }

  #renderWelcome() {
    const hasTurns = this.thread.childElementCount > 0;
    this.welcome.hidden = hasTurns;
    if (hasTurns) return;
    clear(this.welcome).append(
      el("h2", { class: "welcome__title", text: "What do you want to know?" }),
      el("p", {
        class: "welcome__sub",
        text: "Ask about a company's SEC filings. Every answer cites the facts it used, and they light up in the graph.",
      }),
      el("div", { class: "welcome__grid" }, this.suggestions.map((q) => el("button", {
        type: "button",
        class: "suggestion",
        text: q,
        onclick: () => this.handlers.onPick?.(q),
      }))),
    );
  }

  /* ── a turn ──────────────────────────────────────────────────────────── */

  /** Start a new turn for `question`. Returns nothing; later calls act on it. */
  pending(question) {
    const answerHost = el("div", { class: "msg__answer" });
    const working = el("div", { class: "msg__working" });
    const panels = {
      answer: answerHost,
      sources: el("div", { class: "msg__detail", hidden: true }),
      provenance: el("div", { class: "msg__detail", hidden: true }),
      trace: el("div", { class: "msg__detail", hidden: true }),
    };
    const counts = { sources: el("span", { class: "msg__n" }), provenance: el("span", { class: "msg__n" }) };
    const actions = el("div", { class: "msg__actions", hidden: true });
    const meta = el("span", { class: "msg__meta" });

    const view = new AnswerView({
      onCite: this.handlers.onCite, onPick: this.handlers.onPick, panels, counts, compact: true,
    });

    const turn = el("article", { class: "turn" }, [
      el("div", { class: "msg msg--user" }, [el("div", { class: "bubble", text: question })]),
      el("div", { class: "msg msg--bot" }, [
        working,
        answerHost,
        actions,
        panels.provenance,
        panels.trace,
      ]),
    ]);

    const t = { turn, view, panels, counts, actions, meta, working, question, text: "", open: null };
    this.#buildActions(t);
    this.current = t;
    this.thread.append(turn);
    this.welcome.hidden = true;
    this.stickToBottom = true;
    this.#scroll(true);
  }

  /** Where the working indicator for the current turn is mounted. */
  workingSlot() {
    return this.current?.working || null;
  }

  appendStream(text) {
    if (!this.current) return;
    this.current.text = text;
    this.current.view.appendStream(text);
    // AnswerView only writes into an existing .prose; make sure one exists.
    if (!this.current.panels.answer.querySelector(".prose")) {
      this.current.view.pending(this.current.question, text);
    }
    this.#scroll();
  }

  /** Suggestions that arrived after the answer: shown under the latest turn. */
  showFollowups(res) {
    this.current?.view.showFollowups(res);
    this.#scroll();
  }

  render(res) {
    if (!this.current) this.pending(res.question || "");
    const t = this.current;
    t.text = res.text || res.answer || "";
    t.view.render(res);
    // A replayed turn (chat history) has no live panel; rebuild it, folded.
    if (!t.working.firstChild) ThinkingView.fromResult(t.working, { question: t.question, ...res });

    const seconds = res.elapsed_sec ?? (res.latency_ms ? res.latency_ms / 1000 : null);
    t.meta.textContent = seconds ? `${seconds.toFixed(1)}s` : "";
    t.actions.hidden = false;
    this.#scroll();
  }

  error(message) {
    if (!this.current) this.pending("");
    const t = this.current;
    t.view.error(message === "cancelled" ? "Stopped." : message);
    t.actions.hidden = true;
    this.#scroll();
  }

  /** Open one detail panel (sources/provenance/trace) on the latest answer. */
  openDetail(name) {
    if (!this.current) return;
    if (name === "sources") {
      const foot = this.current.panels.answer.querySelector(".srcfoot");
      if (foot) foot.open = true;
      foot?.scrollIntoView({ block: "nearest", behavior: "smooth" });
      return;
    }
    this.#toggle(this.current, name, true);
  }

  latestText() {
    return this.current?.text || "";
  }

  /* ── helpers ─────────────────────────────────────────────────────────── */

  #buildActions(t) {
    for (const [name, label, hint] of DETAILS) {
      const btn = el("button", { type: "button", class: "msg__btn msg__btn--detail", "data-detail": name, "aria-expanded": "false", title: hint }, [
        label,
        t.counts[name] || null,
      ]);
      btn.addEventListener("click", () => this.#toggle(t, name));
      t.actions.append(btn);
    }
    const copy = el("button", { type: "button", class: "msg__btn msg__btn--icon", title: "Copy answer", "aria-label": "Copy answer", html: ICON_COPY });
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(t.text);
        toast("copied", "ok");
      } catch {
        toast("the browser blocked clipboard access", "bad");
      }
    });
    t.actions.append(copy, t.meta);
  }

  #toggle(t, name, forceOpen = false) {
    const next = !forceOpen && t.open === name ? null : name;
    t.open = next;
    for (const [key] of DETAILS) t.panels[key].hidden = key !== next;
    for (const btn of t.actions.querySelectorAll("[data-detail]")) {
      btn.setAttribute("aria-expanded", btn.dataset.detail === next ? "true" : "false");
    }
    if (next) t.panels[next].scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  #scroll(force = false) {
    if (!force && !this.stickToBottom) return;
    requestAnimationFrame(() => { this.scroller.scrollTop = this.scroller.scrollHeight; });
  }
}

const ICON_COPY = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>`;
