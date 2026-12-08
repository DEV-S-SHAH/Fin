// GENERATED from ui/src/auth/app.ts - edit the .ts, then run `npm run build` in ui/.
const REDIRECT_URI = `${location.origin}/auth/callback`;
const STATE_KEY = "fin.auth.state";
const RETURN_URL = new URLSearchParams(location.search).get("return") || "/app";
const PROVIDERS = {
  google: {
    label: "Google",
    url: (cid, state) => `https://accounts.google.com/o/oauth2/v2/auth?client_id=${encodeURIComponent(cid)}&redirect_uri=${encodeURIComponent(REDIRECT_URI)}&response_type=token&scope=` + encodeURIComponent("openid email profile") + `&state=${encodeURIComponent(state)}`
  },
  apple: {
    label: "Apple",
    url: (cid, state) => `https://appleid.apple.com/auth/authorize?client_id=${encodeURIComponent(cid)}&redirect_uri=${encodeURIComponent(REDIRECT_URI)}&response_type=` + encodeURIComponent("code id_token") + "&scope=" + encodeURIComponent("name email") + `&response_mode=fragment&state=${encodeURIComponent(state)}`
  },
  tradingview: {
    label: "TradingView",
    url: (cid, state) => `https://www.tradingview.com/authorize/?client_id=${encodeURIComponent(cid)}&redirect_uri=${encodeURIComponent(REDIRECT_URI)}&response_type=token&scope=read&state=${encodeURIComponent(state)}`
  }
};
const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
function initStars() {
  const canvas = document.getElementById("stars");
  if (!canvas || reduced) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  let stars = [];
  let raf = 0;
  let w = 0;
  let h = 0;
  function resize() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    w = canvas.clientWidth;
    h = canvas.clientHeight;
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const count = Math.round(w * h / 9e3);
    stars = Array.from({ length: count }, () => ({
      x: Math.random() * w,
      y: Math.random() * h,
      r: Math.random() * 1.1 + 0.3,
      base: Math.random() * 0.5 + 0.15,
      amp: Math.random() * 0.3,
      speed: Math.random() * 0.9 + 0.25,
      phase: Math.random() * Math.PI * 2,
      drift: Math.random() * 8e-3 + 2e-3
    }));
  }
  function frame(t) {
    ctx.clearRect(0, 0, w, h);
    for (const s of stars) {
      const twinkle = s.base + s.amp * Math.sin(s.phase + t * 1e-3 * s.speed);
      ctx.globalAlpha = Math.max(0.05, Math.min(1, twinkle));
      ctx.fillStyle = "#e8e8ec";
      ctx.beginPath();
      ctx.arc(s.x, s.y, s.r, 0, Math.PI * 2);
      ctx.fill();
      s.y -= s.drift;
      if (s.y < -2) s.y = h + 2;
    }
    ctx.globalAlpha = 1;
    if (t < 5e3) raf = requestAnimationFrame(frame);
  }
  resize();
  window.addEventListener("resize", () => {
    resize();
    cancelAnimationFrame(raf);
    raf = requestAnimationFrame(frame);
  }, { passive: true });
  raf = requestAnimationFrame(frame);
}
function showNotice(message) {
  const el = document.getElementById("auth-notice");
  if (!el) return;
  el.textContent = message;
  el.hidden = false;
}
async function loadConfig() {
  try {
    const res = await fetch("/api/auth/config", { credentials: "include", headers: { accept: "application/json" } });
    if (!res.ok) return {};
    return await res.json();
  } catch {
    return {};
  }
}
function beginOAuth(provider, clientId) {
  const state = crypto.randomUUID();
  try {
    sessionStorage.setItem(STATE_KEY, state);
    sessionStorage.setItem("fin.auth.return", RETURN_URL);
  } catch {
  }
  location.assign(PROVIDERS[provider].url(clientId, state));
}
async function signInLocally() {
  const btn = document.getElementById("btn-dev");
  if (btn) {
    btn.disabled = true;
    btn.style.opacity = "0.6";
  }
  try {
    const res = await fetch("/api/auth/session", {
      method: "POST",
      credentials: "include",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ provider: "dev", token: "local" })
    });
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        detail = (await res.json()).error || detail;
      } catch {
      }
      throw new Error(detail);
    }
    location.assign(RETURN_URL);
  } catch (err) {
    showNotice(`Could not start a local session: ${err.message || "unknown error"}. Local sign-in needs FINGRAPH_DEV_LOGIN=1 in .env, then restart the server.`);
    if (btn) {
      btn.disabled = false;
      btn.style.opacity = "";
    }
  }
}
const SHOW_LOCAL_LOGIN = false;
async function start() {
  initStars();
  const config = await loadConfig();
  const wrap = document.getElementById("providers");
  const devSection = document.getElementById("auth-dev");
  let enabled = 0;
  for (const provider of Object.keys(PROVIDERS)) {
    const clientId = config[provider];
    const btn = wrap && wrap.querySelector(`[data-provider="${provider}"]`);
    if (!clientId) {
      if (btn) btn.hidden = true;
      continue;
    }
    enabled += 1;
    if (btn) btn.addEventListener("click", () => beginOAuth(provider, clientId));
  }
  if (enabled === 0 && !SHOW_LOCAL_LOGIN) {
    showNotice("Sign-in is paused for now. You can still browse the landing page, or follow the project on GitHub.");
  }
  if (enabled === 0 && devSection && SHOW_LOCAL_LOGIN) {
    devSection.hidden = false;
    const devBtn = document.getElementById("btn-dev");
    let local = { enabled: true, env: "FINGRAPH_DEV_LOGIN" };
    try {
      const res = await fetch("/api/auth/local", { credentials: "include", headers: { accept: "application/json" } });
      if (res.ok) local = await res.json();
    } catch {
    }
    if (local.enabled) {
      if (devBtn) devBtn.addEventListener("click", signInLocally);
    } else {
      if (devBtn) devBtn.hidden = true;
      showNotice(`Local sign-in is turned off on this server. Add ${local.env}=1 to the .env file in the project folder (or run ./run_server.sh), then restart the server.`);
    }
  }
}
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", start);
} else {
  start();
}
