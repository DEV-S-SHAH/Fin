/**
 * API key gate — asks for the model key as soon as someone enters the app.
 *
 * The server holds a key typed into the browser in process memory only
 * (`POST /api/rag`), so it is gone after a restart. To make the key usable
 * "for further use", this page remembers it in this browser's localStorage
 * (opt-out checkbox) and re-registers it with the server on every visit. The
 * key never goes anywhere except this origin's `/api/rag`.
 *
 * Flow on every app page:
 *   remembered key  → re-send it silently; show the gate only if it is refused
 *   no key yet      → show the gate (skippable for this tab session)
 *
 * Fires `fingraph:rag` on window with the server's resolved state after any
 * change, so a page can refresh its model chip.
 */

const STORE_KEY = "fingraph.nvidiaKey";
const SKIP_KEY = "fingraph.keygate.skipped";

function read(storage, key) {
  try { return storage.getItem(key) || ""; } catch { return ""; }
}
function write(storage, key, value) {
  try {
    if (value) storage.setItem(key, value);
    else storage.removeItem(key);
  } catch { /* private mode: the key just is not remembered */ }
}

async function postRag(body) {
  const res = await fetch("/api/rag", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    body: JSON.stringify(body),
  });
  let data = null;
  try { data = await res.json(); } catch { /* non-JSON error page */ }
  if (!res.ok) {
    const err = new Error(data?.error || `the server answered ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return data;
}

async function signedIn() {
  try {
    const res = await fetch("/api/auth/session", { credentials: "same-origin", cache: "no-store" });
    return res.ok && (await res.json())?.authenticated === true;
  } catch {
    return false;
  }
}

function signInUrl() {
  return `/auth?return=${encodeURIComponent(location.pathname + location.search)}`;
}

async function getRag() {
  try {
    const res = await fetch("/api/rag", { credentials: "same-origin", cache: "no-store" });
    return res.ok ? await res.json() : null;
  } catch {
    return null;
  }
}

function announce(state) {
  if (state) window.dispatchEvent(new CustomEvent("fingraph:rag", { detail: state }));
}

/** Remember (or forget) a key on this device. Used by the studio's own key panel too. */
export function rememberKey(key) {
  write(localStorage, STORE_KEY, key);
}

function buildGate() {
  const el = document.createElement("div");
  el.className = "keygate";
  el.hidden = true;
  el.setAttribute("role", "dialog");
  el.setAttribute("aria-modal", "true");
  el.setAttribute("aria-labelledby", "keygate-title");
  el.innerHTML = `
    <form class="keygate__card" novalidate>
      <span class="keygate__eyebrow">Model access</span>
      <h2 class="keygate__title" id="keygate-title">Add your API key</h2>
      <p class="keygate__text" data-note>
        FinGraph phrases answers with a hosted model. Paste your NVIDIA API key
        (starts with <code>nvapi-</code>). Get one free at
        <a href="https://build.nvidia.com" target="_blank" rel="noopener noreferrer">build.nvidia.com</a>.
      </p>
      <div class="keygate__row">
        <input class="input" type="password" name="key" placeholder="nvapi-…"
               autocomplete="off" spellcheck="false" aria-label="NVIDIA API key" required>
        <button class="btn btn--primary" type="submit">Save key</button>
      </div>
      <label class="keygate__remember">
        <input type="checkbox" name="remember" checked>
        Remember on this device
      </label>
      <p class="keygate__error" data-error role="alert"></p>
      <div class="keygate__foot">
        <button class="keygate__skip" type="button" data-skip>Skip for now</button>
        <a class="btn btn--ghost btn--sm" data-signin href="/auth" hidden>Sign in</a>
      </div>
    </form>`;
  document.body.append(el);
  return el;
}

function openGate(state, message = "", { needsSignIn = false } = {}) {
  const gate = document.querySelector(".keygate") || buildGate();
  const form = gate.querySelector("form");
  const input = form.elements.key;
  const error = gate.querySelector("[data-error]");
  const skip = gate.querySelector("[data-skip]");

  if (state?.key_present && state?.key_source === "file") {
    skip.textContent = "Use the server's key";
  }
  const signIn = gate.querySelector("[data-signin]");
  signIn.href = signInUrl();
  signIn.hidden = !needsSignIn;
  error.textContent = needsSignIn && !message
    ? "Sign in first — saving a key needs a signed-in session."
    : message;
  gate.hidden = false;
  setTimeout(() => input.focus(), 30);

  const close = () => { gate.hidden = true; };

  form.onsubmit = async (event) => {
    event.preventDefault();
    const key = input.value.trim();
    if (!key) { error.textContent = "Paste a key first."; return; }
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    error.textContent = "";
    try {
      const next = await postRag({ key, backend: "nvidia" });
      rememberKey(form.elements.remember.checked ? key : "");
      input.value = "";
      close();
      announce(next);
    } catch (err) {
      if (err.status === 401) {
        signIn.hidden = false;
        error.textContent = "Sign in first — saving a key needs a signed-in session.";
      } else {
        error.textContent = err.message;
      }
    } finally {
      button.disabled = false;
    }
  };
  skip.onclick = () => {
    write(sessionStorage, SKIP_KEY, "1");
    close();
  };
  gate.onkeydown = (event) => {
    if (event.key === "Escape") skip.click();
  };
}

/** Show the gate on demand (e.g. from a "change key" button). */
export async function askForKey() {
  openGate(await getRag());
}

async function boot() {
  const remembered = read(localStorage, STORE_KEY);
  if (remembered) {
    try {
      announce(await postRag({ key: remembered, backend: "nvidia" }));
      return;
    } catch (err) {
      if (err.status === 401) {
        // Not a bad key, just no session yet: keep it and send them to sign in.
        if (!read(sessionStorage, SKIP_KEY)) openGate(await getRag(), "", { needsSignIn: true });
        return;
      }
      rememberKey("");
      openGate(await getRag(), `Your saved key was not accepted: ${err.message}`);
      return;
    }
  }
  const state = await getRag();
  if (state?.key_source === "browser") return;      // already set in this server process
  if (read(sessionStorage, SKIP_KEY)) return;       // skipped earlier in this tab
  openGate(state, "", { needsSignIn: !(await signedIn()) });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot, { once: true });
} else {
  boot();
}

/* ── Modal focus management ───────────────────────────────────────────────────
 * Every [role="dialog"][aria-modal="true"] on the page (financial-summary
 * drawer, command palette, execution details, run details, this key gate) gets
 * the same three guarantees: Tab stays inside it, the page behind it is inert,
 * and focus returns to whatever opened it. Each dialog still opens and closes
 * itself by toggling `hidden`; this only watches for that. Presentation and
 * accessibility only: no state, request or evidence is touched.
 */
(() => {
  const DIALOG = '[role="dialog"][aria-modal="true"]';
  const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), '
    + 'select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
  // Scrims must stay clickable (tap-to-close) and live regions must keep announcing.
  const LEAVE_ALONE = '.scrim, [class*="overlay"], [aria-live], [role="status"], [role="alert"], script, style';

  let active = null;      // { dialog, opener, marked }
  let lastOutside = null; // last element focused while no dialog contained it

  const visible = (el) => el.getClientRects().length > 0;
  const isOpen = (el) => el.isConnected && !el.hidden && visible(el);
  const focusables = (root) => [...root.querySelectorAll(FOCUSABLE)]
    .filter((el) => !el.closest("[hidden]") && visible(el));

  function inertOutside(dialog) {
    const marked = [];
    for (let node = dialog; node && node !== document.body; node = node.parentElement) {
      for (const sibling of node.parentElement.children) {
        if (sibling === node || sibling.inert || sibling.matches(LEAVE_ALONE)) continue;
        sibling.inert = true;
        marked.push(sibling);
      }
    }
    return marked;
  }

  function activate(dialog) {
    active = { dialog, opener: lastOutside, marked: inertOutside(dialog) };
    const place = () => {
      if (active?.dialog !== dialog || dialog.contains(document.activeElement)) return;
      const first = focusables(dialog)[0];
      if (first) {
        first.focus();
      } else {
        if (!dialog.hasAttribute("tabindex")) dialog.tabIndex = -1;
        dialog.focus();
      }
    };
    place();
    // A dialog that fades or slides in is still visibility:hidden on the first
    // frame, which refuses focus; try again once its transition has started.
    if (!dialog.contains(document.activeElement)) {
      requestAnimationFrame(() => requestAnimationFrame(place));
    }
  }

  function deactivate() {
    const { dialog, opener, marked } = active;
    active = null;
    for (const el of marked) el.inert = false;
    const now = document.activeElement;
    const lost = !now || now === document.body || dialog.contains(now);
    if (lost && opener?.isConnected) opener.focus();
  }

  function sync() {
    const open = [...document.querySelectorAll(DIALOG)].filter(isOpen);
    const top = open[open.length - 1] || null;
    if (active && active.dialog === top) return;
    if (active) deactivate();
    if (top) activate(top);
  }

  document.addEventListener("focusin", (event) => {
    if (!event.target.closest?.(DIALOG)) lastOutside = event.target;
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Tab" || !active) return;
    const items = focusables(active.dialog);
    if (!items.length) { event.preventDefault(); return; }
    const first = items[0];
    const last = items[items.length - 1];
    const current = document.activeElement;
    if (!active.dialog.contains(current)) {
      event.preventDefault();
      first.focus();
    } else if (event.shiftKey && current === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && current === last) {
      event.preventDefault();
      first.focus();
    }
  }, true);

  new MutationObserver(sync).observe(document.body, {
    subtree: true, childList: true, attributes: true, attributeFilter: ["hidden", "aria-modal"],
  });
  sync();
})();
