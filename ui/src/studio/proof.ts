/* The details of one answer (sources, provenance, trace), shown over the graph panel.
 *
 * AnswerView builds what goes inside; this only owns the frame: opening,
 * closing, focus, and jumping to a cited line. The graph stays mounted under it,
 * so closing returns it exactly as it was.
 */

import { el, clear, rovingKeys } from "./util.js";

const ICON_CLOSE = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>`;

const TABS = [["sources", "Sources"], ["provenance", "Provenance"], ["trace", "Trace"]] as const;
export type ProofTab = (typeof TABS)[number][0];
export type ProofViews = Record<ProofTab, Node[]>;

export class ProofPanel {
  panes = {} as Record<ProofTab, HTMLElement>;
  tab: ProofTab = "sources";
  tabs = {} as Record<ProofTab, HTMLElement>;
  closeBtn: HTMLElement;
  covered: HTMLElement[] = [];
  handlers: any;
  host: HTMLElement;
  root: HTMLElement;
  trigger: HTMLElement | null = null;

  constructor(host: HTMLElement, handlers: { onOpen?: () => void; onClose?: () => void } = {}) {
    this.host = host;
    this.handlers = handlers;
    for (const [id, label] of TABS) {
      this.tabs[id] = el("button", {
        type: "button", class: "proof__tab", role: "tab", id: `proof-tab-${id}`, "aria-controls": `proof-pane-${id}`,
        "aria-selected": "false", text: label, onclick: () => this.select(id),
      });
      this.panes[id] = el("div", {
        class: "proof__body", role: "tabpanel", id: `proof-pane-${id}`, "aria-labelledby": `proof-tab-${id}`, hidden: true,
      });
    }
    this.closeBtn = el("button", {
      type: "button", class: "proof__close", "aria-label": "Close answer details", title: "Back to the graph (Esc)",
      html: ICON_CLOSE, onclick: () => this.close(),
    });
    this.root = el("aside", { class: "proof", "aria-label": "Answer details", hidden: true }, [
      el("header", { class: "proof__head" }, [
        el("div", { class: "proof__bar" }, [el("h2", { class: "proof__title", text: "Answer details" }), this.closeBtn]),
        el("div", { class: "proof__tabs", role: "tablist", "aria-label": "Answer details" }, Object.values(this.tabs)),
      ]),
      ...Object.values(this.panes),
    ]);
    rovingKeys(Object.values(this.tabs));
    host.append(this.root);
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !this.root.hidden) this.close();
    });
  }

  /** Show one answer's details on `tab`, at the quoted line `tag` if given. */
  show(views: () => ProofViews, trigger: HTMLElement, tab: ProofTab = "sources", tag = "") {
    if (this.trigger !== trigger || this.root.hidden) {
      this.trigger?.setAttribute("aria-expanded", "false");
      this.trigger = trigger;
      const content = views();
      for (const [id] of TABS) clear(this.panes[id]).append(...content[id]);
    }
    trigger.setAttribute("aria-expanded", "true");
    const opening = this.root.hidden;
    if (opening) {
      // The covered graph must not take keyboard focus.
      this.covered = ([...this.host.children] as HTMLElement[]).filter((c) => c !== this.root && !c.inert);
      for (const node of this.covered) node.inert = true;
      this.root.hidden = false;
      this.handlers.onOpen?.();
    }
    this.select(tab);
    if (tag) this.jump(tag);
    else this.closeBtn.focus({ preventScroll: true });
  }

  select(tab: ProofTab) {
    this.tab = tab;
    for (const [id] of TABS) {
      this.tabs[id].setAttribute("aria-selected", String(id === tab));
      this.tabs[id].tabIndex = id === tab ? 0 : -1;
      this.panes[id].hidden = id !== tab;
    }
    this.root.scrollTop = 0;
  }

  /** A button under an answer opens its tab, and closes the panel when pressed again. */
  toggle(views: () => ProofViews, trigger: HTMLElement, tab: ProofTab = "sources") {
    if (!this.root.hidden && this.trigger === trigger && this.tab === tab) this.close();
    else this.show(views, trigger, tab);
  }

  /** Go to the quoted line for `tag` on the Sources tab and mark it. */
  jump(tag: string): boolean {
    const line = this.root.querySelector<HTMLElement>(`[data-evidence="${CSS.escape(tag)}"]`);
    if (!line) return false;
    this.select("sources");
    this.root.querySelector(".proofev.is-on")?.classList.remove("is-on");
    line.classList.add("is-on");
    line.focus({ preventScroll: true });
    line.scrollIntoView({ block: "center" });
    return true;
  }

  /** `restore` is false when something else is about to take the screen. */
  close({ restore = true } = {}) {
    if (this.root.hidden) return;
    this.root.hidden = true;
    for (const node of this.covered) node.inert = false;
    this.covered = [];
    this.trigger?.setAttribute("aria-expanded", "false");
    if (!restore) return;
    this.handlers.onClose?.();
    if (this.trigger?.isConnected) this.trigger.focus({ preventScroll: true });
  }
}
