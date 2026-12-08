/* FinGraph landing — floating navigation. */

/* Mobile hamburger + slide-down panel. */
export function initNavPanel() {
  const toggle = document.getElementById("nav-toggle");
  const panel = document.getElementById("nav-panel");
  const announcer = document.getElementById("announcer");
  if (!toggle || !panel) return;

  function setOpen(open) {
    toggle.setAttribute("aria-expanded", String(open));
    panel.hidden = !open;
    toggle.setAttribute("aria-label", open ? "Close the menu" : "Open the menu");
    if (announcer) announcer.textContent = open ? "Menu opened" : "Menu closed";
  }

  toggle.addEventListener("click", () => setOpen(toggle.getAttribute("aria-expanded") !== "true"));

  panel.querySelectorAll("a").forEach((link) => {
    link.addEventListener("click", () => setOpen(false));
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || panel.hidden) return;
    setOpen(false);
    toggle.focus();
  });
}

/* Smooth-scroll for in-page anchors; falls back to the intro section when the
   target section does not exist yet (later builds land those sections). */
export function initNavAnchors() {
  const intro = document.getElementById("intro");
  document.querySelectorAll("[data-scroll]").forEach((link) => {
    link.addEventListener("click", (event) => {
      const hash = link.getAttribute("href");
      if (!hash || !hash.startsWith("#")) return;
      const target = document.querySelector(hash) || (hash !== "#top" ? intro : null);
      if (!target) return;
      event.preventDefault();
      target.scrollIntoView({ behavior: prefersReduced() ? "auto" : "smooth", block: "start" });
      history.replaceState(null, "", hash);
    });
  });

  /* Logo click → scroll to top */
  document.querySelectorAll(".nav__brand[href='#top']").forEach((link) => {
    link.addEventListener("click", (event) => {
      event.preventDefault();
      window.scrollTo({ top: 0, behavior: prefersReduced() ? "auto" : "smooth" });
      history.replaceState(null, "", "/");
    });
  });
}

function prefersReduced() {
  return window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)").matches : false;
}

/* Marks the nav link of the section in view with aria-current="location",
   which draws the glowing underline. Links are matched by their #hash. */
export function initNavSpy() {
  const links = [...document.querySelectorAll<HTMLAnchorElement>(".nav__link, .nav-panel__link")];
  const sections = links
    .map((l) => document.querySelector(l.getAttribute("href") || ""))
    .filter((s): s is Element => !!s);
  if (!sections.length || !("IntersectionObserver" in window)) return;
  const set = (id: string | null) => {
    for (const l of links) {
      if (id && l.getAttribute("href") === `#${id}`) l.setAttribute("aria-current", "location");
      else l.removeAttribute("aria-current");
    }
  };
  const io = new IntersectionObserver((entries) => {
    for (const e of entries) if (e.isIntersecting) set(e.target.id);
    if (window.scrollY < 80) set(null);
  }, { rootMargin: "-40% 0px -55% 0px" });
  sections.forEach((s) => io.observe(s));
  window.addEventListener("scroll", () => { if (window.scrollY < 80) set(null); }, { passive: true });
}


/* Fades elements in as they scroll into view. Without IntersectionObserver or
   with reduced motion, .motion-ready is never set, so everything just shows. */
export function initReveal() {
  const els = [...document.querySelectorAll<HTMLElement>(".reveal-on-scroll")];
  if (!els.length || !("IntersectionObserver" in window) || prefersReduced()) return;
  document.documentElement.classList.add("motion-ready");
  const io = new IntersectionObserver((entries) => {
    for (const e of entries) {
      if (!e.isIntersecting) continue;
      e.target.classList.add("is-visible");
      io.unobserve(e.target);
    }
  }, { rootMargin: "0px 0px -8% 0px", threshold: 0.08 });
  els.forEach((el) => io.observe(el));
}
