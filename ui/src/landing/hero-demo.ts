/* FinGraph landing — the hero's live demo.
   Plays a loop: type a question, route it, walk the graph edge by edge, gather
   evidence, then fill in graded sentences. It uses skeleton lines, not made-up
   answers. It pauses on the button, when scrolled off-screen, and in a hidden
   tab; under reduced motion it shows the finished state and does not loop. */

const QUESTION = "Why did gross margin change year over year?";

export function initHeroDemo() {
  const root = document.getElementById("hero-demo");
  if (!root) return;
  const q = (s: string) => [...root.querySelectorAll<HTMLElement>(s)];
  const typed = document.getElementById("demo-typed")!;
  const steps = q(".demo__step");
  const edges = q(".g-edge");
  const nodes = q(".g-node");
  const sents = q(".demo__sent");
  const status = document.getElementById("demo-status");
  const statusText = status?.querySelector("span");
  const insp = document.getElementById("demo-insp");
  const sum = document.getElementById("demo-sum");
  const setStatus = (t: string, live: boolean) => { if (statusText) statusText.textContent = t; status?.classList.toggle("is-live", live); };
  const pauseBtn = document.getElementById("demo-pause") as HTMLButtonElement | null;
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const setStep = (n: number) =>
    steps.forEach((s, i) => { s.classList.toggle("is-on", i === n); s.classList.toggle("is-done", i < n); });
  const reset = () => {
    typed.textContent = "";
    setStep(-1);
    edges.forEach((e) => e.classList.remove("is-on"));
    nodes.forEach((n) => n.classList.remove("is-on", "is-hot"));
    sents.forEach((s) => s.classList.remove("is-on"));
    insp?.classList.remove("is-on");
    sum?.classList.remove("is-on");
    setStatus("Ready", false);
    root.classList.remove("is-done");
  };
  const showFinal = () => {
    typed.textContent = QUESTION;
    setStep(4);
    edges.forEach((e) => e.classList.add("is-on"));
    nodes.forEach((n) => n.classList.add("is-on"));
    nodes.filter((n) => n.dataset.n === "0" || n.dataset.n === "1").forEach((n) => n.classList.add("is-hot"));
    sents.forEach((s) => s.classList.add("is-on"));
    insp?.classList.add("is-on");
    sum?.classList.add("is-on");
    setStatus("Graded", false);
    root.classList.add("is-done");
  };

  if (reduced) { showFinal(); if (pauseBtn) pauseBtn.hidden = true; return; }

  let paused = false;
  let visible = true;
  let waiting: Array<() => void> = [];
  const wake = () => { if (!paused && visible) { const w = waiting; waiting = []; w.forEach((f) => f()); } };
  const gate = () => (paused || !visible ? new Promise<void>((r) => waiting.push(r)) : Promise.resolve());
  const sleep = async (ms: number) => {
    let left = ms;
    while (left > 0) {
      await gate();
      const slice = Math.min(left, 80);
      await new Promise((r) => setTimeout(r, slice));
      left -= slice;
    }
  };

  pauseBtn?.addEventListener("click", () => {
    paused = !paused;
    // One control for every looping animation on the page.
    pauseBtn.setAttribute("aria-label", paused ? "Play animations" : "Pause animations");
    document.documentElement.classList.toggle("motion-paused", paused);
    root.classList.toggle("is-paused", paused);
    wake();
  });
  if ("IntersectionObserver" in window) {
    new IntersectionObserver(([e]) => { visible = e.isIntersecting; wake(); }, { threshold: 0.15 }).observe(root);
  }
  document.addEventListener("visibilitychange", () => { visible = !document.hidden; wake(); });

  async function play() {
    for (;;) {
      reset();
      await sleep(250);
      for (const ch of QUESTION) { typed.textContent += ch; await sleep(14); }
      await sleep(180);
      setStep(0);
      setStatus("Routing", true);
      nodes.find((n) => n.dataset.n === "c")?.classList.add("is-on");
      await sleep(450);
      setStep(1);
      setStatus("Traversing graph", true);
      for (let i = 0; i < edges.length; i++) {
        edges[i].classList.add("is-on");
        nodes.find((n) => n.dataset.n === String(i))?.classList.add("is-on");
        await sleep(i < 5 ? 150 : 80);
      }
      await sleep(280);
      setStep(2);
      setStatus("Gathering evidence", true);
      insp?.classList.add("is-on");
      nodes.filter((n) => n.dataset.n === "0" || n.dataset.n === "1").forEach((n) => n.classList.add("is-hot"));
      await sleep(700);
      setStep(3);
      setStatus("Grading", true);
      for (const s of sents) { s.classList.add("is-on"); await sleep(380); }
      setStep(4);
      sum?.classList.add("is-on");
      setStatus("Graded", false);
      root.classList.add("is-done");
      await sleep(3400);
      root.classList.add("is-leaving");
      await sleep(280);
      root.classList.remove("is-leaving");
    }
  }
  void play();
}
