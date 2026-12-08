// GENERATED from ui/src/studio/keygate.ts - edit the .ts, then run `npm run build` in ui/.
import { isolate } from "./util.js";
const STORE_KEY = "fingraph.nvidiaKey";
const SKIP_KEY = "fingraph.keygate.skipped";
function read(storage, key) {
  try {
    return storage.getItem(key) || "";
  } catch {
    return "";
  }
}
function write(storage, key, value) {
  try {
    if (value) storage.setItem(key, value);
    else storage.removeItem(key);
  } catch {
  }
}
async function postRag(body) {
  const res = await fetch("/api/rag", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    body: JSON.stringify(body)
  });
  let data = null;
  try {
    data = await res.json();
  } catch {
  }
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
function rememberKey(key) {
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
        <input class="input" type="password" name="key" placeholder="nvapi-\u2026"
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
  error.textContent = needsSignIn && !message ? "Sign in first: saving a key needs a signed-in session." : message;
  const opener = gate.hidden ? document.activeElement : null;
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
    if (!key) {
      invalid("Paste a key first.");
      return;
    }
    const button = form.querySelector('button[type="submit"]');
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
async function askForKey() {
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
        if (!read(sessionStorage, SKIP_KEY)) openGate(await getRag(), "", { needsSignIn: true });
        return;
      }
      rememberKey("");
      openGate(await getRag(), `Your saved key was not accepted: ${err.message}`);
      return;
    }
  }
  const state = await getRag();
  if (state?.key_source === "browser") return;
  if (read(sessionStorage, SKIP_KEY)) return;
  openGate(state, "", { needsSignIn: !await signedIn() });
}
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot, { once: true });
} else {
  boot();
}
export {
  askForKey,
  rememberKey
};
