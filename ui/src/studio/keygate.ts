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

import { isolate } from "./util.js";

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
    const err: any = new Error(data?.error || `the server answered ${res.status}`);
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
      <h2 class="keygate__title" id="keygate-title">Add your API key</h2>
      <p class="keygate__text" data-note>
        FinGraph phrases answers with a hosted model. Paste your NVIDIA API key
        (starts with <code>nvapi-</code>). Get one free at
        <a href="https://build.nvidia.com" target="_blank" rel="noopener noreferrer">build.nvidia.com</a>.
      </p>
      <div class="keygate__row">
        <input class="input" type="password" name="key" placeholder="nvapi-…"
               autocomplete="off" spellcheck="false" aria-label="NVIDIA API key" aria-describedby="keygate-error" required>
        <button class="btn btn--primary" type="submit">Save key</button>
      </div>
      <label class="keygate__remember">
        <input type="checkbox" name="remember" checked>
        Remember on this device
      </label>
      <p class="keygate__error" id="keygate-error" data-error role="alert"></p>
      <div class="keygate__foot">
        <button class="keygate__skip" type="button" data-skip>Skip for now</button>
        <a class="btn btn--ghost btn--sm" data-signin href="/auth" hidden>Sign in</a>
      </div>
    </form>`;
  document.body.append(el);
  return el;
}

function openGate(state, message = "", { needsSignIn = false } = {}) {
  const gate: any = document.querySelector(".keygate") || buildGate();
  const form: any = gate.querySelector("form");
  const input = form.elements.key;
  const error = gate.querySelector("[data-error]");
  const skip: any = gate.querySelector("[data-skip]");

  if (state?.key_present && state?.key_source === "file") {
    skip.textContent = "Use the server's key";
  }
  const signIn: any = gate.querySelector("[data-signin]");
  signIn.href = signInUrl();
  signIn.hidden = !needsSignIn;
  error.textContent = needsSignIn && !message
    ? "Sign in first: saving a key needs a signed-in session."
    : message;
  const opener: any = gate.hidden ? document.activeElement : null;
  gate.hidden = false;
  gate.release?.();
  gate.release = isolate(gate);
  input.removeAttribute("aria-invalid");
  setTimeout(() => input.focus(), 30);

  const close = () => {
    gate.hidden = true;
    gate.release?.();
    gate.release = null;
    opener?.focus?.();
  };
  const invalid = (text) => {
    error.textContent = text;
    input.setAttribute("aria-invalid", "true");
    input.focus();
  };

  form.onsubmit = async (event) => {
    event.preventDefault();
    const key = input.value.trim();
    if (!key) { invalid("Paste a key first."); return; }
    const button: any = form.querySelector('button[type="submit"]');
    // aria-disabled, not disabled: a disabled button drops keyboard focus.
    if (button.getAttribute("aria-disabled") === "true") return;
    button.setAttribute("aria-disabled", "true");
    input.removeAttribute("aria-invalid");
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
        error.textContent = "Sign in first: saving a key needs a signed-in session.";
      } else {
        invalid(err.message);
      }
    } finally {
      button.removeAttribute("aria-disabled");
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
