/* Chat history — the far-left column: search, spaces, and the chat list.
 *
 * A conversation is { id, title, updatedAt, spaceId?, turns: [{ question, result }] },
 * where `result` is the same object the chat rendered, so reopening a chat
 * replays it through the same renderer and its citations and grading come back
 * exactly as they were.
 *
 * A space is { id, name, color, createdAt, collapsed? }: a named group of
 * chats. A chat belongs to at most one space; deleting a space returns its
 * chats to the main list rather than deleting them.
 *
 * Storage goes through one adapter (`localStore` below), which keeps both in
 * this browser's localStorage. A server-backed store only has to provide the
 * same four methods and be passed as `new ChatHistory(host, handlers, store)`.
 * The page works the same when storage is unavailable (private mode, blocked
 * site data): the lists are simply empty and nothing is kept.
 */

import { el, clear, toast, rovingKeys } from "./util.js";

const CHATS_KEY = "ui2.chats";
const SPACES_KEY = "ui2.spaces";
const MAX_CHATS = 40;
const TITLE_CHARS = 120;
const SNIPPET_BEFORE = 36;
const SNIPPET_AFTER = 64;
/** Space colours, in the order new spaces take them. */
export const SPACE_COLORS = ["#F36712", "#FFAB72", "#EA3943", "#F28B91", "#EDEDEF", "#8A8A8E"];
const COLOR_NAMES = ["Orange", "Peach", "Red", "Pink", "White", "Grey"];

/* ── storage adapter (swap for the backend) ──────────────────────────────── */

function readList(key, valid) {
  try {
    const raw = localStorage.getItem(key);
    const list = raw ? JSON.parse(raw) : [];
    return Array.isArray(list) ? list.filter(valid) : [];
  } catch {
    return [];
  }
}

/** Write the list, dropping the oldest entries until it fits the storage quota. */
function writeList(key, list, max = Infinity) {
  let keep = list.slice(0, max);
  while (keep.length) {
    try {
      localStorage.setItem(key, JSON.stringify(keep));
      return keep;
    } catch {
      keep = keep.slice(0, -1);
    }
  }
  try { localStorage.removeItem(key); } catch { /* storage unavailable */ }
  return keep;
}

export const localStore = {
  loadChats: () => readList(CHATS_KEY, (c) => c && c.id && Array.isArray(c.turns)),
  /** Returns the chats actually kept (the oldest may be dropped to fit). */
  saveChats: (chats) => writeList(CHATS_KEY, chats, MAX_CHATS),
  // A folder saved under an earlier palette takes a current colour.
  loadSpaces: () => readList(SPACES_KEY, (s) => s && s.id && typeof s.name === "string")
    .map((s, i) => (SPACE_COLORS.includes(s.color) ? s : { ...s, color: SPACE_COLORS[i % SPACE_COLORS.length] })),
  saveSpaces: (spaces) => writeList(SPACES_KEY, spaces),
};

/* ── pure helpers ────────────────────────────────────────────────────────── */

function newId(prefix = "c") {
  try { return crypto.randomUUID(); } catch { return `${prefix}${Date.now()}${Math.random().toString(16).slice(2)}`; }
}

const flat = (text) => String(text ?? "").replace(/\s+/g, " ").trim();

/** The searchable fields of a chat, in rank order. */
function fieldsOf(chat) {
  const out = [{ field: "title", text: flat(chat.title) }];
  for (const turn of chat.turns || []) out.push({ field: "question", text: flat(turn.question) });
  for (const turn of chat.turns || []) {
    const text = flat(turn.result?.text || turn.result?.answer || "");
    if (text) out.push({ field: "answer", text });
  }
  return out;
}

const FIELD_RANK = { title: 0, question: 1, answer: 2 };

/** A chat as Markdown: its title, then each question and its answer. */
export function chatToMarkdown(chat) {
  const parts = [`# ${flat(chat.title) || "Untitled chat"}`];
  for (const turn of chat.turns || []) {
    parts.push(`**You:** ${flat(turn.question)}`);
    const answer = String(turn.result?.text || turn.result?.answer || "").trim();
    if (answer) parts.push(answer);
  }
  return `${parts.join("\n\n")}\n`;
}

/** Find chats containing every word of `query` (case-insensitive). Each hit
 *  names the best field the first word matched in, with a snippet split
 *  around that match. Title hits come first, then the most recent. */
export function searchChats(chats, query) {
  const words = flat(query).toLowerCase().split(" ").filter(Boolean);
  if (!words.length) return [];
  const hits = [];
  for (const chat of chats) {
    const fields = fieldsOf(chat);
    const haystack = fields.map((f) => f.text.toLowerCase()).join("\n");
    if (!words.every((w) => haystack.includes(w))) continue;
    const found = fields.find((f) => f.text.toLowerCase().includes(words[0]));
    const at = found.text.toLowerCase().indexOf(words[0]);
    const end = at + words[0].length;
    const from = Math.max(0, at - SNIPPET_BEFORE);
    const to = Math.min(found.text.length, end + SNIPPET_AFTER);
    hits.push({
      chat,
      field: found.field,
      snippet: {
        before: `${from > 0 ? "…" : ""}${found.text.slice(from, at)}`,
        match: found.text.slice(at, end),
        after: `${found.text.slice(end, to)}${to < found.text.length ? "…" : ""}`,
      },
    });
  }
  return hits.sort((a, b) => FIELD_RANK[a.field] - FIELD_RANK[b.field] || (b.chat.updatedAt || 0) - (a.chat.updatedAt || 0));
}

/* ── the panel ───────────────────────────────────────────────────────────── */

export class ChatHistory {
  activeId: any;
  bar: any;
  chats: any;
  editing: any;
  handlers: any;
  host: any;
  menu: any;
  menuAnchor: any;
  pendingSpaceId: any;
  query: any;
  rail: any;
  search: any;
  searchClear: any;
  showArchived: any;
  spaces: any;
  store: any;
  /**
   * @param {HTMLElement} host  the list container
   * @param {{onOpen: (chat) => void, onDelete: (id: string) => void, onRestore?: (chat) => void, onReveal?: () => void}} handlers
   * @param {typeof localStore} store  where chats and spaces are kept
   */
  constructor(host, handlers = {}, store = localStore) {
    this.host = host;
    this.handlers = handlers;
    this.store = store;
    this.chats = store.loadChats();
    this.spaces = store.loadSpaces();
    this.activeId = null;
    this.pendingSpaceId = null; // the space the next new chat is filed in
    this.query = "";
    this.showArchived = false;
    this.editing = null; // { kind: "new-space" } | { kind: "rename", id } | { kind: "rename-chat", id }
    this.bar = null; // the open chat's header (title, space, ⋯), see attachChatBar
    this.rail = document.getElementById("history-railnav"); // icons shown while the sidebar is collapsed
    this.#wireSearch();
    this.#wireMenu();
    this.#wireAccount();
    this.render();
  }

  /** Forget which chat is open; the next question starts a new one. */
  startNew(spaceId = null) {
    this.activeId = null;
    this.pendingSpaceId = spaceId;
    this.render();
  }

  /** Append a finished turn to the open chat, creating it on the first turn. */
  record(question, result) {
    if (!question) return;
    let chat = this.chats.find((c) => c.id === this.activeId);
    if (!chat) {
      chat = { id: newId(), title: question.slice(0, TITLE_CHARS), updatedAt: Date.now(), turns: [] };
      if (this.pendingSpaceId && this.spaces.some((s) => s.id === this.pendingSpaceId)) chat.spaceId = this.pendingSpaceId;
      this.pendingSpaceId = null;
      this.activeId = chat.id;
    } else {
      this.chats = this.chats.filter((c) => c !== chat);
    }
    chat.turns.push({ question, result });
    chat.updatedAt = Date.now();
    this.chats = this.store.saveChats([chat, ...this.chats]);
    if (!this.chats.includes(chat)) this.chats.unshift(chat); // kept for this tab even if storage is full
    this.render();
  }

  /** Save the chats again after a stored turn changed (late follow-ups). */
  persist() {
    this.chats = this.store.saveChats(this.chats);
  }

  open(id) {
    const chat = this.chats.find((c) => c.id === id);
    if (!chat) return;
    this.activeId = id;
    this.pendingSpaceId = null;
    this.render();
    this.handlers.onOpen?.(chat);
  }

  /** Delete at once, and offer to put the chat back where it was. */
  remove(id) {
    const at = this.chats.findIndex((c) => c.id === id);
    if (at < 0) return;
    const chat = this.chats[at];
    this.chats = this.store.saveChats(this.chats.filter((c) => c.id !== id));
    const wasActive = this.activeId === id;
    if (wasActive) this.activeId = null;
    this.render();
    if (wasActive) this.handlers.onDelete?.(id);
    toast("Chat deleted", "", { label: "Undo", run: () => this.#restore(chat, at, wasActive) });
  }

  #restore(chat, at, wasActive) {
    if (this.chats.some((c) => c.id === chat.id)) return;
    const chats = [...this.chats];
    chats.splice(at, 0, chat);
    this.chats = this.store.saveChats(chats);
    this.render();
    // Reopen it only if nothing else has taken its place on screen.
    if (wasActive && this.activeId === null) this.handlers.onRestore?.(chat);
  }

  /** Give a chat a new title; a blank name keeps the old one. */
  renameChat(id, title) {
    const clean = flat(title).slice(0, 120);
    const chat = this.chats.find((c) => c.id === id);
    if (!chat || !clean || clean === chat.title) return;
    chat.title = clean;
    this.chats = this.store.saveChats(this.chats);
    this.render();
  }

  async #copyChat(chat) {
    try {
      await navigator.clipboard.writeText(chatToMarkdown(chat));
      toast("Chat copied as Markdown");
    } catch {
      toast("Couldn't copy: the browser blocked the clipboard", "bad");
    }
  }

  #downloadChat(chat) {
    const name = (flat(chat.title) || "chat").replace(/[^\w\s-]/g, "").trim().replace(/\s+/g, "-").slice(0, 60) || "chat";
    const url = URL.createObjectURL(new Blob([chatToMarkdown(chat)], { type: "text/markdown" }));
    const link = el("a", { href: url, download: `${name}.md` });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  /** Actions shared by both ⋯ menus: rename, copy, download. */
  #chatActions(chat, rename) {
    return [
      { text: "Rename", icon: ICON_PEN, run: rename },
      { text: "Copy as Markdown", icon: ICON_COPY, run: () => this.#copyChat(chat) },
      { text: chat.archived ? "Unarchive" : "Archive", icon: ICON_ARCHIVE, run: () => this.archiveChat(chat.id, !chat.archived) },
      { text: "Download .md", icon: ICON_DOWNLOAD, run: () => this.#downloadChat(chat) },
      "sep",
    ];
  }

  /** Hide a chat from the lists without deleting it; it stays searchable. */
  archiveChat(id, archived = true) {
    const chat = this.chats.find((c) => c.id === id);
    if (!chat) return;
    if (archived) chat.archived = true;
    else delete chat.archived;
    this.persist();
    this.render();
    if (archived) toast("Chat archived");
  }

  /* ── spaces ────────────────────────────────────────────────────────── */

  createSpace(name) {
    const clean = flat(name).slice(0, 40);
    if (!clean) return null;
    const space = {
      id: newId("s"),
      name: clean,
      color: SPACE_COLORS[this.spaces.length % SPACE_COLORS.length],
      createdAt: Date.now(),
    };
    this.spaces = this.store.saveSpaces([...this.spaces, space]);
    return space;
  }

  renameSpace(id, name, color?) {
    const clean = flat(name).slice(0, 40);
    const space = this.spaces.find((s) => s.id === id);
    if (!space || !clean) return;
    space.name = clean;
    if (SPACE_COLORS.includes(color)) space.color = color;
    this.spaces = this.store.saveSpaces(this.spaces);
  }

  /** Delete a space; its chats go back to the main list, not the bin. */
  deleteSpace(id) {
    this.spaces = this.store.saveSpaces(this.spaces.filter((s) => s.id !== id));
    let moved = false;
    for (const chat of this.chats) if (chat.spaceId === id) { delete chat.spaceId; moved = true; }
    if (moved) this.persist();
    if (this.pendingSpaceId === id) this.pendingSpaceId = null;
    this.render();
  }

  toggleSpace(id) {
    const space = this.spaces.find((s) => s.id === id);
    if (!space) return;
    space.collapsed = !space.collapsed;
    this.spaces = this.store.saveSpaces(this.spaces);
    this.render();
  }

  /** File a chat in a space, or take it out of one (`spaceId` null). */
  moveChat(chatId, spaceId) {
    const chat = this.chats.find((c) => c.id === chatId);
    if (!chat) return;
    if (spaceId) chat.spaceId = spaceId;
    else delete chat.spaceId;
    const space = this.spaces.find((s) => s.id === spaceId);
    if (space?.collapsed) { space.collapsed = false; this.spaces = this.store.saveSpaces(this.spaces); }
    this.persist();
    this.render();
  }

  /** File the open chat in a space; before the first question, file the chat
   *  that question will start. `spaceId` null takes it out of its space. */
  moveCurrent(spaceId) {
    if (this.activeId) return this.moveChat(this.activeId, spaceId);
    this.pendingSpaceId = spaceId;
    const space = this.spaces.find((s) => s.id === spaceId);
    if (space?.collapsed) { space.collapsed = false; this.spaces = this.store.saveSpaces(this.spaces); }
    this.render();
  }

  /* ── the open chat's header ────────────────────────────────────────── */

  /** Render the open chat's title, its space and a ⋯ menu into `host`. */
  attachChatBar(host) {
    this.bar = host;
    this.#renderBar();
  }

  #renderBar() {
    if (!this.bar) return;
    clear(this.bar);
    const chat = this.chats.find((c) => c.id === this.activeId) || null;
    const spaceId = chat ? chat.spaceId : this.pendingSpaceId;
    const space = this.spaces.find((s) => s.id === spaceId) || null;
    const more = el("button", {
      type: "button",
      class: "chatbar__more",
      title: "Chat options",
      "aria-label": "Chat options",
      "aria-haspopup": "menu",
      "aria-expanded": "false",
      html: ICON_DOTS,
    });
    more.addEventListener("click", (event) => { event.stopPropagation(); this.#currentMenu(more, chat, space); });
    this.bar.append(
      el("div", { class: "chatbar__info" }, [
        space
          ? el("span", { class: "chatbar__space", style: `--dot:${space.color}` }, [el("span", { class: "space-icon", html: ICON_FOLDER }), space.name])
          : null,
        space ? el("span", { class: "chatbar__sep", text: "/" }) : null,
        chat
          ? el("button", {
            type: "button",
            class: "chatbar__title chatbar__title--edit",
            title: "Rename chat",
            text: chat.title || "Untitled chat",
            onclick: () => this.#renameInBar(chat),
          })
          : el("span", { class: "chatbar__title", text: "New chat" }),
      ]),
      more,
    );
  }

  /** Swap the header's title for a text box; Enter saves, Escape cancels. */
  #renameInBar(chat) {
    const title = this.bar?.querySelector(".chatbar__title");
    if (!title) return;
    const input = el("input", {
      type: "text",
      class: "chatbar__input",
      value: chat.title || "",
      maxlength: "120",
      "aria-label": "Chat name",
    });
    let done = false;
    const finish = (save) => {
      if (done) return;
      done = true;
      if (save) this.renameChat(chat.id, input.value);
      this.#renderBar();
    };
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") { event.preventDefault(); finish(true); }
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); finish(false); }
    });
    input.addEventListener("blur", () => finish(true));
    title.replaceWith(input);
    input.focus();
    input.select();
  }

  #currentMenu(anchor, chat, space) {
    const items: any[] = chat ? this.#chatActions(chat, () => this.#renameInBar(chat)) : [];
    items.push({ label: "Move to space" });
    for (const s of this.spaces) {
      items.push({ text: s.name, color: s.color, current: space?.id === s.id, run: () => this.moveCurrent(s.id) });
    }
    items.push({ text: "New space…", icon: ICON_PLUS, keepOpen: true, run: () => this.#promptNewSpace(anchor, (s) => this.moveCurrent(s.id)) });
    if (space) items.push({ text: "Remove from space", icon: ICON_OUT, run: () => this.moveCurrent(null) });
    if (chat) items.push("sep", { text: "Delete chat", icon: ICON_TRASH, danger: true, run: () => this.remove(chat.id) });
    this.#openMenu(anchor, items);
  }

  /** Turn the open menu into a name-and-colour form for one space. */
  #spaceSettings(anchor, space) {
    clear(this.menu);
    let color = space.color;
    const input = el("input", { type: "text", class: "space-edit__input", maxlength: "40", value: space.name, "aria-label": "Space name" });
    const swatches = el("div", { class: "hmenu__swatches", role: "radiogroup", "aria-label": "Space colour" });
    for (const c of SPACE_COLORS) {
      const sw = el("button", { type: "button", role: "radio", class: "hmenu__swatch", style: `--dot:${c}`, "aria-checked": String(c === color), "aria-label": COLOR_NAMES[SPACE_COLORS.indexOf(c)] });
      sw.addEventListener("click", () => {
        color = c;
        swatches.querySelectorAll(".hmenu__swatch").forEach((b) => b.setAttribute("aria-checked", String(b === sw)));
      });
      swatches.append(sw);
    }
    rovingKeys([...swatches.children]);
    this.menu.setAttribute("role", "dialog");
    this.menu.setAttribute("aria-label", "Space settings");
    const save = el("button", { type: "submit", class: "hmenu__create", text: "Save" });
    const form = el("form", { class: "hmenu__form" }, [
      el("p", { class: "hmenu__label", text: "Space settings" }),
      el("div", { class: "space-edit" }, [el("span", { class: "space-edit__icon", html: ICON_FOLDER }), input]),
      swatches,
      save,
    ]);
    input.addEventListener("input", () => { save.disabled = !flat(input.value); });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      this.#closeMenu(true);
      this.renameSpace(space.id, input.value, color);
      this.render();
    });
    this.menu.append(form);
    this.#placeMenu(anchor);
    input.focus();
    input.select();
  }

  /** Turn the open menu into a small "name your space" form. */
  #promptNewSpace(anchor, onCreate) {
    clear(this.menu);
    const input = el("input", {
      type: "text",
      class: "space-edit__input",
      maxlength: "40",
      placeholder: "Space name",
      "aria-label": "New space name",
    });
    const create = el("button", { type: "submit", class: "hmenu__create", text: "Create" });
    const form = el("form", { class: "hmenu__form" }, [
      el("p", { class: "hmenu__label", text: "New space" }),
      el("div", { class: "space-edit" }, [el("span", { class: "space-edit__icon", html: ICON_FOLDER }), input]),
      create,
    ]);
    const sync = () => { create.disabled = !flat(input.value); };
    input.addEventListener("input", sync);
    sync();
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const space = this.createSpace(input.value);
      this.#closeMenu(true);
      if (space) onCreate(space);
      else this.render();
    });
    this.menu.append(form);
    this.#placeMenu(anchor);
    input.focus();
  }

  /* ── search ────────────────────────────────────────────────────────── */

  #wireSearch() {
    this.search = document.getElementById("history-search");
    this.searchClear = document.getElementById("history-search-clear");
    if (!this.search) return;
    this.search.addEventListener("input", () => this.#setQuery(this.search.value));
    this.search.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        if (this.search.value) this.#setQuery((this.search.value = ""));
        else this.search.blur();
      } else if (event.key === "Enter" || event.key === "ArrowDown") {
        const first = this.host.querySelector(".history__open");
        if (first) { event.preventDefault(); event.key === "Enter" ? first.click() : first.focus(); }
      }
    });
    this.searchClear?.addEventListener("click", () => {
      this.#setQuery((this.search.value = ""));
      this.search.focus();
    });
    document.addEventListener("keydown", (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        this.handlers.onReveal?.();
        this.search.focus();
        this.search.select();
      }
    });
    const kbd = document.getElementById("history-search-kbd");
    if (kbd && !/Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent)) kbd.textContent = "Ctrl K";
  }

  #setQuery(value) {
    this.query = value;
    this.searchClear?.toggleAttribute("hidden", !value);
    this.render();
  }

  /* ── account ───────────────────────────────────────────────────────── */

  /** The profile row at the foot: who is signed in, and a way out or in. */
  async #wireAccount() {
    const host = document.getElementById("history-account");
    if (!host) return;
    let session = null;
    try {
      const res = await fetch("/api/auth/session", { credentials: "same-origin", cache: "no-store" });
      session = res.ok ? await res.json() : null;
    } catch { /* offline: show nothing rather than a wrong state */ }
    if (!session) return;
    clear(host);
    if (!session.authenticated) {
      host.append(el("a", { class: "account", href: `/auth?return=${encodeURIComponent(location.pathname + location.search)}` }, [
        el("span", { class: "account__avatar", html: ICON_USER }),
        el("span", { class: "account__text", text: "Sign in" }),
      ]));
      host.hidden = false;
      return;
    }
    const provider = String(session.provider || "");
    const label = provider && provider !== "dev" ? provider[0].toUpperCase() + provider.slice(1) : "this device";
    const out = el("button", { type: "button", class: "account__out", title: "Sign out", "aria-label": "Sign out", html: ICON_SIGNOUT });
    out.addEventListener("click", async () => {
      try { await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" }); } catch { /* the reload shows the real state */ }
      location.assign("/auth");
    });
    host.append(el("div", { class: "account" }, [
      el("span", { class: "account__avatar", html: ICON_USER }),
      el("span", { class: "account__text" }, [el("span", { class: "account__name", text: "Signed in" }), el("span", { class: "account__sub", text: `via ${label}` })]),
      out,
    ]));
    host.hidden = false;
  }

  /* ── the "⋯" menu ──────────────────────────────────────────────────── */

  #wireMenu() {
    this.menu = el("div", { class: "hmenu", role: "menu", hidden: true });
    document.body.append(this.menu);
    document.addEventListener("pointerdown", (event: any) => {
      if (!this.menu.hidden && !this.menu.contains(event.target) && !event.target.closest?.(".history__more, .chatbar__more")) this.#closeMenu();
    });
    document.addEventListener("keydown", (event) => { if (event.key === "Escape" && !this.menu.hidden) this.#closeMenu(true); });
    this.menu.addEventListener("keydown", (event: any) => {
      if (this.menu.getAttribute("role") !== "menu") return; // the settings form tabs normally
      if (event.key === "Tab") { this.#closeMenu(true); return; }
      const items: any[] = [...this.menu.querySelectorAll('[role="menuitem"]:not([disabled])')];
      const at = items.indexOf(document.activeElement);
      const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: items.length - 1 }[event.key as string];
      if (to === undefined || !items.length) return;
      event.preventDefault();
      items[(to + items.length) % items.length].focus();
    });
    window.addEventListener("resize", () => this.#closeMenu());
    this.host.addEventListener("scroll", () => this.#closeMenu(), { passive: true });
  }

  #openMenu(anchor, items) {
    if (!this.menu.hidden && this.menuAnchor === anchor) { this.#closeMenu(); return; }
    clear(this.menu);
    this.menu.setAttribute("role", "menu");
    this.menu.removeAttribute("aria-label");
    for (const item of items) {
      if (item === "sep") { this.menu.append(el("div", { class: "hmenu__sep", role: "separator" })); continue; }
      if (item.label && !item.run) { this.menu.append(el("p", { class: "hmenu__label", text: item.label })); continue; }
      this.menu.append(el("button", {
        type: "button",
        role: "menuitem",
        class: `hmenu__item${item.danger ? " is-danger" : ""}${item.current ? " is-current" : ""}`,
        disabled: item.current || null,
        onclick: () => { if (!item.keepOpen) this.#closeMenu(true); item.run(); },
      }, [
        item.color ? el("span", { class: "space-dot", style: `--dot:${item.color}` }) : el("span", { class: "hmenu__icon", html: item.icon || "" }),
        el("span", { class: "hmenu__text", text: item.text }),
        item.current ? el("span", { class: "hmenu__check", html: ICON_CHECK }) : null,
      ]));
    }
    this.menu.hidden = false;
    this.menuAnchor = anchor;
    anchor.setAttribute("aria-expanded", "true");
    this.#placeMenu(anchor);
    this.menu.querySelector("button:not([disabled])")?.focus();
  }

  #placeMenu(anchor) {
    const r = anchor.getBoundingClientRect();
    const w = this.menu.offsetWidth;
    const h = this.menu.offsetHeight;
    const left = Math.min(window.innerWidth - w - 8, Math.max(8, r.right - w));
    const top = r.bottom + 4 + h > window.innerHeight - 8 ? Math.max(8, r.top - h - 4) : r.bottom + 4;
    this.menu.style.left = `${left}px`;
    this.menu.style.top = `${top}px`;
  }

  #closeMenu(refocus = false) {
    if (this.menu.hidden) return;
    this.menu.hidden = true;
    this.menuAnchor?.setAttribute("aria-expanded", "false");
    if (refocus) this.menuAnchor?.focus();
    this.menuAnchor = null;
  }

  #chatMenu(anchor, chat) {
    const items: any[] = this.#chatActions(chat, () => this.#beginEdit({ kind: "rename-chat", id: chat.id }));
    items.push({ label: "Move to space" });
    for (const space of this.spaces) {
      items.push({ text: space.name, color: space.color, current: chat.spaceId === space.id, run: () => this.moveChat(chat.id, space.id) });
    }
    items.push({ text: "New space…", icon: ICON_PLUS, run: () => this.#beginEdit({ kind: "new-space", moveChat: chat.id }) });
    if (chat.spaceId) items.push({ text: "Remove from space", icon: ICON_OUT, run: () => this.moveChat(chat.id, null) });
    items.push("sep", { text: "Delete chat", icon: ICON_TRASH, danger: true, run: () => this.remove(chat.id) });
    this.#openMenu(anchor, items);
  }

  #spaceMenu(anchor, space) {
    const more = anchor;
    this.#openMenu(anchor, [
      { text: "New chat in space", icon: ICON_PLUS, run: () => this.#newChatIn(space.id) },
      { text: "Rename", icon: ICON_PEN, run: () => this.#beginEdit({ kind: "rename", id: space.id }) },
      { text: "Space settings…", icon: ICON_GEAR, keepOpen: true, run: () => this.#spaceSettings(more, space) },
      "sep",
      {
        text: "Delete space", icon: ICON_TRASH, danger: true,
        run: () => {
          const n = this.chats.filter((c) => c.spaceId === space.id).length;
          const note = n ? `\n\nIts ${n} chat${n === 1 ? "" : "s"} will move back to Chats.` : "";
          if (window.confirm(`Delete the space “${space.name}”?${note}`)) this.deleteSpace(space.id);
        },
      },
    ]);
  }

  #newChatIn(spaceId) {
    this.handlers.onNewChat?.();
    this.startNew(spaceId);
  }

  /* ── inline editing (new space, rename) ────────────────────────────── */

  #beginEdit(editing) {
    if (this.query) this.#setQuery((this.search.value = ""));
    this.editing = editing;
    this.render();
    this.host.querySelector(".space-edit input")?.focus();
    this.host.querySelector(".space-edit input")?.scrollIntoView({ block: "nearest" });
  }

  #editRow(initial, onSave, { icon = ICON_FOLDER, label = "Space name", max = 40, key = "" } = {}) {
    const input = el("input", {
      type: "text",
      class: "space-edit__input",
      value: initial,
      maxlength: String(max),
      placeholder: label,
      "aria-label": label,
      "data-key": key,
    });
    let done = false;
    const finish = (save) => {
      if (done) return;
      done = true;
      this.editing = null;
      if (save && flat(input.value)) onSave(input.value);
      this.render();
    };
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") { event.preventDefault(); finish(true); }
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); finish(false); }
    });
    input.addEventListener("blur", () => finish(true));
    if (initial) queueMicrotask(() => input.select());
    return el("div", { class: "space-edit" }, [icon ? el("span", { class: "space-edit__icon", html: icon }) : null, input]);
  }

  /* ── rendering ─────────────────────────────────────────────────────── */

  /** Redraw the list. The rows are rebuilt, so keyboard focus is put back on
   *  the same control, or on New chat when that control is gone. */
  render() {
    const focused: any = document.activeElement;
    const key = this.host.contains(focused) ? focused.dataset.key : null;
    this.#draw();
    if (!key) return;
    const same: any = [...this.host.querySelectorAll("[data-key]")].find((node: any) => node.dataset.key === key);
    (same || document.getElementById("new-chat"))?.focus({ preventScroll: true });
  }

  #draw() {
    clear(this.host);
    this.#renderBar();
    this.#renderRail();
    if (this.query.trim()) return this.#renderResults();
    this.#renderSpaces();
    this.#renderChats();
  }

  /** The collapsed sidebar's icons: New chat, then one folder per space.
   *  A folder opens the sidebar with that space unfolded. */
  #renderRail() {
    if (!this.rail) return;
    clear(this.rail);
    this.rail.append(el("button", {
      type: "button",
      class: "rail-btn",
      title: "New chat",
      "aria-label": "New chat",
      html: ICON_PLUS,
      onclick: () => this.#newChatIn(null),
    }));
    if (!this.spaces.length) return;
    this.rail.append(el("span", { class: "rail-sep", "aria-hidden": "true" }));
    for (const space of this.spaces) {
      const active = (this.chats.find((c) => c.id === this.activeId)?.spaceId ?? this.pendingSpaceId) === space.id;
      this.rail.append(el("button", {
        type: "button",
        class: `rail-btn rail-btn--space${active ? " is-active" : ""}`,
        title: space.name,
        "aria-label": `Open space ${space.name}`,
        style: `--dot:${space.color}`,
        html: ICON_FOLDER,
        onclick: () => this.#revealSpace(space.id),
      }));
    }
  }

  #revealSpace(id) {
    const space = this.spaces.find((s) => s.id === id);
    if (!space) return;
    if (this.query) this.#setQuery((this.search.value = ""));
    if (space.collapsed) { space.collapsed = false; this.spaces = this.store.saveSpaces(this.spaces); }
    this.render();
    this.handlers.onReveal?.();
    const index = this.spaces.indexOf(space);
    this.host.querySelectorAll(".space")[index]?.scrollIntoView({ block: "nearest" });
  }

  #section(title, action?) {
    return el("div", { class: "history__section" }, [el("p", { class: "history__group", text: title }), action || null]);
  }

  #renderSpaces() {
    const add = el("button", {
      type: "button",
      class: "history__add",
      title: "New space",
      "aria-label": "New space",
      html: ICON_PLUS,
      onclick: () => this.#beginEdit({ kind: "new-space" }),
    });
    this.host.append(this.#section("Spaces", add));

    for (const space of this.spaces) {
      const chats = this.chats.filter((c) => c.spaceId === space.id && !c.archived);
      if (this.editing?.kind === "rename" && this.editing.id === space.id) {
        this.host.append(this.#editRow(space.name, (name) => this.renameSpace(space.id, name), { key: `space:${space.id}` }));
        continue;
      }
      const pending = this.pendingSpaceId === space.id;
      const current = pending || chats.some((c) => c.id === this.activeId);
      const more = el("button", {
        type: "button",
        class: "history__more",
        title: "Space options",
        "aria-label": `Options for space ${space.name}`,
        "data-key": `space-more:${space.id}`,
        "aria-haspopup": "menu",
        "aria-expanded": "false",
        html: ICON_DOTS,
      });
      more.addEventListener("click", (event) => { event.stopPropagation(); this.#spaceMenu(more, space); });
      this.host.append(el("div", { class: `space${space.collapsed ? " is-collapsed" : ""}${pending ? " is-pending" : ""}${current ? " is-current" : ""}` }, [
        el("button", {
          type: "button",
          class: "space__toggle",
          title: space.name,
          "data-key": `space:${space.id}`,
          "aria-expanded": space.collapsed ? "false" : "true",
          onclick: () => this.toggleSpace(space.id),
        }, [
          el("span", { class: "space-icon", style: `--dot:${space.color}`, html: ICON_FOLDER }),
          el("span", { class: "space__name", text: space.name }),
          space.collapsed ? el("span", { class: "space__count", text: String(chats.length) }) : null,
        ]),
        more,
      ]));
      if (space.collapsed) continue;
      const box = el("div", { class: "space__chats" });
      if (pending) box.append(this.#pendingRow());
      for (const chat of chats) box.append(this.#chatRow(chat));
      if (!chats.length && !pending) box.append(el("p", { class: "space__hint", text: "No chats yet" }));
      this.host.append(box);
    }

    if (this.editing?.kind === "new-space") {
      const moveChat = this.editing.moveChat;
      this.host.append(this.#editRow("", (name) => {
        const space = this.createSpace(name);
        if (space && moveChat) this.moveChat(moveChat, space.id);
      }));
    }
  }

  #renderChats() {
    const inSpace = (c) => c.spaceId && this.spaces.some((s) => s.id === c.spaceId);
    const loose = this.chats.filter((c) => !inSpace(c) && !c.archived);
    this.host.append(this.#section("Chats"));
    if (!this.chats.length) {
      this.host.append(el("p", { class: "history__empty", text: "No chats yet. Chats are saved in this browser only." }));
      return;
    }
    if (!loose.length) {
      const text = this.chats.some((c) => !inSpace(c)) ? "Everything here is archived." : "Every chat is filed in a space.";
      this.host.append(el("p", { class: "history__empty", text }));
    }
    for (const chat of loose) this.host.append(this.#chatRow(chat));
    this.#renderArchived();
  }

  /** A folded "Archived" list at the foot of the chats. */
  #renderArchived() {
    const archived = this.chats.filter((c) => c.archived);
    if (!archived.length) return;
    this.host.append(el("button", {
      type: "button",
      class: `history__archived${this.showArchived ? " is-open" : ""}`,
      "data-key": "archived",
      "aria-expanded": String(this.showArchived),
      onclick: () => { this.showArchived = !this.showArchived; this.render(); },
    }, [
      el("span", { class: "space__chev", html: ICON_CHEVRON }),
      el("span", { text: "Archived" }),
      el("span", { class: "space__count", text: String(archived.length) }),
    ]));
    if (this.showArchived) for (const chat of archived) this.host.append(this.#chatRow(chat));
  }

  #renderResults() {
    const hits = searchChats(this.chats, this.query);
    this.host.append(el("p", { class: "history__group history__group--results", text: hits.length
      ? `${hits.length} result${hits.length === 1 ? "" : "s"}`
      : "No results" }));
    if (!hits.length) {
      this.host.append(el("div", { class: "search-empty" }, [
        el("span", { class: "search-empty__icon", html: ICON_SEARCH }),
        el("p", { text: `Nothing matches “${flat(this.query)}”.` }),
        el("p", { class: "search-empty__sub", text: "Search looks through chat titles, your questions and the answers." }),
      ]));
      return;
    }
    for (const hit of hits) this.host.append(this.#chatRow(hit.chat, hit));
  }

  /** The not-yet-started chat in a space, drawn like any other open chat. */
  #pendingRow() {
    const open = el("button", {
      type: "button",
      class: "history__open",
      title: "New chat",
      "aria-current": "true",
    }, [el("span", { class: "history__title", text: "New chat" })]);
    return el("div", { class: "history__item is-active" }, [open]);
  }

  #chatRow(chat, hit = null) {
    if (this.editing?.kind === "rename-chat" && this.editing.id === chat.id) {
      return this.#editRow(chat.title || "", (name) => this.renameChat(chat.id, name), { icon: null, label: "Chat name", max: 120, key: `chat:${chat.id}` });
    }
    const active = chat.id === this.activeId;
    const space = hit && chat.spaceId ? this.spaces.find((s) => s.id === chat.spaceId) : null;
    const more = el("button", {
      type: "button",
      class: "history__more",
      title: "Chat options",
      "aria-label": `Options for chat: ${chat.title}`,
      "data-key": `chat-more:${chat.id}`,
      "aria-haspopup": "menu",
      "aria-expanded": "false",
      html: ICON_DOTS,
    });
    more.addEventListener("click", (event) => { event.stopPropagation(); this.#chatMenu(more, chat); });
    const open = el("button", {
      type: "button",
      class: "history__open",
      title: chat.title,
      "data-key": `chat:${chat.id}`,
      "aria-current": active ? "true" : "false",
      onclick: () => this.open(chat.id),
    }, hit ? [
      el("span", { class: "history__title" }, [
        hit.field === "title" ? highlight(chat.title || "Untitled chat", hit.snippet) : (chat.title || "Untitled chat"),
      ].flat()),
      hit.field !== "title" ? el("span", { class: "history__snippet" }, [
        el("span", { class: "history__field", text: hit.field === "answer" ? "Answer" : "You" }),
        hit.snippet.before,
        el("mark", { text: hit.snippet.match }),
        hit.snippet.after,
      ]) : null,
      space ? el("span", { class: "history__space" }, [el("span", { class: "space-dot", style: `--dot:${space.color}` }), space.name]) : null,
    ] : [el("span", { class: "history__title", text: chat.title || "Untitled chat" })]);
    return el("div", { class: `history__item${active ? " is-active" : ""}${hit ? " is-hit" : ""}` }, [open, more]);
  }
}

/** A title with its matched part marked. */
function highlight(title, snippet) {
  const at = title.toLowerCase().indexOf(snippet.match.toLowerCase());
  if (at < 0) return [title];
  return [title.slice(0, at), el("mark", { text: title.slice(at, at + snippet.match.length) }), title.slice(at + snippet.match.length)];
}

const svg = (d) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
const ICON_TRASH = svg('<path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14"/>');
const ICON_DOTS = svg('<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>');
const ICON_PLUS = svg('<path d="M12 5v14M5 12h14"/>');
const ICON_PEN = svg('<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/>');
const ICON_OUT = svg('<path d="M9 14 4 9l5-5"/><path d="M4 9h11a5 5 0 0 1 0 10h-3"/>');
const ICON_CHECK = svg('<path d="M20 6 9 17l-5-5"/>');
const ICON_CHEVRON = svg('<path d="m9 6 6 6-6 6"/>');
const ICON_FOLDER = svg('<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>');
const ICON_COPY = svg('<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/>');
const ICON_DOWNLOAD = svg('<path d="M12 4v11M7 10l5 5 5-5M5 20h14"/>');
const ICON_ARCHIVE = svg('<rect x="3" y="4" width="18" height="4" rx="1"/><path d="M5 8v11h14V8M10 12h4"/>');
const ICON_GEAR = svg('<path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"/><circle cx="12" cy="12" r="3"/>');
const ICON_USER = svg('<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>');
const ICON_SIGNOUT = svg('<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/>');
const ICON_SEARCH = svg('<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>');
