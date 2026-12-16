/* FinGraph landing — rotating hero word.
   Cycles the word after "See the" through a fixed list with a slide+fade,
   the way a text-loop component would. The container is a fixed-width,
   one-line, overflow-hidden box so the swap never reflows the headline.
   Static under reduced motion. */

const WORDS = ["connections", "insights", "relationships", "signals", "patterns"];
const INTERVAL = 2600;
const TRANSITION = 560;

export function initTextLoop() {
  const root = document.querySelector("[data-text-loop]");
  if (!root) return;
  const inner: any = root.querySelector(".text-loop__inner");
  const word = root.querySelector(".text-loop__word");
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const spacer = root.querySelector(".text-loop__spacer");
  if (spacer) {
    const longest = WORDS.reduce((a, b) => (b.length > a.length ? b : a), "");
    spacer.textContent = longest;
  }

  /* width of a word at the headline's current font, measured in place so
     uppercase, stretch and size all apply */
  const measure = (text: string) => {
    const m = document.createElement("span");
    m.style.cssText = "position:absolute;visibility:hidden;white-space:nowrap;pointer-events:none";
    m.textContent = text;
    root.appendChild(m);
    const w = m.getBoundingClientRect().width;
    m.remove();
    return Math.ceil(w) + 2;
  };
  const fit = (text: string) => { (root as HTMLElement).style.width = `${measure(text)}px`; };

  /* Animating the width would lay the headline out on every frame. Set it once,
     then slide whatever it moved from its old place with a transform. */
  const movers = [root.parentElement?.querySelector(".hero__title-prefix"), root].filter(Boolean) as HTMLElement[];
  const refit = (text: string) => {
    const before = movers.map((m) => m.getBoundingClientRect().left);
    fit(text);
    movers.forEach((m, i) => {
      const dx = before[i] - m.getBoundingClientRect().left;
      if (dx) m.animate([{ transform: `translateX(${dx}px)` }, { transform: "none" }],
        { duration: 450, easing: "cubic-bezier(0.22, 1, 0.36, 1)" });
    });
  };

  let index = 0;
  fit(WORDS[0]);
  /* re-measure once the web fonts and the viewport settle */
  document.fonts?.ready.then(() => fit(WORDS[index]));
  window.addEventListener("resize", () => fit(WORDS[index]));

  function rotate() {
    index = (index + 1) % WORDS.length;
    const text = WORDS[index];

    /* slide the old word up and out, then drop the new one in from below */
    inner.style.transform = "translateY(-100%)";
    inner.style.opacity = "0";

    setTimeout(() => {
      word.textContent = text;
      refit(text);
      inner.style.transition = "none";
      inner.style.transform = "translateY(100%)";
      inner.style.opacity = "0";
      void inner.offsetWidth; /* commit the reset before re-enabling the transition */
      inner.style.transition = "";
      inner.style.transform = "translateY(0)";
      inner.style.opacity = "1";
    }, TRANSITION);
  }

  if (reduced) return;
  setInterval(() => {
    if (!document.documentElement.classList.contains("motion-paused")) rotate();
  }, INTERVAL);
}
